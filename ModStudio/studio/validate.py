"""Checks for files the AI wrote. Problems are sent back to the model so it can fix them itself."""
import json
import py_compile
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from . import projects


def _node():
    return shutil.which("node") or shutil.which("nodejs")


def check_file(name, rel):
    """Return a list of problem strings for one written file (empty = looks fine)."""
    f = projects.resolve(name, rel)
    if not f.exists():
        return [f"{rel}: file missing after write"]
    ext = f.suffix.lower()
    text = f.read_text(encoding="utf-8", errors="replace")
    probs = []
    if ext == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            probs.append(f"{rel}: invalid JSON: {e}")
    elif ext == ".js":
        node = _node()
        if node:
            r = subprocess.run([node, "--check", str(f)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                probs.append(f"{rel}: JavaScript syntax error:\n{(r.stderr or r.stdout)[-800:]}")
        if re.search(r"/js/plugins/[^/]+\.js$", rel):
            probs += _rpgm_plugin_registered(name, f)
    elif ext == ".py":
        try:
            py_compile.compile(str(f), doraise=True)
        except py_compile.PyCompileError as e:
            probs.append(f"{rel}: Python syntax error: {e.msg[-600:]}")
    elif ext == ".rpy":
        probs += _rpy_check(rel, text)
    elif ext == ".gd":
        from . import godot
        probs += godot.gd3_problems(rel, text)
    elif ext in (".xml", ".csproj"):
        try:
            ET.fromstring(text)
        except ET.ParseError as e:
            probs.append(f"{rel}: invalid XML: {e}")
    elif ext in (".gml", ".cs", ".psc", ".lua"):
        if text.count("{") != text.count("}"):
            probs.append(f"{rel}: unbalanced braces ({text.count('{')} '{{' vs {text.count('}')} '}}')")
    return probs


BLOCK_RX = re.compile(r"^(label\s+[\w.]+(\(.*\))?|menu(\s+\w+)?|screen\s+\w+(\(.*\))?|init(\s+-?\d+)?\s+python"
                      r"|python|if\s.+|elif\s.+|else|while\s.+|for\s.+)$")


def _rpy_check(rel, text):
    probs = []
    for i, line in enumerate(text.splitlines(), 1):
        indent = line[:len(line) - len(line.lstrip())]
        if "\t" in indent:
            probs.append(f"{rel}:{i}: Ren'Py does not allow tabs for indentation")
        s = line.split("#", 1)[0].strip() if '"' not in line else line.strip()
        if s and not s.endswith(":") and BLOCK_RX.match(s):
            probs.append(f"{rel}:{i}: block statement must end with ':' -> {s[:80]}")
        if line.count('"') - line.count('\\"') * 1 > 0 and (line.count('"') - line.count('\\"')) % 2:
            probs.append(f"{rel}:{i}: unbalanced quotes")
        if len(probs) > 15:
            break
    return probs


def _rpgm_plugin_registered(name, f):
    """A plugin file does nothing unless plugins.js lists it."""
    p = projects.pdir(name)
    plugin = f.stem
    for cand in ("mod/files/www/js/plugins.js", "mod/files/js/plugins.js", "game/www/js/plugins.js", "game/js/plugins.js"):
        pj = p / cand
        if pj.exists():
            if f'"{plugin}"' in pj.read_text(encoding="utf-8", errors="replace"):
                return []
            if cand.startswith("game/"):
                return [f"{f.name} is not registered in js/plugins.js. Write an updated plugins.js to "
                        f"{cand.replace('game/', 'mod/files/')} that adds {{\"name\":\"{plugin}\",\"status\":true,"
                        f"\"description\":\"...\",\"parameters\":{{}}}}."]
    return []


def check_csproj(name, csproj_rel, log=lambda *_: None):
    """Compile a BepInEx plugin project; return compiler errors."""
    p = projects.pdir(name)
    cs = projects.resolve(name, csproj_rel)
    dotnet = shutil.which("dotnet") or str(Path.home() / ".dotnet" / "dotnet")
    if not Path(dotnet).exists() and not shutil.which("dotnet"):
        return []
    with tempfile.TemporaryDirectory() as tmp:
        r = subprocess.run([dotnet, "build", str(cs), "-c", "Release", f"-p:GameDir={p / 'game'}", "-o", tmp],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    if r.returncode == 0:
        return []
    errs = [l for l in (r.stdout + r.stderr).splitlines() if ": error " in l]
    return [f"{csproj_rel}: build failed:\n" + "\n".join(dict.fromkeys(errs))[:3000]]


def check_gml(name, log=lambda *_: None):
    """Dry-run compile of mod/gml into a temporary data.win (GameMaker compiled games)."""
    from .adapters.gamemaker import find_data, run_utmt, utmt_cli
    from . import config
    p = projects.pdir(name)
    data = find_data(p / "game")
    if not data or not utmt_cli():
        return []
    lines = []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            run_utmt(data, config.TOOLS / "ms_import_code.csx", {"MS_IN": p / "mod" / "gml"},
                     output=Path(tmp) / "test.win", log=lines.append)
        except RuntimeError:
            return ["GML compile failed:\n" + "\n".join(lines)[-3000:]]
    out = "\n".join(lines)
    if re.search(r"error|exception", out, re.I):
        return ["GML compiler reported problems:\n" + out[-3000:]]
    return []


def check_changes(name, changes, log=lambda *_: None):
    probs = []
    gml = False
    csprojs = set()
    for c in changes:
        if not c.get("ok"):
            probs.append(f"{c['path']}: write failed: {c.get('error')}")
            continue
        rel = c["path"]
        if rel.startswith("mod/patches/"):
            continue  # validated when written
        probs += check_file(name, rel)
        if rel.startswith("mod/gml/"):
            gml = True
        if rel.startswith("mod/src/"):
            proj_dir = projects.resolve(name, rel).parent
            while proj_dir.name and proj_dir != projects.pdir(name) / "mod" / "src":
                found = list(proj_dir.glob("*.csproj"))
                if found:
                    csprojs.add(str(found[0].relative_to(projects.pdir(name))))
                    break
                proj_dir = proj_dir.parent
    if gml and not probs:
        log("compiling GML (dry run) ...")
        probs += check_gml(name, log)
    for cp in sorted(csprojs):
        if not probs:
            log(f"building {cp} (check) ...")
            probs += check_csproj(name, cp, log)
    if not probs and projects.settings(name).get("engine") == "godot":
        from . import godot
        if godot.available() and godot.needs_check(changes):
            log("Godot: import + auto-test ...")
            try:
                r = godot.check(name, log)
                probs += [f"Godot auto-test: {x}" for x in r["problems"]]
                if r["problems"] and r.get("output"):
                    probs.append("Godot auto-test output (end):\n" + "\n".join(r["output"].splitlines()[-20:]))
            except Exception as e:  # noqa: BLE001
                log(f"Godot auto-test could not run: {e}")
    return probs
