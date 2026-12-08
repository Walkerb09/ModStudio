"""'Game crashed' helper: turn an in-game error report into a fix request for Qwen with all the code it needs.

Reads the call chain from the error text:
- GameMaker: code entry names (gml_Object_obj_god_Step_0, gml_Script_scr_part, ...). A gml_Script_<fn> is found in
  the global script that defines `function <fn>(` (decompiled code in work/code/gml, the mod's in mod/gml).
- JavaScript (RPG Maker MV/MZ): "at ... (js/plugins/Foo.js:123:45)" -> lines around 123 of that file.
- Ren'Py / Python: 'File "game/script.rpy", line 45' -> lines around 45.
Each piece is given as the mod's version (if the mod changed it) and the game's original, so Qwen can see what the
mod changed in the code that crashed.
"""
import re
from pathlib import Path

from . import projects

GML_RX = re.compile(r"\bgml_(?:Object|Script|GlobalScript|RoomCC|Room|Timeline)_[A-Za-z0-9_]+")
FILE_LINE_RX = re.compile(r"""([\w./\\-]+\.(?:js|rpy|rpym|py|cs|lua|gml|json|txt))["')]?(?:,\s*line\s+|:)(\d+)""")
MAX_PER_FILE = 24_000
MAX_TOTAL = 90_000
AROUND = 45

FIX_RULES = """How to fix it:
1. Find the ROOT CAUSE, not just the line that crashed: usually a variable, struct, array, id or asset the mod
   added or changed that is undefined, missing or the wrong type when this code runs (check the order things run in:
   Create before Step/Draw, scripts called before their data is set up, a room/scene switch).
2. Fix it in the mod's own code/data. Only change the game's original systems if there's no other way, and then as
   little as possible: other scenes use them too.
3. Make your new data fit the structure the game's code expects (READ how the game builds the same kind of data).
4. Use EDIT for changes (only the lines that change). Say in two lines what was wrong and what you changed.
5. Check the BUILDING LIBRARY in your instructions: if a lesson there covers this, follow it. Then save the general
   lesson from this crash: <<<LESSON [avoid] what broke and what to do instead>>>"""


def _read(f, limit=MAX_PER_FILE):
    t = f.read_text(encoding="utf-8", errors="replace")
    return t if len(t) <= limit else t[:limit] + f"\n... (cut at {limit} chars of {len(t)})"


def _gml_dirs(p):
    return p / "mod" / "gml", p / "work" / "code" / "gml"


def _script_file(p, entry):
    """gml_Script_scr_part -> the gml file that defines function scr_part (mod version first)."""
    fn = entry[len("gml_Script_"):]
    mod, orig = _gml_dirs(p)
    for d in (mod, orig):
        f = d / f"gml_GlobalScript_{fn}.gml"
        if f.exists():
            return f.name
    rx = re.compile(r"\bfunction\s+" + re.escape(fn) + r"\s*\(")
    for d in (mod, orig):
        if d.is_dir():
            for f in sorted(d.glob("gml_GlobalScript_*.gml")):
                try:
                    if rx.search(f.read_text(encoding="utf-8", errors="replace")):
                        return f.name
                except OSError:
                    continue
    return None


def _function_slice(text, fn, limit=MAX_PER_FILE):
    """Just the function body when a global script is big (several functions in one file)."""
    if len(text) <= limit:
        return text
    m = re.search(r"\bfunction\s+" + re.escape(fn) + r"\s*\(", text)
    if not m:
        return text[:limit] + "\n... (cut)"
    start = text.rfind("\n", 0, m.start()) + 1
    depth, i, seen = 0, m.end(), False
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
            seen = True
        elif c == "}":
            depth -= 1
            if seen and depth == 0:
                break
        i += 1
    return f"(function {fn} only; the file has more)\n" + text[start:i + 1][:limit]


def _numbered(text, line, around=AROUND):
    lines = text.splitlines()
    lo, hi = max(1, line - around), min(len(lines), line + around)
    return "\n".join(f"{n}{' >>' if n == line else ':  '} {lines[n - 1]}" for n in range(lo, hi + 1)) + \
        f"\n(lines {lo}-{hi} of {len(lines)}; >> = the line in the error)"


def gather(name, error_text):
    """-> {"chain": [names], "pieces": [{"label", "path", "kind": mod|original, "code"}], "missing": [names]}"""
    p = projects.pdir(name)
    mod_dir, orig_dir = _gml_dirs(p)
    chain, pieces, missing, seen = [], [], [], set()
    total = 0

    def add(label, path, kind, code):
        nonlocal total
        if total >= MAX_TOTAL:
            return
        code = code[:MAX_TOTAL - total]
        total += len(code)
        pieces.append({"label": label, "path": path, "kind": kind, "code": code})

    for entry in dict.fromkeys(GML_RX.findall(error_text)):
        chain.append(entry)
        fname = _script_file(p, entry) if entry.startswith("gml_Script_") else f"{entry}.gml"
        if not fname or fname in seen:
            if not fname:
                missing.append(entry)
            continue
        seen.add(fname)
        fn = entry[len("gml_Script_"):] if entry.startswith("gml_Script_") else None
        found = False
        for d, kind in ((mod_dir, "mod"), (orig_dir, "original")):
            f = d / fname
            if f.exists():
                found = True
                text = f.read_text(encoding="utf-8", errors="replace")
                code = _function_slice(text, fn) if fn else (text if len(text) <= MAX_PER_FILE else
                                                              text[:MAX_PER_FILE] + "\n... (cut)")
                add(entry, str(f.relative_to(p)), kind, code)
        if not found:
            missing.append(entry)

    for path, line in FILE_LINE_RX.findall(error_text):
        rel = path.replace("\\", "/").lstrip("./")
        key = (rel, line)
        if key in seen:
            continue
        seen.add(key)
        chain.append(f"{rel}:{line}")
        cands = []
        for base in (p / "mod" / "files", p / "game"):
            for r in (rel, rel.split("/", 1)[-1] if "/" in rel else rel):
                f = base / r
                if f.exists() and f.is_file():
                    cands.append((f, "mod" if base.name == "files" else "original"))
                    break
            else:
                hits = sorted(base.rglob(Path(rel).name)) if base.exists() else []
                hits = [h for h in hits if str(h).replace("\\", "/").endswith(rel.split("/")[-1])]
                if hits:
                    cands.append((hits[0], "mod" if base.name == "files" else "original"))
        if not cands:
            missing.append(f"{rel}:{line}")
            continue
        for f, kind in cands:
            add(f"{rel}:{line}", str(f.relative_to(p)), kind, _numbered(f.read_text(encoding="utf-8",
                                                                                  errors="replace"), int(line)))
    return {"chain": chain, "pieces": pieces, "missing": missing}


def changed_files(name):
    p = projects.pdir(name)
    out = []
    for sub in ("mod/gml", "mod/files", "mod/patches"):
        d = p / sub
        if d.exists():
            out += [str(f.relative_to(p)) for f in sorted(d.rglob("*")) if f.is_file()][:60]
    return out[:120]


def message(name, error_text, when=""):
    """The fix request sent to Qwen, plus what was found (for the UI)."""
    g = gather(name, error_text)
    from . import coder
    first = next((l for l in error_text.splitlines() if l.strip() and not set(l.strip()) <= set("#_-")), "")
    coder._LAST_ERROR[name] = " ".join(x.strip() for x in error_text.strip().splitlines()[:12]
                                       if x.strip() and not set(x.strip()) <= set("#_-"))[:300] or first
    parts = ["The modded game CRASHED. Error report from the game:", "```", error_text.strip()[:6000], "```"]
    if when.strip():
        parts.append(f"It happens: {when.strip()}")
    if g["chain"]:
        parts.append("Call chain (innermost first): " + " <- ".join(g["chain"]))
    for pc in g["pieces"]:
        tag = "THE MOD'S VERSION (this is what runs)" if pc["kind"] == "mod" else (
            "game's ORIGINAL" + (" (the mod changed this file: compare with the mod's version above)"
                                 if any(x["label"] == pc["label"] and x["kind"] == "mod" for x in g["pieces"])
                                 else " (not changed by the mod)"))
        parts.append(f"--- {pc['label']}: {pc['path']} [{tag}] ---\n{pc['code']}")
    if g["missing"]:
        parts.append("Not found in the project (READ or SEARCH for them if needed): " + ", ".join(g["missing"]))
    ch = changed_files(name)
    if ch:
        parts.append("Files the mod has changed or added so far: " + ", ".join(ch))
    from . import known_good
    kg = known_good.crash_context(name)
    if kg:
        parts.append(kg.strip())
    parts.append(FIX_RULES)
    return {"text": "\n\n".join(parts), "chain": g["chain"], "found": [f"{x['path']} ({x['kind']})" for x in g["pieces"]],
            "missing": g["missing"]}
