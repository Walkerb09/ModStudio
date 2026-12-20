"""Godot 4 game builder: make a new game from a proven skeleton, let Qwen write the scenes and GDScript, auto-test it
headless, and export it (Web to play in the page, Windows .exe, Linux, and the Godot project itself).

The game's files work like any other project: the skeleton is the "original" (game/), Qwen's files and edits go to
mod/files/ (JSON data through PATCH), and the playable Godot project is assembled from those layers in
work/godot/src/ (the same layering the export uses). Godot itself (the editor binary, run headless, and the export
templates) is installed once into the tools folder in "self-contained" mode, so it lives on /workspace.

Auto-test: the skeleton reads "-- --autotest" from the command line, plays itself with no waiting, prints
"MS_TEST: ..." checkpoints and quits with "MS_TEST: DONE". check() runs it and turns errors into a list of problems
the coder gets back to fix (validate.check_changes calls it after every change to a Godot game).
"""
import io
import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import config, projects

mimetypes.add_type("application/wasm", ".wasm")          # the Play box streams the engine: must be application/wasm
mimetypes.add_type("application/octet-stream", ".pck")
mimetypes.add_type("text/javascript", ".js")

GODOT_VERSION = "4.7.2"
TAG = f"{GODOT_VERSION}-stable"
RELEASES = f"https://github.com/godotengine/godot/releases/download/{TAG}/"
EDITOR_ZIP = f"Godot_v{TAG}_linux.x86_64.zip"
EDITOR_BIN = f"Godot_v{TAG}_linux.x86_64"
TEMPLATES_TPZ = f"Godot_v{TAG}_export_templates.tpz"
# only what the studio exports (the full template pack is 1.28 GB; these are ~230 MB, read straight out of it)
NEEDED_TEMPLATES = ("version.txt", "web_nothreads_release.zip", "web_nothreads_debug.zip",
                    "windows_release_x86_64.exe", "windows_release_x86_64_console.exe", "linux_release.x86_64")
SKELETONS = {
    "battle": {"label": "Turn-based battle", "dir": Path(__file__).parent / "godot_skeletons" / "battle",
               "about": "Title screen, a party with HP/MP and skills, enemies, speed-ordered turns, a chain of "
                        "battles. Everything about the content is in data/battle.json."},
}
TARGETS = {   # export preset name, output inside work/godot/build/<key>/
    "web": ("Web", "web/index.html"),
    "windows": ("Windows", "windows/{game}.exe"),
    "linux": ("Linux", "linux/{game}.x86_64"),
}
IMPORT_TIMEOUT = 600
TEST_TIMEOUT = 90
_locks = {}
_install_lock = threading.Lock()


# --- install -------------------------------------------------------------------------------------------------------
def home() -> Path:
    return config.TOOLS / "godot"


def binary() -> Path:
    return home() / "godot"


def templates_dir() -> Path:
    return home() / "editor_data" / "export_templates" / f"{GODOT_VERSION}.stable"


def status():
    missing = [t for t in NEEDED_TEMPLATES if not (templates_dir() / t).exists()]
    return {"version": GODOT_VERSION, "editor": binary().exists(), "templates": not missing,
            "ready": binary().exists() and not missing, "missing_templates": missing,
            "kinds": [{"kind": k, "label": v["label"], "about": v["about"]} for k, v in SKELETONS.items()]}


def available():
    return status()["ready"]


class _RangeFile(io.RawIOBase):
    """A read-only, seekable file over HTTP Range requests, so zipfile can pull single members out of a big remote
    archive without downloading all of it."""

    CHUNK = 8 << 20

    def __init__(self, url, on_bytes=lambda n: None):
        super().__init__()
        self.url, self.on_bytes, self.pos = url, on_bytes, 0
        req = urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": "ModStudio"})
        with urllib.request.urlopen(req, timeout=60) as r:
            cr = r.headers.get("Content-Range") or ""
            if r.status != 206 or "/" not in cr:
                raise OSError("the server doesn't allow partial downloads")
            self.size = int(cr.rsplit("/", 1)[1])
            self.url = r.geturl()                       # follow the redirect once
        self.buf_start, self.buf = 0, b""

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _fetch(self, start, n):
        end = min(self.size, start + max(n, self.CHUNK)) - 1
        for attempt in range(4):
            try:
                req = urllib.request.Request(self.url, headers={"Range": f"bytes={start}-{end}",
                                                                "User-Agent": "ModStudio"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = r.read()
                self.on_bytes(len(data))
                return data
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(2 + attempt * 3)

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        b0 = self.pos - self.buf_start
        if not (0 <= b0 and b0 + n <= len(self.buf)):
            self.buf_start, self.buf = self.pos, self._fetch(self.pos, n)
            b0 = 0
        out = self.buf[b0:b0 + n]
        self.pos += len(out)
        return out

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def _download(url, dst: Path, log, label):
    tmp = dst.with_suffix(dst.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "ModStudio"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got, last = 0, 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total and got - last > 8 << 20:
                last = got
                log(f"{label}: {got >> 20}/{total >> 20} MB")
    tmp.replace(dst)


def install(log=print):
    """Download Godot (the Linux editor, run headless) and the export templates the studio uses."""
    if not _install_lock.acquire(blocking=False):
        raise RuntimeError("Godot is already being installed (see the earlier install's progress); wait for it to finish")
    try:
        return _install(log)
    finally:
        _install_lock.release()


def _install(log):
    if True:
        h = home()
        h.mkdir(parents=True, exist_ok=True)
        (h / "._sc_").touch()                                   # self-contained: settings + templates beside it
        if not binary().exists():
            log(f"Downloading Godot {GODOT_VERSION} ...")
            z = h / EDITOR_ZIP
            _download(RELEASES + EDITOR_ZIP, z, log, "Godot editor")
            with zipfile.ZipFile(z) as zf:
                member = next(n for n in zf.namelist() if n.endswith(EDITOR_BIN))
                tmp = h / "godot.part"
                with zf.open(member) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
            tmp.chmod(0o755)
            tmp.replace(binary())
            z.unlink()
        out = subprocess.run([str(binary()), "--headless", "--version"], capture_output=True, text=True, timeout=120)
        log("Godot: " + (out.stdout.strip() or out.stderr.strip()[:200]))
        missing = status()["missing_templates"]
        if missing:
            td = templates_dir()
            td.mkdir(parents=True, exist_ok=True)
            got = [0]

            last = [0, time.time()]

            def count(n):                      # progress every 16 MB, so a slow download never looks frozen
                got[0] += n
                if got[0] - last[0] >= 16 << 20:
                    rate = (got[0] - last[0]) / max(time.time() - last[1], 0.1) / (1 << 20)
                    log(f"  templates: {got[0] >> 20} MB of about 120 MB downloaded ({rate:.1f} MB/s)")
                    last[0], last[1] = got[0], time.time()
            log(f"Reading the export templates out of the template pack ({len(missing)} files, about 230 MB) ...")
            try:
                rf = _RangeFile(RELEASES + TEMPLATES_TPZ, count)
                zf = zipfile.ZipFile(io.BufferedReader(rf, 1 << 20))
            except OSError as e:
                log(f"Partial download not possible ({e}); downloading the whole template pack (1.28 GB) ...")
                full = h / TEMPLATES_TPZ
                _download(RELEASES + TEMPLATES_TPZ, full, log, "templates")
                zf = zipfile.ZipFile(full)
            with zf:
                for i, name in enumerate(missing, 1):
                    log(f"{i}/{len(missing)} template {name}")
                    tmp = td / (name + ".part")
                    with zf.open("templates/" + name) as src, open(tmp, "wb") as out:
                        shutil.copyfileobj(src, out, 1 << 20)
                    tmp.replace(td / name)
            (h / TEMPLATES_TPZ).unlink(missing_ok=True)
            log(f"Templates ready ({got[0] >> 20} MB downloaded).")
        return "Godot is ready: games can be built, tested and exported."


# --- new game -------------------------------------------------------------------------------------------------------
def _set_title(game: Path, title: str):
    pg = game / "project.godot"
    pg.write_text(re.sub(r'config/name="[^"]*"', 'config/name=' + json.dumps(title), pg.read_text()))
    data = game / "data" / "battle.json"
    if data.exists():
        d = json.loads(data.read_text())
        d["title"] = title
        data.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")


def new_game(name, kind="battle", title=""):
    """A new project whose game is a working Godot skeleton."""
    if kind not in SKELETONS:
        raise ValueError(f"no game skeleton '{kind}' (have: {', '.join(SKELETONS)})")
    name = projects.create(name)
    p = projects.pdir(name)
    game = p / "game"
    if any(game.iterdir()):
        raise ValueError(f"project {name} already has a game in it; pick a new project name")
    shutil.copytree(SKELETONS[kind]["dir"], game, dirs_exist_ok=True)
    _set_title(game, title or name)
    projects.save_settings(name, {"engine": "godot", "godot_kind": kind, "source": "", "target": "English"})
    return name


# --- assemble / run -------------------------------------------------------------------------------------------------
def _lock(name):
    return _locks.setdefault(name, threading.Lock())


def game_name(name):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", projects.settings(name).get("name") or name).strip("_") or "game"


def src_dir(name) -> Path:
    return projects.pdir(name) / "work" / "godot" / "src"


def build_dir(name) -> Path:
    return projects.pdir(name) / "work" / "godot" / "build"


PRESETS = """[preset.0]

name="Web"
platform="Web"
runnable=true
export_filter="all_resources"
include_filter="data/*,*.json,*.txt,*.csv"
exclude_filter=""
export_path=""

[preset.0.options]

variant/extensions_support=false
variant/thread_support=false
vram_texture_compression/for_desktop=true
vram_texture_compression/for_mobile=false
html/canvas_resize_policy=2
html/focus_canvas_on_start=true
progressive_web_app/enabled=false

[preset.1]

name="Windows"
platform="Windows Desktop"
runnable=true
export_filter="all_resources"
include_filter="data/*,*.json,*.txt,*.csv"
exclude_filter=""
export_path=""

[preset.1.options]

binary_format/embed_pck=true
binary_format/architecture="x86_64"
application/modify_resources=false
codesign/enable=false

[preset.2]

name="Linux"
platform="Linux"
runnable=true
export_filter="all_resources"
include_filter="data/*,*.json,*.txt,*.csv"
exclude_filter=""
export_path=""

[preset.2.options]

binary_format/embed_pck=true
binary_format/architecture="x86_64"
"""


def assemble(name, log=print) -> Path:
    """The playable Godot project: the skeleton (game/), then translations and JSON patches (out/), then Qwen's
    files (mod/files/). Godot's import cache (.godot/) is kept between runs so re-imports are quick."""
    p = projects.pdir(name)
    projects.build_out(name, log)
    patched = set(projects.changed_files(name)["json_patches"])
    files = {}
    for base in (p / "game", p / "out", p / "mod" / "files"):
        if not base.exists():
            continue
        for f in base.rglob("*"):
            rel = f.relative_to(base).as_posix()
            if f.is_file() and not rel.startswith(".godot/") and not (base.name == "files" and rel in patched):
                files[rel] = f
    src = src_dir(name)
    src.mkdir(parents=True, exist_ok=True)
    for f in list(src.rglob("*")):                 # drop files that no longer exist in any layer
        rel = f.relative_to(src).as_posix()
        if f.is_file() and not rel.startswith(".godot/") and rel not in files and rel != "export_presets.cfg" \
                and not rel.endswith(".import"):
            f.unlink()
    for rel, f in files.items():
        dst = src / rel
        if dst.exists() and dst.stat().st_size == f.stat().st_size and dst.read_bytes() == f.read_bytes():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
    (src / "export_presets.cfg").write_text(PRESETS)
    if not (src / "project.godot").exists():
        raise FileNotFoundError("this project has no project.godot: it isn't a Godot game made in the studio")
    return src


def _run(args, cwd, timeout, idle=None):
    """Run Godot, return (output, exit code, or None when it was stopped: over `timeout` seconds in all, or `idle`
    seconds without printing anything)."""
    proc = subprocess.Popen([str(binary()), "--headless", *args], cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")
    lines, last = [], [time.time()]

    def reader():
        for ln in proc.stdout:
            lines.append(ln)
            last[0] = time.time()
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    t0 = time.time()
    while proc.poll() is None:
        now = time.time()
        if now - t0 > timeout or (idle and now - last[0] > idle):
            proc.kill()
            proc.wait()
            th.join(2)
            return "".join(lines), None
        time.sleep(0.2)
    th.join(5)
    return "".join(lines), proc.returncode


LINT = """extends SceneTree
# Mod Studio lint: load every script on its own so each one's parse errors show with its own file and line.
func _initialize() -> void:
	var bad := 0
	for path in _scripts("res://"):
		var s = ResourceLoader.load(path, "", ResourceLoader.CACHE_MODE_IGNORE)
		if s == null or (s is Script and not (s as Script).can_instantiate() and not (s.has_method("is_abstract") and s.is_abstract())):
			print("MS_LINT_FAIL: " + path)
			bad += 1
	print("MS_LINT_DONE: %d" % bad)
	quit(1 if bad else 0)

func _scripts(dir: String) -> PackedStringArray:
	var out := PackedStringArray()
	for f in DirAccess.get_files_at(dir):
		if f.ends_with(".gd"):
			out.append(dir.path_join(f))
	for d in DirAccess.get_directories_at(dir):
		if not d.begins_with("."):
			out.append_array(_scripts(dir.path_join(d)))
	return out
"""


def lint(name, src):
    """Every .gd file loaded on its own: (problems, scripts that failed)."""
    f = src.parent / "ms_lint.gd"
    f.write_text(LINT)
    out, code = _run(["--path", str(src), "--script", str(f)], src, 180, idle=60)
    probs, _, _ = parse(out, name)
    failed = re.findall(r"MS_LINT_FAIL: (\S+)", out)
    if code is None or "MS_LINT_DONE" not in out:
        probs.append("the script check didn't finish: " + (out.strip().splitlines() or ["no output"])[-1][:300])
    probs += [f"{where_is(name, r)} doesn't load (see the error for it above)" for r in failed
              if not any(r.replace("res://", "") in p for p in probs)]
    return probs, failed


ANSI = re.compile(r"\x1b\[[0-9;]*m")
NOISE = ("GPU stall", "Unicode parsing error", "OpenGL API", "Godot Engine v")


def where_is(name, res_path):
    """res://scripts/battle.gd -> the project path Qwen should READ/EDIT."""
    rel = res_path.replace("res://", "")
    p = projects.pdir(name)
    if (p / "mod" / "files" / rel).exists():
        return f"mod/files/{rel}"
    return f"mod/files/{rel} (the original is game/{rel})" if (p / "game" / rel).exists() else f"mod/files/{rel}"


def parse(output, name=None):
    """Godot's output -> problems (errors), warnings and MS_TEST markers."""
    lines = [ANSI.sub("", ln).rstrip() for ln in output.splitlines()]
    problems, warnings, markers = [], [], []
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("MS_TEST:"):
            markers.append(s[8:].strip())
            continue
        if not s or any(n in s for n in NOISE):
            continue
        at = ""
        if i + 1 < len(lines) and lines[i + 1].strip().startswith("at:"):
            at = lines[i + 1].strip()[3:].strip()
            m = re.search(r"\((res://[^):]+)(?::(\d+))?\)", at)
            if m:
                at = (where_is(name, m.group(1)) if name else m.group(1)) + (f" line {m.group(2)}" if m.group(2) else "")
            elif not m:
                at = ""                                   # engine source locations mean nothing to Qwen
        if s.startswith(("SCRIPT ERROR:", "ERROR:", "USER ERROR:", "USER SCRIPT ERROR:")):
            msg = s.split(":", 1)[1].strip()
            item = msg + (f"  [{at}]" if at else "")
            if item not in problems:
                problems.append(item)
        elif s.startswith(("WARNING:", "USER WARNING:", "SCRIPT WARNING:")):
            msg = s.split(":", 1)[1].strip() + (f"  [{at}]" if at else "")
            if msg not in warnings:
                warnings.append(msg)
    return problems, warnings, markers


def check(name, log=print, timeout=TEST_TIMEOUT):
    """Import the project, then play the auto-test headless. Returns a report; report["problems"] is empty when the
    game loads, runs every battle and reaches MS_TEST: DONE without an error."""
    if not available():
        raise RuntimeError("Godot isn't installed yet: click Install Godot on the Build tab first")
    with _lock(name):
        src = assemble(name, log)
        log("Godot: importing the project ...")
        out1, code1 = _run(["--path", str(src), "--import"], src, IMPORT_TIMEOUT)
        p1, w1, _ = parse(out1, name)
        log("Godot: checking every script ...")
        lp, failed = lint(name, src)
        p1 += [x for x in lp if x not in p1]
        t0 = time.time()
        if failed or code1 is None:
            out2, code2 = "(the auto-test didn't run: fix the scripts that don't load first)", 1
        else:
            log("Godot: running the auto-test ...")
            out2, code2 = _run(["--path", str(src), "--", "--autotest"], src, timeout, idle=30)
        secs = time.time() - t0
        p2, w2, markers = parse(out2, name)
        problems = p1 + [x for x in p2 if x not in p1]
        done = any(m.startswith("DONE") for m in markers)
        fails = [m[4:].strip() for m in markers if m.startswith("FAIL")]
        problems += [f"auto-test failed: {f}" for f in fails]
        if code2 is None:
            problems.append(f"the game was stopped: no output for 30s or over {timeout}s in all (stuck in a loop, or waiting for "
                            "input the auto-test doesn't give? Every waiting point must use Game.wait() or skip input "
                            "when Game.autotest is true)")
        elif not done and not problems:
            problems.append("the game quit without reaching 'MS_TEST: DONE' (exit code %s). The auto-test must end "
                            "with Game.test_mark(\"DONE ...\") and get_tree().quit()" % code2)
        report = {"ok": not problems, "problems": problems, "warnings": (w1 + w2)[:30], "markers": markers,
                  "done": done, "seconds": round(secs, 1), "time": time.time(),
                  "output": "\n".join(ANSI.sub("", out2).splitlines()[-80:])}
        f = projects.pdir(name) / "work" / "godot" / "last_check.json"
        f.write_text(json.dumps(report, indent=1, ensure_ascii=False))
        for m in markers:
            log("  " + m)
        log("Auto-test passed." if report["ok"] else "Auto-test found problems:\n  " + "\n  ".join(problems))
        return report


def last_check(name):
    f = projects.pdir(name) / "work" / "godot" / "last_check.json"
    return json.loads(f.read_text()) if f.exists() else None


def report_text(r):
    lines = [("PASSED" if r["ok"] else "FAILED") + f" in {r['seconds']}s"]
    if r["markers"]:
        lines.append("Checkpoints: " + " | ".join(r["markers"][:40]))
    if r["problems"]:
        lines.append("Problems:\n- " + "\n- ".join(r["problems"][:25]))
    if r["warnings"]:
        lines.append("Warnings:\n- " + "\n- ".join(r["warnings"][:10]))
    if not r["ok"]:
        lines.append("Last output:\n" + "\n".join(r["output"].splitlines()[-25:]))
    return "\n".join(lines)


def export(name, targets=("web",), log=print):
    """Export the game. Web goes to the page's Play box; the others (and the Godot project) become download zips in
    exports/. Returns {"files": [...], "web": bool}."""
    if not available():
        raise RuntimeError("Godot isn't installed yet: click Install Godot on the Build tab first")
    p = projects.pdir(name)
    gname = game_name(name)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    files, web = [], False
    with _lock(name):
        src = assemble(name, log)
        log("Godot: importing the project ...")
        out, _ = _run(["--path", str(src), "--import"], src, IMPORT_TIMEOUT)
        errs, _, _ = parse(out, name)
        if errs:
            log("Import errors (exporting anyway):\n  " + "\n  ".join(errs[:10]))
        for t in targets:
            if t == "project":
                dst = p / "exports" / f"{gname}-godot-project-{stamp}.zip"
                with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
                    for f in sorted(src.rglob("*")):
                        rel = f.relative_to(src).as_posix()
                        if f.is_file() and not rel.startswith(".godot/"):
                            z.write(f, f"{gname}/{rel}")
                files.append(dst.name)
                log(f"Godot project: {dst.name} (open project.godot in Godot {GODOT_VERSION} to keep editing)")
                continue
            preset, rel_out = TARGETS[t]
            od = build_dir(name) / t
            shutil.rmtree(od, ignore_errors=True)
            od.mkdir(parents=True)
            target = build_dir(name) / rel_out.format(game=gname)
            log(f"Exporting {preset} ...")
            out, code = _run(["--path", str(src), "--export-release", preset, str(target)], src, 900)
            errs, _, _ = parse(out, name)
            if not target.exists():
                raise RuntimeError(f"{preset} export failed: " + ("; ".join(errs[:5]) or out[-800:]))
            if t == "web":
                web = True
                dst = p / "exports" / f"{gname}-web-{stamp}.zip"   # ready for itch.io (upload as an HTML game)
            else:
                dst = p / "exports" / f"{gname}-{t}-{stamp}.zip"
            with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
                for f in sorted(od.rglob("*")):
                    if f.is_file():
                        z.write(f, f.relative_to(od).as_posix())
            files.append(dst.name)
            log(f"{preset}: {dst.name} ({dst.stat().st_size >> 20} MB)")
    return {"files": files, "web": web}


def web_file(name, rel) -> Path:
    root = (build_dir(name) / "web").resolve()
    f = (root / rel).resolve()
    if root not in f.parents or not f.is_file():
        raise FileNotFoundError("not exported for the web yet")
    return f


def web_ready(name):
    try:
        return (build_dir(name) / "web" / "index.html").exists()
    except FileNotFoundError:
        return False


# --- Godot 3 habits (caught at once, before Godot even runs) ---------------------------------------------------------
GD3 = [
    (r"^\s*onready\s+var\b", "'onready var' is Godot 3: use '@onready var'"),
    (r"^\s*export(\s*\(.*\))?\s+var\b", "'export var' is Godot 3: use '@export var' (typed: @export var hp: int = 10)"),
    (r"^\s*tool\s*$", "'tool' is Godot 3: use '@tool' on the first line"),
    (r"\byield\s*\(", "yield() is Godot 3: use 'await' (await get_tree().process_frame, await some_signal)"),
    (r"\.connect\(\s*\"[A-Za-z_]+\"\s*,\s*self\b", "connect(\"signal\", self, \"method\") is Godot 3: use node.signal_name.connect(method)"),
    (r"\bFile\.new\(\)", "File is Godot 3: use FileAccess.open(path, FileAccess.READ)"),
    (r"\bDirectory\.new\(\)", "Directory is Godot 3: use DirAccess.open(path)"),
    (r"\.instance\(\)", ".instance() is Godot 3: use .instantiate()"),
    (r"\bKinematicBody2D\b", "KinematicBody2D is Godot 3: use CharacterBody2D (velocity + move_and_slide())"),
    (r"\bmove_and_slide\(\s*[^)\s]", "move_and_slide() takes no arguments in Godot 4: set velocity first"),
    (r"\bparse_json\(|\bto_json\(", "parse_json()/to_json() are Godot 3: use JSON.parse_string() / JSON.stringify()"),
    (r"\brand_range\(", "rand_range() is Godot 3: use randf_range()"),
    (r"\bdeg2rad\(|\brad2deg\(", "deg2rad/rad2deg are Godot 3: use deg_to_rad/rad_to_deg"),
    (r"\bstepify\(", "stepify() is Godot 3: use snapped()"),
    (r"\.empty\(\)", ".empty() is Godot 3: use .is_empty()"),
    (r"\bPoolStringArray\b|\bPoolIntArray\b|\bPoolVector2Array\b", "Pool*Array is Godot 3: use PackedStringArray / PackedInt32Array / PackedVector2Array"),
    (r"\bTween\.new\(\)", "Tween.new() is Godot 3: use create_tween()"),
    (r"\bOS\.get_ticks_msec\(", "OS.get_ticks_msec() is Godot 3: use Time.get_ticks_msec()"),
]


def gd3_problems(rel, text):
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        for rx, msg in GD3:
            if re.search(rx, line):
                out.append(f"{rel} line {i}: {msg}")
    if text and "\n    " in text and "\n\t" in text:
        out.append(f"{rel}: mixes tab and space indentation (use tabs)")
    return out


# --- for the coder ---------------------------------------------------------------------------------------------------
CHECK_EXT = (".gd", ".tscn", ".tres", ".json", ".godot", ".cfg", ".gdshader")


def needs_check(changes):
    return any(c.get("ok") and c["path"].lower().endswith(CHECK_EXT) for c in changes)


ENGINE_PROMPT = f"""Engine: Godot {GODOT_VERSION} (GDScript 2.0), a game the studio is BUILDING from a working skeleton. The
project root (res://) is the game: res://scripts/x.gd is the project file mod/files/scripts/x.gd (the original skeleton
is game/scripts/x.gd; READ it there before the first change, then EDIT it through the mod/files path). New files: FILE
mod/files/<res path>. The content data (party, enemies, skills, battles, texts) is JSON in data/: change it with PATCH
mod/files/data/battle.json, never by rewriting it. Art goes to res://art/ (ART target "mod/files/art/name.png") and is
referenced as "res://art/name.png" (e.g. a combatant's "sprite", a battle's "background").
Rules that keep it running (Godot 4, NOT Godot 3):
- Godot 4 syntax only: @export / @onready (not export / onready), signal.connect(callable) and
  button.pressed.connect(_on_x) (not connect("pressed", self, "_on_x")), await (not yield), super() (not .func()),
  FileAccess / DirAccess (not File / Directory), Node.instantiate() (not instance()), Callable / .bind(),
  TileMapLayer, CharacterBody2D with velocity + move_and_slide() (no arguments), deg_to_rad, JSON.parse_string().
- Warnings like an inferred Variant type are ERRORS in this project: give a type when ":=" can't infer one
  (var x: Array[Combatant] = a if c else b; var box: BoxContainer = ...; var n: int = dict.get("n", 0)).
- Don't name a variable after a built-in member (name, position, size, scale, visible...) in a Node script.
- Indent with TABS. Keep every script's class_name unique. Autoload "Game" (scripts/game.gd) holds the data and
  the auto-test helpers.
- THE AUTO-TEST: every change is tested by running the game headless with "-- --autotest". When Game.autotest is
  true the game must play itself with no input (auto-pick actions), wait only through Game.wait() (instant in the
  test), print checkpoints with Game.test_mark("...") and end with Game.test_mark("DONE ...") then
  get_tree().quit(). Keep this working in anything you add (a new menu, shop or cutscene needs an autotest path).
  The problems it finds come back to you: fix them at the file and line given. <<<GODOTCHECK>>> runs it on demand.
- Build UI in code like the skeleton (Control nodes, Buttons with pressed.connect) or in .tscn files written in the
  format=3 text format with ExtResource ids; prefer code, it's easier to get right."""


if __name__ == "__main__":          # python3 -m studio.godot install | status
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "install":
        print(install())
    else:
        print(json.dumps(status(), indent=1))
