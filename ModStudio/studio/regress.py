"""Regression replays: every cloud-test scenario that passed is saved with its test script, and replayed after later
passes. A change that fixes one thing but breaks an earlier working playthrough is caught before the user sees it."""
import hashlib
import json
import re
import time

from . import projects

MAX_CASES = 8


def _file(name):
    return projects.pdir(name) / "work" / "regress" / "cases.json"


def cases(name):
    f = _file(name)
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return []


def _save(name, cs):
    f = _file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cs, ensure_ascii=False, indent=1))
    tmp.replace(f)


def key(gml, keys=()):
    return hashlib.sha1(((gml or "") + "\n" + json.dumps(list(keys or []))).encode()).hexdigest()[:12]


def marks_of(res):
    return [m for m in re.split(r"[,;\s]+", str((res.get("report") or {}).get("marks") or "")) if m]


def record(name, scenario, gml, seconds, keys, res):
    """A passing test: keep it as a playthrough to replay later (the newest MAX_CASES; same script = updated)."""
    if not (gml or "").strip():
        return None
    k = key(gml, keys)
    cs = [c for c in cases(name) if c["id"] != k]
    old = next((c for c in cases(name) if c["id"] == k), {})
    c = {"id": k, "scenario": (scenario or "")[:300], "gml": gml, "seconds": int(seconds), "keys": list(keys or []),
         "marks": marks_of(res), "on": old.get("on", True), "created": old.get("created") or time.strftime("%Y-%m-%d %H:%M"),
         "passed": time.strftime("%Y-%m-%d %H:%M")}
    cs.append(c)
    if len(cs) > MAX_CASES:
        cs = cs[-MAX_CASES:]
    _save(name, cs)
    return c


def set_on(name, cid, on):
    cs = cases(name)
    for c in cs:
        if c["id"] == cid:
            c["on"] = bool(on)
    _save(name, cs)
    return cs


def delete(name, cid):
    cs = [c for c in cases(name) if c["id"] != cid]
    _save(name, cs)
    return cs


def judge(case, res):
    """None when the replay still works; otherwise what broke."""
    st = res.get("status")
    if st in ("stopped", "inconclusive"):
        return None                                   # can't tell on this machine: don't blame the mod
    if st != "ok":
        return f"{st}: {(res.get('error') or '').strip()[:600]}"
    got = set(marks_of(res))
    lost = [m for m in case.get("marks") or [] if m not in got]
    if lost:
        return "it no longer reaches these checkpoints: " + ", ".join(lost[:10])
    return None


def due(name, current_key):
    return [c for c in cases(name) if c.get("on", True) and c["id"] != current_key]


def summary(name):
    cs = cases(name)
    on = [c for c in cs if c.get("on", True)]
    return f"{len(on)} saved playthrough(s) replayed after each pass" if on else ""
