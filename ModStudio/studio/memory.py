"""Studio memory: what Qwen learns about each game and about how you like things done.

- Game notes (per project, project/memory.json): facts about the game's structure Qwen saves with <<<NOTE ...>>>.
- Habits (global, data/memory/habits.json): rules about your preferences. Two sources:
    explicit - you said it ("from now on...", "remember..."); Qwen saves it with <<<HABIT ...>>>; active at once.
    learned  - found by reflection over your corrections (files you edit after Qwen wrote them, translations you
               rewrite, plan steps you change). A learned rule starts as a candidate and is used only once it has
               been seen at least twice. Every rule shows its examples and can be edited, switched off or deleted.
- Training log (global, data/memory/training.jsonl): requests, Qwen's output and your corrections, for a future
  fine-tune of Qwen on your habits.
Global memory syncs to the backup repo (memory/...) and is pulled back on a fresh instance, like the Director.
"""
import difflib
import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path

from . import config

MEM = config.DATA / "memory"
MEM.mkdir(parents=True, exist_ok=True)
HABITS = MEM / "habits.json"
TRAIN = MEM / "training.jsonl"
PENDING = MEM / "pending.jsonl"        # corrections not yet reflected on
LESSONS = MEM / "lessons.json"         # the building library: what broke / what works, per engine, all projects
_lock = threading.RLock()
PROMOTE_AT = 2
MAX_RULES_IN_PROMPT = 25
_learning = threading.Event()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# --- habits ---------------------------------------------------------------------------------
def load_habits():
    with _lock:
        if HABITS.exists():
            d = json.loads(HABITS.read_text(encoding="utf-8"))
        else:
            d = {}
        d.setdefault("rules", [])
        d.setdefault("settings", {"learn": True, "auto_learn_after": 5})
        d.setdefault("last_learn", "")
        return d


def save_habits(d):
    with _lock:
        tmp = HABITS.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(HABITS)


def _norm(t):
    return " ".join(t.lower().split()).rstrip(".")


def add_rule(text, scope="all", source="explicit", example=None, same_as=None):
    """Add or reinforce a rule. Returns the rule."""
    text = text.strip()
    if not text:
        return None
    scope = (scope or "all").strip().lower()
    with _lock:
        d = load_habits()
        rule = None
        if same_as:
            rule = next((r for r in d["rules"] if r["id"] == same_as), None)
        if rule is None:
            rule = next((r for r in d["rules"] if _norm(r["text"]) == _norm(text) and r["scope"] == scope), None)
        if rule:
            rule["count"] += 1
            rule["updated"] = _now()
            if source == "explicit":
                rule["source"] = "explicit"
            if rule["status"] == "candidate" and (rule["count"] >= PROMOTE_AT or source == "explicit"):
                rule["status"] = "active"
        else:
            rule = {"id": uuid.uuid4().hex[:8], "text": text, "scope": scope, "source": source,
                    "status": "active" if source == "explicit" else "candidate", "count": 1,
                    "examples": [], "created": _now(), "updated": _now()}
            d["rules"].append(rule)
        if example:
            rule["examples"] = (rule["examples"] + [example[:400]])[-5:]
        save_habits(d)
        return rule


def update_rule(rid, **kw):
    with _lock:
        d = load_habits()
        for r in d["rules"]:
            if r["id"] == rid:
                for k in ("text", "scope", "status"):
                    if k in kw and kw[k] is not None:
                        r[k] = kw[k]
                r["updated"] = _now()
        save_habits(d)


def delete_rule(rid):
    with _lock:
        d = load_habits()
        d["rules"] = [r for r in d["rules"] if r["id"] != rid]
        save_habits(d)


def rules_for(engine=None, translate=False):
    """Active rules that apply here, most reinforced first."""
    scopes = {"all"}
    if engine:
        scopes.add(f"engine:{engine}")
    if translate:
        scopes.add("translate")
    else:
        scopes.add("code")
    rs = [r for r in load_habits()["rules"] if r["status"] == "active" and r["scope"] in scopes]
    rs.sort(key=lambda r: (r["source"] != "explicit", -r["count"]))
    return rs[:MAX_RULES_IN_PROMPT]


def prompt_block(engine=None, translate=False):
    rs = rules_for(engine, translate)
    if not rs:
        return ""
    return ("The user's habits and preferences (learned from their own corrections and instructions; follow them "
            "unless the current request says otherwise):\n" + "\n".join(f"- {r['text']}" for r in rs))


# --- the building library: lessons from crashes and fixes, shared by every project of an engine ---------------
MAX_LESSONS_IN_PROMPT = 60
LESSON_CHARS = 12000


SEED_LESSONS = [
    ("seed-gm-01", "avoid", "Every variable a mod's Step or Draw event reads must be set in that object's Create event "
     "(or by whoever creates it, before it runs). Draw can run the same frame the instance appears, so 'set it later "
     "in Step' crashes with 'undefined value'.", "DoAdd :2: undefined value at gml_Object_obj_god_Draw_0"),
    ("seed-gm-02", "avoid", "Before calling variable_struct_get / struct reads on data the mod added, make sure the "
     "struct exists in the shape the game's own code builds (READ how the game creates the same kind of data); a "
     "missing struct gives 'argument 1 incorrect type (undefined)'.", "variable_struct_get argument 1 incorrect type "
     "(undefined) at gml_Script_scr_part"),
    ("seed-gm-03", "avoid", "Never write sprite/asset names as strings where the game expects an asset id, and never "
     "assume saved values are ids: saves hold whatever was written. Store names in saves and convert with "
     "asset_get_index() when loading (check the result isn't -1); old saves must still load.",
     "unable to convert string \"spr_gameover_11\" to int64 (when loading a save)"),
]


def _seeds():
    t = _now()
    return [{"id": i, "text": txt, "engine": "gamemaker", "kind": k, "error": err, "projects": [],
             "status": "confirmed", "source": "studio", "count": 1, "created": t, "updated": "2000-01-01"}
            for i, k, txt, err in SEED_LESSONS]


def load_lessons():
    if not LESSONS.exists():
        return _seeds()
    try:
        return json.loads(LESSONS.read_text(encoding="utf-8"))
    except ValueError:
        return []


def save_lessons(ls):
    MEM.mkdir(parents=True, exist_ok=True)
    tmp = LESSONS.with_suffix(".tmp")
    tmp.write_text(json.dumps(ls, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(LESSONS)


ONLINE_SOURCES = {"deepseek": "DeepSeek (Refuseless)", "venice": "Venice"}   # methods learned from online brains


def add_lesson(text, engine="generic", kind="avoid", error="", project="", status="unconfirmed", source="qwen",
               example="", files=None):
    """kind: avoid (this broke) / works (this pattern is proven). status: unconfirmed until a test passes or the user
    marks the mod working; confirmed after. A repeat of a known lesson raises its count instead of adding it."""
    import difflib
    text = " ".join(text.split())[:600]
    if len(text) < 12:
        return None
    kind = kind if kind in ("avoid", "works") else "avoid"
    with _lock:
        ls = load_lessons()
        for l in ls:
            if l["engine"] == engine and difflib.SequenceMatcher(None, _norm(l["text"]), _norm(text)).ratio() > 0.85:
                l["count"] = l.get("count", 1) + 1
                l["updated"] = _now()
                if project and project not in l.setdefault("projects", []):
                    l["projects"].append(project)
                if status == "confirmed":
                    l["status"] = "confirmed"
                for f in files or []:
                    if f not in l.setdefault("files", []):
                        l["files"].append(f)
                if example and not l.get("example"):
                    l["example"] = example[:900]
                save_lessons(ls)
                return l
        l = {"id": hashlib.sha1(f"{engine}{text}{_now()}".encode()).hexdigest()[:10], "text": text, "engine": engine,
             "kind": kind, "error": " ".join(error.split())[:300], "projects": [project] if project else [],
             "status": status, "source": source, "count": 1, "created": _now(), "updated": _now()}
        if example:
            l["example"] = example[:900]
        if files:
            l["files"] = list(dict.fromkeys(files))[:20]
        ls.append(l)
        save_lessons(ls)
        return l


def update_lesson(lid, **kw):
    with _lock:
        ls = load_lessons()
        for l in ls:
            if l["id"] == lid:
                l.update({k: v for k, v in kw.items() if v is not None})
                l["updated"] = _now()
        save_lessons(ls)


def delete_lesson(lid):
    with _lock:
        save_lessons([l for l in load_lessons() if l["id"] != lid])


def _user_rewrote(project, files):
    """Files (of a learned method) the user changed after the AI wrote them: that method wasn't good enough as is."""
    try:
        p = config.PROJECTS / project
        out = []
        for rel in files or []:
            ai = ai_version(p, rel)
            f = p / rel
            if ai and f.is_file() and f.read_text(encoding="utf-8", errors="replace") != ai["content"]:
                out.append(rel)
        return out
    except Exception:  # noqa: BLE001
        return []


def confirm_lessons(project, why=""):
    """The mod now works (test passed / user said so): the fixes this project's unconfirmed lessons describe held.
    A method learned from an online brain is only confirmed if you didn't rewrite the files it came from."""
    n = 0
    with _lock:
        ls = load_lessons()
        for l in ls:
            if l["status"] == "unconfirmed" and project in l.get("projects", []):
                if l.get("source") in ONLINE_SOURCES:
                    edited = _user_rewrote(project, l.get("files"))
                    if edited:
                        l["held_back"] = "you changed " + ", ".join(edited[:3]) + " after it was written"
                        l["updated"] = _now()
                        continue
                l["status"], l["confirmed_by"], l["updated"] = "confirmed", why[:120], _now()
                l.pop("held_back", None)
                n += 1
        save_lessons(ls)
    return n


_LWORD = re.compile(r"[a-z0-9_]{3,}")
ALWAYS_LESSONS = 15          # the most proven lessons are always shown; the rest are picked for the task at hand


def _relevance(lessons, query):
    """BM25-style score of each lesson against the task text (request + error + recent chat)."""
    import math
    q = set(_LWORD.findall(query.lower()))
    if not q:
        return [0.0] * len(lessons)
    docs_ = [_LWORD.findall((l["text"] + " " + l.get("error", "")).lower()) for l in lessons]
    df = {}
    for d in docs_:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    n = len(docs_)
    out = []
    for d in docs_:
        s = 0.0
        for w in q & set(d):
            s += math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5)) * d.count(w) * 2.2 / (d.count(w) + 1.2)
        out.append(s)
    return out


def lessons_block(engine="generic", query=""):
    """The building library for the prompt. Small library: all of it. Large library: the most proven lessons plus
    the ones that match this task (so it can grow to thousands without crowding the prompt)."""
    ls = [l for l in load_lessons() if l["engine"] in (engine, "all") and l["status"] != "off"
          and not (l.get("source") in ONLINE_SOURCES and l["status"] != "confirmed")]   # online methods: proven only
    if not ls:
        return ""
    rank = {"confirmed": 0, "unconfirmed": 1, "manual": 2}
    ls.sort(key=lambda l: (rank.get(l["status"], 3), -l.get("count", 1)))
    total_n = len(ls)
    if total_n > MAX_LESSONS_IN_PROMPT:
        core = [l for l in ls if l["status"] == "confirmed"][:ALWAYS_LESSONS]
        rest = [l for l in ls if l not in core]
        rel = _relevance(rest, query)
        picked = [l for sc, l in sorted(zip(rel, rest), key=lambda x: -x[0]) if sc > 0]
        picked = picked[:MAX_LESSONS_IN_PROMPT - len(core)]
        ls = core + sorted(picked, key=lambda l: (rank.get(l["status"], 3), -l.get("count", 1)))
    lines, total = [], 0
    for l in ls[:MAX_LESSONS_IN_PROMPT]:
        tag = ("PROVEN" if l["kind"] == "works" else "AVOID") + {"confirmed": "", "manual": ", from the manual"}.get(
            l["status"], ", fix not yet confirmed")
        line = f"- [{tag}] {l['text']}" + (f"  (error was: {l['error'][:140]})" if l.get("error") else "")
        if l.get("example"):
            line += "\n    example:\n" + "\n".join("      " + x for x in l["example"][:500].splitlines())
        if total + len(line) > LESSON_CHARS:
            break
        lines.append(line)
        total += len(line)
    more = (f" (showing {len(lines)} of {total_n}: the most proven ones and those that match this task)"
            if total_n > len(lines) else "")
    return (f"BUILDING LIBRARY for {engine} games{more}: lessons learned the hard way, from real crashes and fixes in this "
            "and other projects, plus rules studied from the engine's manual. AVOID = this breaks a game; PROVEN = this "
            "pattern works. Follow them; if a lesson "
            "doesn't fit this game, say why:\n" + "\n".join(lines))


# --- game notes (per project) -----------------------------------------------------------------
def _notes_file(project_dir: Path):
    return project_dir / "memory.json"


def load_notes(project_dir: Path):
    f = _notes_file(project_dir)
    return json.loads(f.read_text(encoding="utf-8")).get("notes", []) if f.exists() else []


def save_notes(project_dir: Path, notes):
    _notes_file(project_dir).write_text(json.dumps({"notes": notes[-80:]}, indent=1, ensure_ascii=False),
                                        encoding="utf-8")


def add_note(project_dir: Path, text):
    text = text.strip()
    if not text:
        return None
    notes = load_notes(project_dir)
    for n in notes:
        if _norm(n["text"]) == _norm(text):
            n["updated"] = _now()
            save_notes(project_dir, notes)
            return n
    n = {"id": uuid.uuid4().hex[:8], "text": text[:600], "updated": _now()}
    notes.append(n)
    save_notes(project_dir, notes)
    return n


def notes_block(project_dir: Path):
    notes = load_notes(project_dir)
    if not notes:
        return ""
    return ("What you already know about this game (your saved notes; trust them, but re-read a file before "
            "changing it):\n" + "\n".join(f"- {n['text']}" for n in notes[-40:]))


# --- training log + corrections -----------------------------------------------------------------
def _append(path: Path, entry):
    with _lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def log(kind, project, engine, **data):
    entry = {"id": uuid.uuid4().hex[:10], "ts": _now(), "kind": kind, "project": project, "engine": engine}
    entry.update(data)
    _append(TRAIN, entry)
    return entry


def _diff(before, after, n=60):
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), "qwen", "you", lineterm="", n=1))
    return "\n".join(lines[:n]) + ("\n..." if len(lines) > n else "")


def record_correction(project, engine, kind, context, before, after):
    """You changed something Qwen made. Logged for training, queued for learning."""
    if not load_habits()["settings"].get("learn", True) or before == after:
        return None
    entry = log(kind, project, engine, context=context, model=before[:20000], user=after[:20000])
    _append(PENDING, {"id": entry["id"], "kind": kind, "project": project, "engine": engine,
                      "context": context[:300], "diff": _diff(before, after) if "\n" in before + after
                      else f"- {before[:300]}\n+ {after[:300]}"})
    return entry


def pending():
    if not PENDING.exists():
        return []
    return [json.loads(l) for l in PENDING.read_text(encoding="utf-8").splitlines() if l.strip()]


# --- files Qwen wrote (so later edits by you can be recognised) -----------------------------------
def _ai_file_index(project_dir: Path):
    f = project_dir / "work" / "ai_files.json"
    return f, (json.loads(f.read_text(encoding="utf-8")) if f.exists() else {})


def remember_ai_files(project_dir: Path, changes, request):
    f, idx = _ai_file_index(project_dir)
    for c in changes:
        if not c.get("ok") or c.get("kind") not in ("file", "edit"):
            continue
        p = project_dir / c["path"]
        if p.exists() and p.stat().st_size < 400_000:
            idx[c["path"]] = {"content": p.read_text(encoding="utf-8", errors="replace"), "request": request[:500],
                              "ts": _now()}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")


def ai_version(project_dir: Path, rel):
    _, idx = _ai_file_index(project_dir)
    return idx.get(rel)


# --- learning (reflection) -----------------------------------------------------------------------
LEARN_PROMPT = """You maintain a list of the user's habits for a game modding/translation studio.
Below are corrections the user made to work an AI produced (diffs: '-' AI, '+' user), and the current rules.
Find DURABLE, GENERAL preferences that would apply to future work: style, structure, naming, tone, formatting,
where to put things, what to avoid. Ignore one-off content fixes (a single typo, a bug fix, a changed number) and
anything specific to one line of story.
Reply with JSON only:
{"rules": [{"text": "short imperative rule", "scope": "all|code|translate|engine:<engine>", "same_as": "<id of an
existing rule it restates, or null>", "evidence": ["<correction id>", ...]}]}
Return {"rules": []} if nothing general can be learned."""


def learn(llm_chat=None, log_fn=print):
    """Reflect on pending corrections; add/reinforce rules. Returns a summary."""
    from . import llm
    chat = llm_chat or llm.chat
    items = pending()
    if not items:
        log_fn("Memory: nothing new to learn from.")
        return {"learned": 0, "reinforced": 0}
    if _learning.is_set():
        return {"busy": True}
    _learning.set()
    try:
        d = load_habits()
        rules_txt = "\n".join(f"[{r['id']}] ({r['scope']}, seen {r['count']}x) {r['text']}" for r in d["rules"]) or "(none)"
        corr = "\n\n".join(f"[{c['id']}] {c['kind']} in {c['project']} ({c['engine']}): {c['context']}\n{c['diff']}"
                           for c in items[-30:])
        log_fn(f"Memory: learning from {len(items)} correction(s) ...")
        reply = chat([{"role": "system", "content": LEARN_PROMPT},
                      {"role": "user", "content": f"CURRENT RULES:\n{rules_txt}\n\nCORRECTIONS:\n{corr}"}],
                     temperature=0.2, max_tokens=2500, think=True)
        try:
            out = llm.extract_json(reply).get("rules", [])
        except (ValueError, AttributeError):
            out = []
        new = reinf = 0
        by_id = {c["id"]: c for c in items}
        for r in out:
            if not isinstance(r, dict) or not r.get("text"):
                continue
            ex = "; ".join(by_id[e]["context"] for e in r.get("evidence", []) if e in by_id)[:400] or None
            before = {x["id"] for x in load_habits()["rules"]}
            rule = add_rule(r["text"], r.get("scope", "all"), source="learned", example=ex, same_as=r.get("same_as"))
            if rule and rule["id"] in before:
                reinf += 1
            elif rule:
                new += 1
        with _lock:
            PENDING.write_text("", encoding="utf-8")
            d = load_habits()
            d["last_learn"] = _now()
            save_habits(d)
        log_fn(f"Memory: {new} new rule(s), {reinf} reinforced.")
        return {"learned": new, "reinforced": reinf}
    finally:
        _learning.clear()


def maybe_auto_learn(start_job):
    s = load_habits()["settings"]
    n = s.get("auto_learn_after", 5)
    if s.get("learn", True) and n and len(pending()) >= n and not _learning.is_set():
        start_job("memory_learn", "", lambda j: learn(log_fn=j.log))


# --- sync with the backup repo ------------------------------------------------------------------
def sync_up(repo, log_fn=print):
    from . import projects
    api = projects._hf()
    api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)
    for f in (HABITS, TRAIN, LESSONS):
        if f.exists():
            api.upload_file(path_or_fileobj=str(f), path_in_repo=f"memory/{f.name}", repo_id=repo, repo_type="dataset")
    log_fn("Memory uploaded.")


def sync_down(repo, log_fn=print):
    """Fresh instance: merge memory from the repo into the local files."""
    from huggingface_hub import hf_hub_download
    got = 0
    for name in ("habits.json", "training.jsonl", "lessons.json"):
        try:
            p = Path(hf_hub_download(repo, f"memory/{name}", repo_type="dataset", token=config.HF_TOKEN or None,
                                     local_dir=str(MEM / "remote")))
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ not in ("EntryNotFoundError", "RepositoryNotFoundError", "RemoteEntryNotFoundError"):
                log_fn(f"memory download skipped: {e}")
            continue
        if not p.exists():
            continue
        got += 1
        with _lock:
            if name == "lessons.json":
                have = {l["id"]: l for l in load_lessons()}
                for l in json.loads(p.read_text(encoding="utf-8")):
                    if l["id"] not in have or l.get("updated", "") > have[l["id"]].get("updated", ""):
                        have[l["id"]] = l
                save_lessons(list(have.values()))
            elif name == "habits.json":
                remote = json.loads(p.read_text(encoding="utf-8"))
                local = load_habits()
                have = {r["id"]: r for r in local["rules"]}
                for r in remote.get("rules", []):
                    if r["id"] not in have:
                        local["rules"].append(r)
                    elif r.get("updated", "") > have[r["id"]].get("updated", ""):
                        have[r["id"]].update(r)
                local["settings"] = remote.get("settings", local["settings"])
                save_habits(local)
            else:
                seen = set()
                if TRAIN.exists():
                    seen = {json.loads(l)["id"] for l in TRAIN.read_text(encoding="utf-8").splitlines() if l.strip()}
                for l in p.read_text(encoding="utf-8").splitlines():
                    if l.strip() and json.loads(l)["id"] not in seen:
                        _append(TRAIN, json.loads(l))
    if got:
        log_fn(f"Memory restored from {repo}.")
    return got


def stats():
    d = load_habits()
    n_train = sum(1 for _ in open(TRAIN, encoding="utf-8")) if TRAIN.exists() else 0
    return {"rules": len(d["rules"]), "active": sum(1 for r in d["rules"] if r["status"] == "active"),
            "candidates": sum(1 for r in d["rules"] if r["status"] == "candidate"),
            "pending": len(pending()), "training_entries": n_train, "last_learn": d.get("last_learn", ""),
            "settings": d["settings"]}


def content_hash(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:12]


# several Qwen agents (team mode) can learn at the same time: the lessons file is read-changed-written
import threading as _threading  # noqa: E402
_LESSONS_LOCK = _threading.RLock()


def _locked(fn):
    def w(*a, **k):
        with _LESSONS_LOCK:
            return fn(*a, **k)
    w.__name__, w.__doc__ = fn.__name__, fn.__doc__
    return w


for _fn in ("add_lesson", "update_lesson", "confirm_lessons", "save_lessons"):
    if _fn in globals():
        globals()[_fn] = _locked(globals()[_fn])
