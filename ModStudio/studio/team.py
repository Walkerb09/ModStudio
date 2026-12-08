"""Team mode: one Qwen, several roles at once.

- the LEAD groups the plan's steps into waves (steps in a wave don't touch the same files or depend on each other)
  and gives each coder a short note from the game study;
- CODERS build the steps of a wave at the same time, each with its own scratch chat and its own files (a file one
  coder is changing is locked for the others);
- the REVIEWER reads each finished step's changes against the game study and sends real problems back to that
  coder (up to REVIEW_ROUNDS times);
- at the end the lead writes a short summary into the project chat.
vLLM serves the parallel requests from the one loaded model, so no extra GPU is needed."""
import difflib
import json
import queue
import threading
import time

from . import coder, projects

MAX_CODERS = 4
REVIEW_ROUNDS = 2
DIFF_CHARS = 40000

LEAD_SYS = """You lead a small team of coders building an approved plan for a game mod.
Group the steps below into WAVES. The steps in one wave are built AT THE SAME TIME by different coders, so steps in
one wave must not change the same files and must not need each other's results. A step that needs another step's
work goes in a later wave. Keep the plan's order otherwise. At most {size} steps in a wave.
For every step also list the files it will change (paths as in the plan, e.g. mod/files/js/plugins/X.js), and give its
coder ONE short note: what to watch out for in this game (from the game study), or what a teammate is doing that
matters to it.
Answer ONLY JSON, with the plan's step numbers:
{{"waves": [[1, 3], [2], [4, 5]], "files": {{"1": ["mod/files/js/plugins/Shop.js"]}}, "notes": {{"1": "..."}}}}"""

REVIEW_SYS = """You are the reviewer on a team building a game mod. A teammate just finished one step. Review ONLY
for real problems that would break the game or the step:
- it breaks, bypasses or ignores a core mechanic described in the game study;
- it uses functions, variables, plugin commands or data that don't exist in this game/engine, or uses them wrongly;
- it will clearly crash (a value that can be missing or undefined is used without a guard, wrong argument types,
  an array or list used before it exists);
- it doesn't do what the step asks, or leaves it half done.
NOT style, naming, comments or "could be cleaner". If you're not sure something is a problem, it isn't.
Answer ONLY JSON: {"ok": true/false, "problems": ["<file>: what is wrong and why, concretely, and the fix"]}"""


def norm(path):
    """Plan paths as the studio writes them: 'js/plugins/X.js' -> 'mod/files/js/plugins/X.js'."""
    p = str(path).strip().lstrip("/")
    return p if p.startswith("mod/") else "mod/files/" + p


def _ints(xs):
    out = []
    for x in xs or []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def fallback_waves(plan, idxs, size):
    """No usable answer from the lead: group CONSECUTIVE steps whose expected files are known and don't overlap.
    A step with no expected files can't be checked for clashes, so it gets a wave of its own."""
    waves, cur, used = [], [], set()
    for i in idxs:
        fs = set(plan["steps"][i].get("files") or [])
        if not fs:
            if cur:
                waves.append(cur)
            waves.append([i])
            cur, used = [], set()
            continue
        if cur and (len(cur) >= size or fs & used):
            waves.append(cur)
            cur, used = [], set()
        cur.append(i)
        used |= fs
    if cur:
        waves.append(cur)
    return waves


def plan_waves(name, plan, idxs, size, chat=None, log=lambda *_: None):
    """-> (waves [[step index, ...], ...], files {index: [paths]}, notes {index: str}, by_lead bool)"""
    from . import gamestudy, llm
    chat = chat or llm.chat
    files = {i: list(plan["steps"][i].get("files") or []) for i in idxs}
    notes = {}
    if len(idxs) < 2:
        return [list(idxs)], files, notes, False
    steps_txt = "\n".join(f"{i + 1}. {plan['steps'][i]['title']}: {(plan['steps'][i].get('detail') or '')[:400]}"
                          f" (expected files: {', '.join(files[i]) or 'not given'})" for i in idxs)
    try:
        reply = chat([{"role": "system", "content": LEAD_SYS.format(size=size)},
                      {"role": "user", "content": f"Goal: {plan.get('goal', plan.get('request', ''))}\n\n"
                                                  f"{gamestudy.prompt_block(name)[:3000]}\n\nSteps to build:\n{steps_txt}"}],
                     think=True, max_tokens=6000, temperature=0.2)
        d = llm.extract_json(reply) or {}
    except Exception as e:  # noqa: BLE001
        log(f"(the lead couldn't plan the waves: {str(e)[:150]}; grouping by files instead)")
        d = {}
    want = set(idxs)
    waves, seen = [], set()
    for w in d.get("waves") or []:
        w = [n - 1 for n in _ints(w if isinstance(w, list) else [w]) if (n - 1) in want and (n - 1) not in seen]
        if w:
            waves.append(w)
            seen |= set(w)
    if not waves or seen != want:
        return fallback_waves(plan, idxs, size), files, notes, False
    for k, v in (d.get("files") or {}).items():
        i = (_ints([k]) or [0])[0] - 1
        if i in files and isinstance(v, list):
            files[i] = sorted(set(files[i]) | {str(x) for x in v if x})
    for k, v in (d.get("notes") or {}).items():
        i = (_ints([k]) or [0])[0] - 1
        if i in files and v:
            notes[i] = " ".join(str(v).split())[:400]
    # enforce what the lead promised: size, no shared files in a wave, and no step before an earlier dependency
    out = []
    for w in waves:
        cur, used = [], set()
        for i in w:
            fs = set(files[i])
            if len(cur) >= size or (fs & used) or (cur and not fs):
                out.append(cur)
                cur, used = [], set()
            cur.append(i)
            used |= fs
            if not fs:                       # unknown files: alone
                out.append(cur)
                cur, used = [], set()
        if cur:
            out.append(cur)
    return [w for w in out if w], files, notes, True


def _before(name, snap, path):
    p = projects.pdir(name)
    rel = path[4:] if path.startswith("mod/") else path
    for f in ((snap / rel) if snap else None,
              (p / "game" / rel[len("files/"):]) if rel.startswith("files/") else None,
              (p / "work" / "code" / "gml" / rel[len("gml/"):]) if rel.startswith("gml/") else None):
        if f is not None and f.is_file():
            return f.read_text(encoding="utf-8", errors="replace")
    return ""


def diff_for(name, snap, paths):
    """The step's changes as a unified diff: each file now vs before the wave (or the original game's)."""
    p = projects.pdir(name)
    out = []
    for path in sorted(set(paths)):
        f = p / path
        if not f.is_file() or f.suffix.lower() in (".png", ".jpg", ".ogg", ".wav", ".m4a", ".webp", ".ttf", ".otf"):
            continue
        new = f.read_text(encoding="utf-8", errors="replace")
        old = _before(name, snap, path)
        d = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "before/" + path, "after/" + path,
                                         n=3))
        if d:
            out.append(d)
    txt = "\n".join(out)
    return txt if len(txt) <= DIFF_CHARS else txt[:DIFF_CHARS] + "\n... (diff cut here: the rest is too long to show)"


def review(name, plan, i, diff, chat=None):
    """-> {"ok": bool, "problems": [str]}"""
    from . import gamestudy, llm
    chat = chat or llm.chat
    if not diff.strip():
        return {"ok": True, "problems": []}
    st = plan["steps"][i]
    reply = chat([{"role": "system", "content": REVIEW_SYS},
                  {"role": "user", "content": f"{gamestudy.prompt_block(name)[:3000]}\n\nThe step ({i + 1}): "
                                              f"{st['title']}\n{st.get('detail', '')}\n\nThe change:\n{diff}"}],
                 think=True, max_tokens=8000, temperature=0.2)
    d = llm.extract_json(reply) or {}
    probs = [" ".join(str(x).split())[:600] for x in d.get("problems") or [] if str(x).strip()]
    return {"ok": bool(d.get("ok")) and not probs, "problems": probs[:8]}


def _coder_job(name, plan, pid, i, wave, files, notes, think, cancel, q, snap, results, review_chat=None):
    """One coder (and the reviewer's passes over its step), in its own thread."""
    st = plan["steps"][i]
    label = f"Coder · step {i + 1}"
    owner = f"step {i + 1}"
    coder.set_agent(key=f"{pid}-step{i + 1}", owner=owner)
    put = (lambda ev, who=label: q.put(dict(ev, agent=who)))
    res = {"problems": None, "hit": False, "media": [], "paths": set(), "review": [], "reviews": 0}
    try:
        outline = "\n".join(f"{k + 1}. {s['title']}" for k, s in enumerate(plan["steps"]))
        mates = [j for j in wave if j != i]
        team = ("" if not mates else "\n\nYou're on a team: at the same time, teammates are building " +
                "; ".join(f"step {j + 1} ({plan['steps'][j]['title']}, files: {', '.join(files[j]) or '?'})"
                          for j in mates) + ". Don't change their files: a file a teammate is changing is locked. If "
                "you need something changed in one, say so in your summary.")
        msg = (f"Approved plan for: {plan.get('goal', plan.get('request', ''))}\n{outline}\n\n"
               f"Now implement ONLY step {i + 1}: {st['title']}\n{st.get('detail', '')}\n"
               f"Your files: {', '.join(files[i]) or 'as needed'}\n"
               + (f"Note from the lead: {notes[i]}\n" if notes.get(i) else "") + team +
               "\nRe-read any file you are about to change. Write the files, then summarize in two lines.\n"
               f"When this step is complete, end your reply with {coder.STEP_DONE} (no tool calls after it).")
        for rnd in range(REVIEW_ROUNDS + 1):
            for ev in coder.turn(name, msg, think=think, done_marker=coder.STEP_DONE, max_rounds=coder.STEP_ROUNDS,
                                 cancel=cancel):
                if ev["t"] == "check":
                    res["problems"] = ev["v"]
                elif ev["t"] == "limit":
                    res["hit"] = True
                elif ev["t"] == "media_failed":
                    res["media"] += ev["v"]
                elif ev["t"] == "changes":
                    res["paths"] |= {c["path"] for c in ev["v"] or [] if c.get("ok")}
                if ev["t"] != "done":
                    put(ev)
            if cancel is not None and cancel.is_set():
                break
            if res["problems"]:
                break                                    # the automatic checks still fail: no review on top
            if not res["paths"]:
                break
            put({"t": "status", "v": "reviewing the change against the game study ..."}, f"Reviewer · step {i + 1}")
            try:
                rv = review(name, plan, i, diff_for(name, snap, res["paths"]), chat=review_chat)
            except Exception as e:  # noqa: BLE001
                put({"t": "status", "v": f"(review skipped: {str(e)[:150]})"}, f"Reviewer · step {i + 1}")
                break
            res["reviews"] += 1
            if rv["ok"]:
                res["review"] = []
                put({"t": "status", "v": "✓ looks right"}, f"Reviewer · step {i + 1}")
                break
            res["review"] = rv["problems"]
            put({"t": "status", "v": "✗ sent back: " + " | ".join(rv["problems"])[:900]}, f"Reviewer · step {i + 1}")
            if rnd == REVIEW_ROUNDS:
                break
            msg = ("The team's reviewer checked your step against the game study and found real problems:\n- "
                   + "\n- ".join(rv["problems"]) + "\n\nFix them (or, if one is wrong, say why in one line), then end "
                   f"with {coder.STEP_DONE}.")
    except Exception as e:  # noqa: BLE001
        res["problems"] = [f"the coder stopped with an error: {str(e)[:300]}"]
        put({"t": "error", "v": f"step {i + 1}: {str(e)[:300]}"})
    finally:
        coder.set_agent(None, None)              # its files stay locked until the whole wave ends
        results[i] = res
        q.put({"t": "_agent_done", "i": i})


def build(name, think=True, only=None, cancel=None, review_after=False, size=None, chat=None):
    """The plan, built by the team. Same events as coder.build_plan, plus 'agent' on what a coder or the reviewer
    says (the page shows each in its own box)."""
    size = max(2, min(MAX_CODERS, int(size or projects.settings(name).get("team_size") or 3)))
    plan = coder._ensure_id(name)
    if not plan:
        yield {"t": "error", "v": "No plan yet."}
        yield {"t": "done"}
        return
    pid = plan["id"]
    idxs = [i for i, s in enumerate(plan["steps"]) if s.get("status") not in ("done", "review")
            and (only is None or i == only)]
    yield {"t": "build_start", "v": {"steps": len(plan["steps"]), "todo": len(idxs) + (1 if review_after else 0)}}
    if not idxs:
        yield {"t": "plan", "v": plan}
        yield {"t": "done"}
        return
    yield {"t": "status", "v": f"👥 Team mode: the lead is splitting {len(idxs)} step(s) between up to {size} coders ..."}
    lead_log = []
    waves, files, notes, by_lead = plan_waves(name, plan, idxs, size, chat=chat, log=lead_log.append)
    for m in lead_log:
        yield {"t": "status", "v": m}
    yield {"t": "status", "v": ("👥 Lead's plan: " if by_lead else "👥 Grouped by files: ") + "; ".join(
        f"wave {k + 1}: step(s) {', '.join(str(i + 1) for i in w)}" for k, w in enumerate(waves))}
    done_n, summary, stop = 0, [], False
    for k, wave in enumerate(waves):
        if cancel is not None and cancel.is_set():
            yield {"t": "status", "v": "build stopped"}
            break
        cur = coder.load_plan(name)
        if not cur or cur.get("id") != pid:
            yield {"t": "status", "v": "The plan was replaced by a new one, so this build stopped."}
            break
        plan = cur
        wave = [i for i in wave if i < len(plan["steps"]) and plan["steps"][i].get("status") not in ("done",)]
        if not wave:
            continue
        try:
            sid = coder.step_snapshot(name)
            snap = projects.pdir(name) / "work" / "steps" / sid
        except OSError:
            sid, snap = None, None
        t0 = time.time()
        for i in wave:
            coder._set_step(name, pid, plan["steps"][i]["title"], i, status="working",
                            **({"snap": sid, "snap_t": t0} if sid else {}))
            for f in files.get(i) or []:                  # the lead's file split, locked before anyone writes
                coder.claim(name, norm(f), f"step {i + 1}")
        yield {"t": "team_wave", "v": {"wave": k + 1, "of": len(waves), "steps": [i + 1 for i in wave],
                                       "titles": [plan["steps"][i]["title"] for i in wave]}}
        for i in wave:
            yield {"t": "step_mark", "v": {"index": i, "status": "working"}}
        q, results, threads = queue.Queue(), {}, []
        for i in wave:
            th = threading.Thread(target=_coder_job, args=(name, plan, pid, i, wave, files, notes, think, cancel, q,
                                                          snap, results, chat), daemon=True)
            th.start()
            threads.append(th)
        left = len(threads)
        while left:
            try:
                ev = q.get(timeout=1.0)
            except queue.Empty:
                continue
            if ev.get("t") == "_agent_done":
                left -= 1
                continue
            yield ev
        coder.release_claims(name)
        if cancel is not None and cancel.is_set():
            for i in wave:
                coder._set_step(name, pid, plan["steps"][i]["title"], i, status="todo")
            yield {"t": "status", "v": "build stopped"}
            break
        for i in wave:
            r = results.get(i) or {"problems": ["no result"]}
            probs = r["problems"] or None
            status = "failed" if probs else ("review" if (r["hit"] or r["media"] or r["review"]) else "done")
            notes_left = probs or ([f"reviewer: {p}" for p in r["review"]] or None)
            coder._set_step(name, pid, plan["steps"][i]["title"], i, status=status, problems=notes_left)
            yield {"t": "step_done", "v": {"index": i, "status": status, "problems": notes_left or []}}
            done_n += 1
            summary.append(f"step {i + 1} ({plan['steps'][i]['title']}): {status}"
                           + (f", reviewed {r['reviews']}×" if r["reviews"] else "")
                           + (f"; open: {'; '.join(r['review'])[:200]}" if r["review"] else ""))
            if probs:
                stop = True
        if stop:
            yield {"t": "error", "v": "A step still has problems after automatic fixes (see the step). Review them, "
                                      "add a note to the step, and Build again to resume."}
            break
    if review_after and done_n and not stop and not (cancel is not None and cancel.is_set()):
        yield {"t": "step", "v": {"index": -1, "title": "Review for crashes", "of": len(plan["steps"]),
                                  "nth": done_n + 1, "todo": done_n + 1}}
        for ev in coder.review(name, think=think, cancel=cancel):
            if ev["t"] != "done":
                yield ev
        yield {"t": "step_done", "v": {"index": -1, "status": "done", "problems": []}}
    if summary:                                        # the lead's note in the project chat, for later turns
        text = "Team build (lead's summary): " + " | ".join(summary)
        with coder.PLAN_LOCK:
            h = coder.load_chat(name)
            h.append({"role": "assistant", "content": text})
            coder.save_chat(name, h)
        yield {"t": "status", "v": "👥 " + text}
    yield {"t": "plan", "v": coder.load_plan(name)}
    yield {"t": "done"}
