"""Debugging discipline for Qwen's crash and bug fixes, so it doesn't go round in circles.

- A journal per project (work/debug/journal.json): every fix attempt with the crash it targeted, Qwen's diagnosis,
  the files it actually changed (from file fingerprints, not from what it said) and what happened next (same crash,
  a different crash, the check failed, fixed). Every new attempt sees the attempts on the same bug.
- Loop signals: the same crash after a fix, a fix that changed nothing, a fix that put a file back the way an
  earlier attempt had it. Each one makes the next request demand a written diagnosis before any edit.
- Bisect: when the same crash survives repeated fixes, the studio runs the test with halves of the mod's changed files
  switched back to the original game's versions until it finds the file(s) that cause the crash.
"""
import hashlib
import json
import re
import time

from . import projects

MAX_BUGS = 30
MAX_ATTEMPTS = 12
DIAG_RX = re.compile(r"<<<DIAGNOSIS\s*\n?(.*?)\n?>>>(?:END)?", re.S)


def _file(name):
    d = projects.pdir(name) / "work" / "debug"
    d.mkdir(parents=True, exist_ok=True)
    return d / "journal.json"


def load(name):
    try:
        return json.loads(_file(name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"bugs": [], "hashes": {}, "pending": None}


def _save(name, j):
    j["bugs"] = j["bugs"][-MAX_BUGS:]
    _file(name).write_text(json.dumps(j, ensure_ascii=False, indent=1), encoding="utf-8")


def signature(err):
    from . import coder
    msg, locs = coder._crash_sig(err or "")
    return (msg + " @ " + " ".join(locs)).strip()[:300] or "(no message)"


def _first_line(err):
    return next((ln.strip() for ln in (err or "").splitlines() if ln.strip() and not set(ln.strip()) <= set("#_-=")),
                "")[:200]


def state(name):
    """Fingerprints of every file the mod can change (mod/ = the mod's own files and patches)."""
    root = projects.pdir(name) / "mod"
    out = {}
    if root.exists():
        for f in root.rglob("*"):
            if f.is_file() and f.stat().st_size < 50_000_000:
                out[str(f.relative_to(root))] = hashlib.sha1(f.read_bytes()).hexdigest()[:16]
    return out


def _bug(j, sig, err, create=True):
    for b in j["bugs"]:
        if b["sig"] == sig:
            return b
    if not create:
        return None
    b = {"sig": sig, "first_seen": time.strftime("%Y-%m-%d %H:%M"), "error": (err or "")[:1500], "attempts": []}
    j["bugs"].append(b)
    return b


def report(name, status, err=""):
    """A test result or a user's crash report: settles the outcome of the last fix attempt (if one is waiting)."""
    j = load(name)
    pend = j.get("pending")
    if not pend:
        return None
    b = _bug(j, pend["sig"], "", create=False)
    att = b["attempts"][pend["n"]] if b and pend["n"] < len(b["attempts"]) else None
    if att is None:
        j["pending"] = None
        _save(name, j)
        return None
    learned = None
    if status == "ok":
        att["outcome"] = "FIXED: the test passed after this"
        learned = (b, att, True)
    elif status in ("crash", "frozen"):
        sig = signature(err)
        att["outcome"] = ("SAME crash afterwards: this change did not fix it" if sig == pend["sig"]
                          else f"a DIFFERENT error afterwards (progress, or a new bug): {_first_line(err)}")
        att["next_sig"] = sig
        if sig != pend["sig"] and not b["sig"].startswith(("CHECK FAILED", "REGRESSION")):
            learned = (b, att, False)            # that crash is gone (the game now gets further)
    elif status == "failed":
        att["outcome"] = f"no crash afterwards, but the test's check failed: {_first_line(err)}"
    else:
        att["outcome"] = f"inconclusive ({status})"
    j["pending"] = None
    _save(name, j)
    if learned:
        try:
            learn(name, *learned)
        except Exception as e:  # noqa: BLE001  (the library is a bonus: never break a test over it)
            projects.log_exc(e)
    return att["outcome"]


def learn(name, bug, att, confirmed):
    """A crash that got fixed becomes a lesson in Qwen's building library (all projects, this engine): the error,
    what the real cause was, and what didn't work first, so the next time it starts from the answer."""
    from . import memory
    if not att.get("changed") or not att.get("diagnosis"):
        return None
    eng = projects.settings(name).get("engine") or "generic"
    failed = [a for a in bug["attempts"] if a is not att and a.get("outcome", "").startswith("SAME")]
    msg = _first_line(bug.get("error") or bug["sig"]) or bug["sig"]
    kind_ = "check failure" if bug["sig"].startswith("CHECK FAILED") else (
        "regression" if bug["sig"].startswith("REGRESSION") else "crash")
    text = (f"Fixed {kind_} '{msg[:160]}': {att['diagnosis'][:330]}"
            + (f" (changed {', '.join(att['changed'][:3])})" if att.get("changed") else "")
            + (f". Did NOT work first: {'; '.join(a['diagnosis'][:70] for a in failed[-2:])}" if failed else ""))
    for l in memory.load_lessons():                    # the same crash learned again: update, don't duplicate
        if l.get("sig") == bug["sig"] and l["engine"] == eng:
            memory.update_lesson(l["id"], text=" ".join(text.split())[:600],
                                 status="confirmed" if confirmed else l.get("status"), count=l.get("count", 1) + 1)
            return l["id"]
    l = memory.add_lesson(text, eng, "works", error=bug.get("error") or bug["sig"], project=name,
                          status="confirmed" if confirmed else "unconfirmed", source="crash-fix")
    if l:
        memory.update_lesson(l["id"], sig=bug["sig"])
        return l["id"]
    return None


def known_fix(name, err):
    """A lesson learned from this exact crash before (any project of this engine), or None."""
    from . import memory
    sig = signature(err)
    eng = projects.settings(name).get("engine") or "generic"
    for l in memory.load_lessons():
        if l.get("sig") == sig and l["engine"] in (eng, "all") and l.get("status") != "off":
            return l
    return None


def begin(name, err):
    """Before a fix turn: remember the file state; returns what the turn needs."""
    return {"sig": signature(err), "err": err, "before": state(name), "t0": time.time()}


def end(name, ctx, reply_text):
    """After a fix turn: record what really changed. Returns a list of warnings (empty when fine)."""
    j = load(name)
    b = _bug(j, ctx["sig"], ctx["err"])
    after = state(name)
    changed = sorted(k for k in set(after) | set(ctx["before"]) if after.get(k) != ctx["before"].get(k))
    hist = j.setdefault("hashes", {})
    reverted = []
    for k in changed:
        h = after.get(k, "deleted")
        seen = hist.setdefault(k, [])
        if h in seen[:-1] and h != (seen[-1] if seen else None):
            reverted.append(k)
        if ctx["before"].get(k) and (not seen or seen[-1] != ctx["before"][k]):
            seen.append(ctx["before"][k])
        seen.append(h)
        hist[k] = seen[-12:]
    m = DIAG_RX.search(reply_text or "")
    diag = (m.group(1) if m else re.sub(r"<<<.*?(>>>END|>>>)", "", reply_text or "", flags=re.S)).strip()
    att = {"n": len(b["attempts"]) + 1, "at": time.strftime("%H:%M"), "diagnosis": " ".join(diag.split())[:700],
           "changed": changed[:20], "reverted": reverted, "outcome": "not tested yet"}
    b["attempts"] = (b["attempts"] + [att])[-MAX_ATTEMPTS:]
    j["pending"] = {"sig": ctx["sig"], "n": len(b["attempts"]) - 1}
    _save(name, j)
    warn = []
    if not changed:
        warn.append("that fix attempt changed NO files")
    if reverted:
        warn.append("that fix put " + ", ".join(reverted) + " back the way an EARLIER attempt had it (going in circles)")
    return warn


def stuck(name, err):
    """How many attempts on this crash already ended with the same crash."""
    b = _bug(load(name), signature(err), "", create=False)
    return sum(1 for a in (b or {}).get("attempts", []) if a.get("outcome", "").startswith("SAME"))


def prompt(name, err):
    """The journal for this bug, and the rules for this attempt, appended to the fix request."""
    j = load(name)
    sig = signature(err)
    b = _bug(j, sig, "", create=False)
    others = [x for x in j["bugs"][-6:] if x["sig"] != sig and x["attempts"]]
    out = []
    if b and b["attempts"]:
        out.append(f"DEBUG JOURNAL: this exact error has been seen before ({b['first_seen']}) and you already tried "
                   f"{len(b['attempts'])} fix(es):")
        for a in b["attempts"][-8:]:
            out.append(f"  Attempt {a['n']} ({a['at']}): diagnosis: {a['diagnosis'][:400] or '(none written)'}\n"
                       f"    changed: {', '.join(a['changed']) or 'NOTHING'}"
                       + (f"; put back to an earlier version: {', '.join(a['reverted'])}" if a.get("reverted") else "")
                       + f"\n    result: {a['outcome']}")
        failed = [a for a in b["attempts"] if a["outcome"].startswith("SAME") or not a["changed"]]
        out.append(
            "Those attempts did NOT fix it. Do not repeat them or small variations of them, and do not undo a change "
            "just to try it again. Step back:\n"
            "1. Before ANY edit, write your reasoning in a block:\n"
            "<<<DIAGNOSIS\nwhat the error actually says, and the exact line it happens on;\n"
            "what value/object is wrong there and where it comes from (READ the code that sets it);\n"
            "2-3 possible causes, most likely first, with the evidence for and against each;\n"
            "what the earlier attempts tell you (why they failed rules causes out);\n"
            "the ONE cause you'll fix now and why\n>>>END\n"
            "2. READ the real code first: the crashing function, its callers, and the mod's change to that file "
            "(compare with the original). If you can't find the cause in the code, add checks/logging instead of "
            "guessing.\n"
            "3. Make one targeted change for that cause, then the test runs again."
            + ("\nIt has failed " + str(len(failed)) + " times: consider whether the whole approach of the mod's "
               "change is wrong and a simpler version (or putting the original back for that part) is better."
               if len(failed) >= 2 else ""))
    else:
        out.append("Start your answer with a short <<<DIAGNOSIS\n...what the error means, where, the likely cause and "
                   "your evidence...\n>>>END block, then READ the code you need and fix the cause (not the symptom).")
    kf = known_fix(name, err)
    if kf:
        out.insert(0, "KNOWN FIX: this exact error was fixed before" + (" in " + ", ".join(kf.get("projects", [])[:2])
                      if kf.get("projects") else "") + (" (confirmed: the test passed after it)"
                      if kf.get("status") == "confirmed" else "") + ":\n  " + kf["text"] +
                   "\nCheck whether the same cause applies here first, and adapt that fix to this code.")
    if others:
        out.append("Other errors fixed or attempted recently in this project: " + "; ".join(
            f"{_first_line(x['error'])[:90]} ({len(x['attempts'])} attempt(s), last: {x['attempts'][-1]['outcome'][:60]})"
            for x in others))
    return "\n\n".join(out)


def summary(name, err):
    """For the user when the fixes run out: what was tried on this crash."""
    b = _bug(load(name), signature(err), "", create=False)
    if not b or not b["attempts"]:
        return ""
    return "What Qwen tried: " + " | ".join(
        f"#{a['n']}: changed {', '.join(a['changed'][:3]) or 'nothing'} -> {a['outcome'][:70]}" for a in b["attempts"][-5:])


# --- bisect --------------------------------------------------------------------------------------------------------
def candidates(name):
    """Game files the modded test copy has that differ from the original: what the mod changed (game-relative)."""
    p = projects.pdir(name)
    rels = set()
    gml = sorted((p / "mod" / "gml").glob("*.gml")) if (p / "mod" / "gml").exists() else []
    if gml:
        # GameMaker: the code entries are compiled into one data.win, so bisect over the entries themselves
        rels |= {"gml:" + f.name for f in gml}
        if (p / "mod" / "files").exists():
            rels |= {str(f.relative_to(p / "mod" / "files")) for f in (p / "mod" / "files").rglob("*") if f.is_file()}
        return sorted(rels)
    for d in (p / "out", p / "mod" / "files"):
        if d.exists():
            rels |= {str(f.relative_to(d)) for f in d.rglob("*") if f.is_file()}
    return sorted(rels)


def bisect(name, run, sig, log=print, cancel=None, max_tests=8):
    """Find the mod file(s) the crash comes from. run(disabled_set) -> (status, error) runs the test with those files
    put back to the original game's version. -> {"culprits": [...], "tests": n, "note": str}"""
    files = candidates(name)
    if len(files) < 2:
        return {"culprits": files, "tests": 0, "note": "only one changed file" if files else "the mod changes no files"}
    tests = 0

    def crashes(enabled):
        nonlocal tests
        tests += 1
        dis = set(files) - set(enabled)
        log(f"bisect test {tests}: with {len(enabled)} of {len(files)} changed files")
        st, err = run(dis)
        same = st in ("crash", "frozen") and signature(err) == sig
        log(f"  -> {'the SAME crash' if same else st}")
        return same

    if cancel is not None and cancel.is_set():
        return {"culprits": [], "tests": 0, "note": "cancelled"}
    if crashes([]):
        return {"culprits": [], "tests": tests, "note": "the crash happens even with ALL the mod's changes switched off, "
                                                        "so it isn't caused by the mod's files (the test script, the save "
                                                        "or the game itself)"}
    sus = list(files)
    while len(sus) > 1 and tests < max_tests:
        if cancel is not None and cancel.is_set():
            break
        half = sus[:len(sus) // 2]
        if crashes(half):
            sus = half
        elif crashes(sus[len(sus) // 2:]):
            sus = sus[len(sus) // 2:]
        else:
            return {"culprits": sus, "tests": tests,
                    "note": "the crash needs files from both halves together (an interaction between these changes)"}
    return {"culprits": sus, "tests": tests,
            "note": "with only " + ("this file" if len(sus) == 1 else "these files") + " from the mod the same crash "
            "happens" + ("" if len(sus) == 1 else " (narrowed as far as the test budget allowed)")}
