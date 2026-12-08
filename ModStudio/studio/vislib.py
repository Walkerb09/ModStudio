"""Visual library: what Qwen learns about drawing characters and game styles, kept across projects.

One record per character or style: notes (what worked, what keeps going wrong, prompt tricks), the outcome of every
character test (score, problems, which model / LoRA / weight was used) and the best setup found so far. When a later
task involves that character or style, the record goes into Qwen's instructions, so the next game starts where the
last one ended.
"""
import json
import re
import threading
import time

from . import config, projects

MAX_NOTES = 40
MAX_TESTS = 30
_lock = threading.Lock()


def root():
    d = config.DATA / "vislib"
    d.mkdir(parents=True, exist_ok=True)
    return d


def slug(s):
    return (re.sub(r"[^a-z0-9]+", "_", str(s).strip().lower()).strip("_") or "x")[:50]


def _file(name, kind):
    return root() / f"{kind}--{slug(name)}.json"


def get(name, kind="character"):
    f = _file(name, kind)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"name": str(name).strip(), "kind": kind, "notes": [], "tests": [], "best": None}


def _put(rec):
    _file(rec["name"], rec["kind"]).write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
    return rec


def note(name, text, project="", kind="character", source="qwen"):
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:600]
    if not text or not str(name).strip():
        raise ValueError("a note needs a name and text")
    with _lock:
        rec = get(name, kind)
        low = text.lower()
        rec["notes"] = [n for n in rec["notes"] if n["text"].lower() != low]
        rec["notes"].append({"text": text, "project": project, "date": time.strftime("%Y-%m-%d"), "source": source})
        rec["notes"] = rec["notes"][-MAX_NOTES:]
        return _put(rec)


def delete_note(name, kind, index):
    with _lock:
        rec = get(name, kind)
        if 0 <= int(index) < len(rec["notes"]):
            rec["notes"].pop(int(index))
        return _put(rec)


def record_test(name, project, score, problems, setup):
    """setup: {"model", "lora": "trained"|"imported:<slug>"|..., "weight", "prompt_extra"}"""
    with _lock:
        rec = get(name, "character")
        t = {"date": time.strftime("%Y-%m-%d %H:%M"), "project": project, "score": score,
             "problems": [str(p)[:160] for p in (problems or [])][:6], "setup": setup}
        rec["tests"] = (rec["tests"] + [t])[-MAX_TESTS:]
        if isinstance(score, (int, float)) and (not rec.get("best") or score >= (rec["best"].get("score") or 0)):
            rec["best"] = t
        return _put(rec)


def listing():
    out = []
    for f in sorted(root().glob("*.json")):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            out.append(r)
        except (OSError, json.JSONDecodeError):
            pass
    return out


def _render(rec, n_notes=8):
    lines = [f"{rec['kind'].title()} {rec['name']}:"]
    b = rec.get("best")
    if b:
        s = b.get("setup") or {}
        lines.append(f"  best test so far: score {b.get('score')} ({b.get('date')}, {b.get('project')}) with model "
                     f"{s.get('model')}, {s.get('lora')}" + (f" weight {s.get('weight')}" if s.get("weight") else "")
                     + (f"; problems then: {'; '.join(b.get('problems') or [])}" if b.get("problems") else ""))
    recent = [t for t in rec.get("tests", [])[-3:] if t is not b]
    for t in recent:
        lines.append(f"  test {t['date']}: score {t.get('score')}" + (f" - {'; '.join(t['problems'][:3])}" if t.get("problems") else ""))
    for nt in rec.get("notes", [])[-n_notes:]:
        lines.append(f"  - {nt['text']}" + (f" ({nt['project']})" if nt.get("project") else ""))
    return "\n".join(lines)


def relevant(project, text=""):
    """Records for characters/styles this project uses or the task mentions."""
    names = set()
    try:
        from . import charlora, style
        for m in charlora.enabled(project):
            names.add(("character", m["name"].lower()))
        lora = style.config_for(project).get("lora") or {}
        for c in lora.get("characters", []):
            names.add(("character", c["name"].lower()))
    except Exception:  # noqa: BLE001
        pass
    low = (text or "").lower()
    out = []
    for rec in listing():
        key = (rec["kind"], rec["name"].lower())
        if key in names or (rec["kind"] == "style" and rec["name"].lower() == str(project).lower()) \
                or (len(rec["name"]) > 2 and re.search(r"\b" + re.escape(rec["name"].lower()) + r"\b", low)):
            out.append(rec)
    return out


def prompt_block(project, text=""):
    recs = [r for r in relevant(project, text) if r.get("notes") or r.get("tests")]
    if not recs:
        return ""
    body = "\n".join(_render(r) for r in recs[:8])
    return ("Visual library (what you learned drawing these before, in this and other projects; build on it, and "
            "add to it with <<<VISNOTE Name: what you learned>>> when something works or keeps failing):\n" + body[:3000])
