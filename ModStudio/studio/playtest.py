"""Test in the cloud: run the modded game on this machine and catch crashes before the user plays it.

1. build: export the mod (build_out), then assemble a full game folder in work/playtest/run (the original files are
   hard-linked, never modified; changed files are real copies).
2. GameMaker: add a hidden test object to a copy of data.win (tools/ms_test_inject.csx). Its Create event installs
   exception_unhandled_handler, which writes the crash (message + call stack) to ms_test_result.txt; its Step event
   runs the scenario (GML that Qwen writes) and writes "OK" + ends the game after the test time.
3. run the game's own .exe under Wine on a virtual screen (Xvfb), with optional key presses (xdotool), taking
   screenshots. Saves the user put in projects/<name>/playtest_saves are copied into the game's save folder first.
4. result: ok / crash (with the game's error text) / timeout / no_start, plus screenshots.
Needs: wine, Xvfb (install_testing.sh). Other engines get a smoke test: launch, watch, screenshots.
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import config, projects

DISPLAY = ":77"
RESULT = "ms_test_result.txt"
BEAT = "ms_test_beat.txt"
FROZEN_AFTER = 25        # no heartbeat for this long while the game is still open = frozen
FPS = 60


def tools(engine=None):
    """-> {"wine": path|None, "xvfb": path|None, "xdotool": path|None, "ready": bool, "missing": [...]}
    RPG Maker MV/MZ only needs the headless browser (Playwright + Chromium)."""
    if engine == "rpgmaker":
        from . import webtest
        if webtest.available():
            return {"wine": None, "xvfb": None, "xdotool": None, "ready": True, "missing": [], "browser": True}
    w = shutil.which("wine") or shutil.which("wine64")
    x = shutil.which("Xvfb")
    d = shutil.which("xdotool")
    if engine == "pgmmv":                       # the open-source Linux player, or the game's player.exe under Wine
        from . import pgmmv
        pl = pgmmv.player_path()
        miss = [n for n, v in (("Xvfb", x), ("the Pixel Game Maker MV Linux player or wine", pl or w)) if not v]
        return {"wine": w, "xvfb": x, "xdotool": d, "ready": not miss, "missing": miss, "player": pl}
    miss = [n for n, v in (("wine", w), ("Xvfb", x)) if not v]
    return {"wine": w, "xvfb": x, "xdotool": d, "ready": not miss, "missing": miss}


def prefix():
    return Path(os.environ.get("MODSTUDIO_WINEPREFIX", str(config.ROOT / "wine")))


# --- renderers: how Direct3D gets drawn on the headless virtual screen ----------------------------------------------
# GameMaker draws with Direct3D 11 (older ones D3D9). Wine's default turns that into OpenGL, which the software
# OpenGL on Xvfb often can't do (black screen). The untouched ORIGINAL game is used to find one that draws.
RENDERERS = {
    "dxvk-cpu": "DXVK on software Vulkan (lavapipe)",
    "wine-vulkan-cpu": "Wine's Vulkan renderer on software Vulkan",
    "wine-gl-cpu": "Wine's OpenGL renderer on software OpenGL (llvmpipe)",
    "dxvk-gpu": "DXVK on the instance's NVIDIA GPU",
}
ORDER = ["dxvk-cpu", "wine-vulkan-cpu", "wine-gl-cpu", "dxvk-gpu"]
_RENDERER = {"r": "wine-gl-cpu"}
DXVK_DLLS = ("d3d9", "d3d10core", "d3d11", "dxgi")


def dxvk_dir():
    return Path(os.environ.get("MODSTUDIO_DXVK", str(config.ROOT / "dxvk")))


def _icds(kind):
    found = []
    for d in ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d", "/usr/local/share/vulkan/icd.d"):
        found += sorted(str(f) for f in Path(d).glob("lvp_icd*.json" if kind == "cpu" else "nvidia_icd*.json"))
    return found


def available(r):
    """-> "" if usable here, else why not."""
    vk_loader = any(Path(d).glob("libvulkan.so*") for d in ("/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib"))
    if r.startswith("dxvk") and not (dxvk_dir() / "x64" / "d3d11.dll").exists():
        return "DXVK not installed"
    if r.endswith("cpu") and r != "wine-gl-cpu" and not (_icds("cpu") and vk_loader):
        return "software Vulkan not installed"
    if r == "dxvk-gpu" and not (_icds("gpu") and vk_loader):
        return "no NVIDIA Vulkan driver in this container"
    return ""


def env(renderer=None):
    r = renderer or _RENDERER["r"]
    dlls = "mscoree,mshtml="                                   # no Mono/Gecko install dialogs
    dlls += ";" + ",".join(DXVK_DLLS) + ("=n,b" if r.startswith("dxvk") else "=b")
    e = dict(os.environ, DISPLAY=DISPLAY, WINEPREFIX=str(prefix()), WINEDEBUG="-all", WINEDLLOVERRIDES=dlls,
             LIBGL_ALWAYS_SOFTWARE="1", GALLIUM_DRIVER="llvmpipe",   # OpenGL on the virtual screen: Mesa (CPU)
             __GLX_VENDOR_LIBRARY_NAME="mesa", DXVK_LOG_LEVEL="none")
    if r.endswith("cpu") and r != "wine-gl-cpu":
        e["VK_ICD_FILENAMES"] = ":".join(_icds("cpu"))
    elif r == "dxvk-gpu":
        e["VK_ICD_FILENAMES"] = ":".join(_icds("gpu"))
        e.pop("LIBGL_ALWAYS_SOFTWARE", None)
    e.pop("WAYLAND_DISPLAY", None)
    return e


def setup_renderer(r, log=print):
    """Make the Wine prefix use renderer r (DXVK DLLs copied in once; Wine's renderer choice in the registry)."""
    ensure_prefix(log)
    pf = prefix() / "drive_c" / "windows"
    if r.startswith("dxvk"):
        for arch, sub in (("x64", "system32"), ("x32", "syswow64")):
            src = dxvk_dir() / arch
            if src.exists() and (pf / sub).exists():
                for d in DXVK_DLLS:
                    if (src / f"{d}.dll").exists():
                        shutil.copy2(src / f"{d}.dll", pf / sub / f"{d}.dll")
    wine = shutil.which("wine") or shutil.which("wine64") or "wine"
    val = "vulkan" if r == "wine-vulkan-cpu" else "gl"
    subprocess.run([wine, "reg", "add", r"HKCU\Software\Wine\Direct3D", "/v", "renderer", "/d", val, "/f"],
                   env=env(r), capture_output=True, timeout=120)
    _RENDERER["r"] = r


def _renderer_file(name):
    return projects.pdir(name) / "work" / "playtest" / "renderer.json"


def chosen_renderer(name):
    f = _renderer_file(name)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return None


def probe(name, log=print, cancel=None, seconds=25):
    """Run the ORIGINAL game with each renderer until one draws something (machine-specific, saved per project)."""
    run = assemble(name, log, modded=False)
    tried = []
    for k, r in enumerate(ORDER, 1):
        why = available(r)
        if why:
            tried.append({"renderer": r, "result": f"skipped: {why}"})
            log(f"renderer {RENDERERS[r]}: skipped ({why})")
            continue
        log(f"trying renderer {k}/{len(ORDER)}: {RENDERERS[r]} (the original game, {seconds} s)")
        setup_renderer(r, log)
        res = run_game(name, run, seconds, None, log, cancel, gamemaker=False, shots_set=f"probe_{r}")
        if res.get("status") == "stopped":
            raise RuntimeError("stopped")
        drew = bool(res["shots"]) and not res["black"]
        tried.append({"renderer": r, "result": "draws" if drew else f"black ({res['status']})",
                      "shots": res["shots"][-2:]})
        log(f"renderer {RENDERERS[r]}: " + ("✓ the game draws" if drew else f"black screen ({res['status']})"))
        if drew:
            out = {"renderer": r, "tried": tried, "at": time.strftime("%F %T")}
            _renderer_file(name).write_text(json.dumps(out), encoding="utf-8")
            return out
    out = {"renderer": None, "tried": tried, "at": time.strftime("%F %T")}
    _renderer_file(name).write_text(json.dumps(out), encoding="utf-8")
    log("!! no renderer could draw the ORIGINAL game on this machine: crashes in game logic can still be caught, "
        "but screens can't be checked here" + ("" if (dxvk_dir() / "x64" / "d3d11.dll").exists() else
                                              " (DXVK isn't installed: run bash /workspace/modstudio/app/install_testing.sh)"))
    return out


def use_renderer(name, log=print, cancel=None):
    """Pick the saved renderer for this game, finding one first if there isn't one yet."""
    c = chosen_renderer(name)
    if c is None or (c.get("renderer") is None and c.get("dxvk") != available("dxvk-cpu")):
        c = probe(name, log, cancel)
        c["dxvk"] = available("dxvk-cpu")
        _renderer_file(name).write_text(json.dumps(c), encoding="utf-8")
    r = c.get("renderer") or ("dxvk-cpu" if not available("dxvk-cpu") else "wine-gl-cpu")
    if _RENDERER["r"] != r or not (prefix() / "system.reg").exists():
        setup_renderer(r, log)
    log(f"renderer: {RENDERERS[r]}" + ("" if c.get("renderer") else " (none drew the original here)"))
    return r


def ensure_display(log=print):
    r = subprocess.run(["pgrep", "-af", f"Xvfb {DISPLAY}"], capture_output=True, text=True)
    if r.returncode == 0:
        if "+extension GLX" in r.stdout:
            return
        log("restarting the virtual screen with OpenGL enabled")       # an older one, started without GLX
        subprocess.run(["pkill", "-f", f"Xvfb {DISPLAY}"], capture_output=True)
        time.sleep(1)
    log("starting the virtual screen")
    subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", "1280x720x24", "+extension", "GLX", "+render", "-noreset",
                      "-nolisten", "tcp"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    time.sleep(2)
    gl = gl_info()
    log(f"virtual screen OpenGL: {gl}" if gl else "!! the virtual screen has no OpenGL: the game may only show a black "
        "screen (install mesa: bash /workspace/modstudio/app/install_testing.sh)")


def gl_info():
    if not shutil.which("glxinfo"):
        return "unknown (glxinfo not installed)"
    r = subprocess.run(["glxinfo", "-B"], env=env(), capture_output=True, text=True, timeout=20)
    m = re.search(r"OpenGL renderer string:\s*(.+)", r.stdout or "")
    v = re.search(r"OpenGL core profile version string:\s*(.+)|OpenGL version string:\s*(.+)", r.stdout or "")
    if not m:
        return ""
    return m.group(1).strip() + (f", {(v.group(1) or v.group(2)).strip()}" if v else "")


def ensure_prefix(log=print):
    pf = prefix()
    if (pf / "system.reg").exists():
        return
    log("setting up Wine (first time only, about a minute)")
    pf.mkdir(parents=True, exist_ok=True)
    subprocess.run([shutil.which("wineboot") or "wineboot", "-i"], env=env(), stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)


def kill_wine():
    subprocess.run([shutil.which("wineserver") or "wineserver", "-k"], env=env(), capture_output=True)
    time.sleep(1)


def screenshot(path):
    try:
        from PIL import ImageGrab
        ImageGrab.grab(xdisplay=DISPLAY).save(path)
        return True
    except Exception:  # noqa: BLE001
        if shutil.which("import"):
            r = subprocess.run(["import", "-display", DISPLAY, "-window", "root", str(path)], capture_output=True)
            return r.returncode == 0 and Path(path).exists()
    return False


# --- the test copy -------------------------------------------------------------------------------------------------
def _link_tree(src, dst):
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for f in files:
            s, d = Path(root) / f, dst / rel / f
            try:
                os.link(s, d)
            except OSError:
                shutil.copy2(s, d)


def _overlay(src, dst):
    """Copy src over dst; files are unlinked first so a hard-linked original is never written to."""
    if not src.exists():
        return
    for f in src.rglob("*"):
        if f.is_file():
            d = dst / f.relative_to(src)
            d.parent.mkdir(parents=True, exist_ok=True)
            if d.exists() or d.is_symlink():
                d.unlink()
            shutil.copy2(f, d)


def build_stamp(name):
    """Changes whenever anything that goes into the export changes (mod files, translations, settings, the game,
    the studio's version)."""
    import hashlib
    p = projects.pdir(name)
    h = hashlib.sha1()
    for sub in ("mod",):
        d = p / sub
        if d.exists():
            for f in sorted(d.rglob("*")):
                if f.is_file():
                    st = f.stat()
                    h.update(f"{f.relative_to(p)}:{st.st_size}:{st.st_mtime_ns};".encode())
    for f in [p / "strings.json", p / "settings.json", Path(__file__).resolve().parent.parent / "VERSION"] + sorted((p / "game").glob("*")):
        if f.exists() and f.is_file():
            st = f.stat()
            h.update(f"{f.name}:{st.st_size}:{st.st_mtime_ns};".encode())
    return h.hexdigest()


def assemble(name, log=print, modded=True, disabled=None):
    """Full game folder for a test: work/playtest/run (game/ + export out/ + mod/files), or the untouched original in
    work/playtest/base (modded=False, the known-good baseline)."""
    p = projects.pdir(name)
    if not (p / "game").exists() or not any((p / "game").iterdir()):
        raise RuntimeError("the game isn't imported in this project (Project tab: import the game zip or Restore the "
                           "original, then Prepare)")
    run = p / "work" / "playtest" / ("run" if modded else "base")
    if projects.settings(name).get("engine") == "pgmmv":
        from . import pgmmv
        pgmmv.ensure_plain(p, log)
    gml_off = sorted(r[4:] for r in (disabled or ()) if r.startswith("gml:"))
    disabled = [r for r in (disabled or ()) if not r.startswith("gml:")]
    if modded and gml_off:
        # bisecting GameMaker code: build without these code entries (the game's own code is used for them)
        aside = p / "work" / "debug" / "gml_off"
        shutil.rmtree(aside, ignore_errors=True)
        aside.mkdir(parents=True)
        moved = []
        try:
            for e in gml_off:
                f = p / "mod" / "gml" / e
                if f.exists():
                    shutil.move(str(f), aside / e)
                    moved.append(e)
            log(f"building with {len(moved)} of the mod's code entries switched back to the original")
            projects.build_out(name, log)
        finally:
            for e in moved:
                shutil.move(str(aside / e), p / "mod" / "gml" / e)
            (p / "work" / "playtest" / "build_stamp.txt").unlink(missing_ok=True)   # next normal test rebuilds
    elif modded:
        stamp = build_stamp(name)
        sf = p / "work" / "playtest" / "build_stamp.txt"
        if sf.exists() and sf.read_text() == stamp and (p / "out").exists() and any((p / "out").iterdir()):
            log("nothing changed since the last export: reusing it (no rebuild)")
        else:
            log("building the modded game (export step)")
            projects.build_out(name, log)
            sf.parent.mkdir(parents=True, exist_ok=True)
            sf.write_text(build_stamp(name))
    if run.exists():
        shutil.rmtree(run)
    _link_tree(p / "game", run)
    if modded:
        _overlay(p / "out", run)
        _overlay(p / "mod" / "files", run)
        for rel in sorted(disabled or ()):        # bisecting: this file goes back to the original game's version
            t = run / rel
            if t.exists() or t.is_symlink():
                t.unlink()
            o = p / "game" / rel
            if o.is_file():
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(o, t)
        if disabled or gml_off:
            log(f"(bisect: {len(disabled) + len(gml_off)} of the mod's changes switched back to the original)")
        if projects.settings(name).get("engine") == "rpgmaker":
            from . import rpgm_crypto           # new plain images / sounds: the game only loads encrypted ones
            rels = [str(f.relative_to(d)) for d in (p / "out", p / "mod" / "files") if d.exists()
                    for f in d.rglob("*") if f.is_file() and str(f.relative_to(d)) not in (disabled or ())]
            rpgm_crypto.fix_tree(p, run, rels, log)
    return run


OBJ_LIST = """var _ol = "";
var _on = 0;
with (all) {
    if (_on < 60) {
        _ol += "OBJ " + object_get_name(object_index) + "|" + string(depth) + "|" + string(visible) + "|"
            + (sprite_index >= 0 ? sprite_get_name(sprite_index) : "none") + "|" + string(image_alpha) + "|"
            + string(round(x)) + "," + string(round(y)) + "\\n";
        _on += 1;
    }
}
"""
HOOK_INIT = """persistent = true;
depth = -15999;
global.__ms_t = 0;
global.__ms_draws = 0;
global.__ms_marks = "";
global.__ms_fail = "";
"""
HOOK_CREATE_23 = HOOK_INIT + """exception_unhandled_handler(function(_ex) {
    var _s = "CRASH\\n" + string(_ex.longMessage) + "\\n";
    if (is_array(_ex.stacktrace)) {
        for (var _i = 0; _i < array_length(_ex.stacktrace); _i++) _s += string(_ex.stacktrace[_i]) + "\\n";
    }
    _s += "MARKS: " + global.__ms_marks + "\\nDRAWS: " + string(global.__ms_draws) + "\\n";
    var _f = file_text_open_write("ms_test_result.txt");
    file_text_write_string(_f, _s);
    file_text_close(_f);
    return 0;
});
"""
# GameMaker 2022+: a time source keeps running even when the mod switches every object off
# (instance_deactivate_all on game over / pause screens): it switches the test object back on, writes a heartbeat
# every 2 s, and ends the test by REAL time if the game runs too slowly to reach its last frame.
HOOK_WATCHDOG = """global.__ms_start = current_time;
global.__ms_beat_at = -100000;
global.__ms_reactivated = 0;
global.__ms_wd = {};
global.__ms_ts = time_source_create(time_source_global, 1, time_source_units_frames, method(global.__ms_wd, function() {
    if (!instance_exists(obj_ms_test)) { instance_activate_object(obj_ms_test); global.__ms_reactivated += 1; }
    var _el = current_time - global.__ms_start;
    var _info = "\\nMARKS: " + global.__ms_marks + "\\nDRAWS: " + string(global.__ms_draws) + "\\nFRAME: "
        + string(global.__ms_t) + "\\nFPS: " + string(fps) + "\\nROOM: " + room_get_name(room)
        + "\\nREACTIVATED: " + string(global.__ms_reactivated) + "\\nMS: " + string(_el) + "\\n";
    if (_el - global.__ms_beat_at >= 2000) {
        global.__ms_beat_at = _el;
        var _b = file_text_open_write("ms_test_beat.txt");
        file_text_write_string(_b, "BEAT" + _info);
        file_text_close(_b);
    }
    if (_el >= {WALL_MS}) {
{OBJ_LIST}        var _f = file_text_open_write("ms_test_result.txt");
        file_text_write_string(_f, "SLOW reached frame " + string(global.__ms_t) + " of " + string(round({SECS} * max(1, room_speed))) + _info + _ol);
        file_text_close(_f);
        game_end();
    }
}), [], -1);
time_source_start(global.__ms_ts);
"""
HOOK_CREATE_OLD = HOOK_INIT
HOOK_DRAW = """global.__ms_draws += 1;
"""
HOOK_STEP = """global.__ms_t += 1;
var __ms_frame = global.__ms_t;
var __ms_fps = max(1, room_speed);
{SCENARIO}
if (!variable_global_exists("__ms_ts") && (global.__ms_t mod max(1, 2 * __ms_fps)) == 0) {{
    var _b = file_text_open_write("ms_test_beat.txt");
    file_text_write_string(_b, "BEAT\\nMARKS: " + global.__ms_marks + "\\nDRAWS: " + string(global.__ms_draws)
        + "\\nFRAME: " + string(global.__ms_t) + "\\nFPS: " + string(fps) + "\\nROOM: " + room_get_name(room) + "\\n");
    file_text_close(_b);
}}
if (global.__ms_t == round({SECONDS} * __ms_fps)) {{
{OBJ_LIST}    var _r = (global.__ms_fail == "" ? "OK" : "FAIL " + global.__ms_fail);
    _r += "\\nMARKS: " + global.__ms_marks + "\\nDRAWS: " + string(global.__ms_draws);
    _r += "\\nROOM: " + room_get_name(room) + "\\nINSTANCES: " + string(instance_count) + "\\nFPS: " + string(fps);
    _r += "\\nREACTIVATED: " + (variable_global_exists("__ms_reactivated") ? string(global.__ms_reactivated) : "0") + "\\n";
    _r += _ol;
    var _f = file_text_open_write("ms_test_result.txt");
    file_text_write_string(_f, _r);
    file_text_close(_f);
    game_end();
}}
"""


GRACE = 50          # seconds of real time beyond the scenario before the watchdog ends a slow game


def hook_plan(scenario_gml, seconds, version=None, wall=None):
    secs = max(5, int(float(seconds)))
    step = HOOK_STEP.replace("{SCENARIO}", scenario_gml or "// (no scenario: just run)").replace("{SECONDS}", str(secs))
    step = step.replace("{{", "{").replace("}}", "}").replace("{OBJ_LIST}", OBJ_LIST)
    c23 = HOOK_CREATE_23
    if (version or {}).get("v2022"):
        wall_ms = int((wall or secs + GRACE) * 1000)
        c23 += HOOK_WATCHDOG.replace("{WALL_MS}", str(wall_ms)).replace("{SECS}", str(secs)).replace("{OBJ_LIST}", OBJ_LIST)
    return {"create23": c23, "create_old": HOOK_CREATE_OLD, "step": step, "draw": HOOK_DRAW}


def inject(name, run, scenario_gml, seconds, log=print, wall=None):
    from .adapters.gamemaker import find_data, run_utmt
    data = find_data(run)
    if not data:
        raise RuntimeError("no data.win in the test copy")
    pf = projects.pdir(name) / "work" / "playtest" / "hook.json"
    from . import docs
    pf.write_text(json.dumps(hook_plan(scenario_gml, seconds, docs.gm_version(projects.pdir(name)), wall)),
                  encoding="utf-8")
    tmp = data.with_suffix(data.suffix + ".test")
    run_utmt(data, config.TOOLS / "ms_test_inject.csx", {"MS_IN": pf}, output=tmp, log=log)
    data.unlink()                                   # it may be a hard link to the original: replace, don't write
    tmp.rename(data)
    return data


def find_exe(run):
    exes = [f for f in run.rglob("*.exe") if not re.search(r"(unins|setup|crash|redist|vc_?redist|dxsetup|launcher_?update)",
                                                         f.name, re.I)]
    if not exes:
        return None
    # the game exe sits next to data.win (GameMaker) or at the top; biggest wins ties
    exes.sort(key=lambda f: (len(f.relative_to(run).parts), -f.stat().st_size))
    for f in exes:
        if (f.parent / "data.win").exists():
            return f
    return exes[0]


# --- saves ---------------------------------------------------------------------------------------------------------
def _save_area(name):
    f = projects.pdir(name) / "work" / "playtest" / "save_area.txt"
    return Path(f.read_text().strip()) if f.exists() else None


def _local_appdata():
    users = prefix() / "drive_c" / "users"
    return [u / "AppData" / "Local" for u in users.iterdir()] if users.exists() else []


def _clear_results(run=None):
    for fname in (RESULT, BEAT):
        for la in _local_appdata():
            if la.exists():
                for f in la.glob(f"*/{fname}"):
                    f.unlink()
        if run is not None and (run / fname).exists():
            (run / fname).unlink()


def _find_result(run=None, fname=RESULT):
    """The catcher's file: in the game's save folder (sandboxed games) or next to the game (no sandbox)."""
    hits = []
    for la in _local_appdata():
        if la.exists():
            hits += list(la.glob(f"*/{fname}"))
    if run is not None:
        hits += [f for f in (run / fname, ) if f.exists()]
    return max(hits, key=lambda f: f.stat().st_mtime) if hits else None


def objects_text(rep, limit=14):
    """The objects in the room at the end, the ones drawn on top first (lower depth = drawn later = on top)."""
    obs = sorted([o for o in rep.get("objects") or [] if o["object"] != "obj_ms_test"], key=lambda o: o["depth"])
    if not obs:
        return ""
    lines = [f"{o['object']} (depth {o['depth']}{'' if o['visible'] else ', HIDDEN'}, sprite {o['sprite']}"
             f"{'' if o['alpha'] >= 1 else ', alpha ' + str(o['alpha'])}, at {o['at']})" for o in obs[:limit]]
    more = f" … and {len(obs) - limit} more" if len(obs) > limit else ""
    return ("Objects in the room at the end, drawn ON TOP first (Draw GUI draws above all of these, whatever the "
            "depth): " + "; ".join(lines) + more)


def _where(rep):
    bits = []
    if rep.get("room"):
        bits.append(f"room {rep['room']}")
    if rep.get("frame") is not None:
        bits.append(f"frame {rep['frame']}")
    if rep.get("fps") is not None:
        bits.append(f"{rep['fps']} fps")
    bits.append("checkpoints: " + (rep.get("marks") or "none"))
    return ", ".join(bits)


def _pgmmv_save_areas(run):
    """Where Pixel Game Maker MV players keep saves for a game folder: the Linux player and Windows (Wine)."""
    folder = Path(run).name
    areas = [Path.home() / ".local" / "share" / "pgmmv-player" / folder / "save"]
    areas += [la / folder / "save" for la in _local_appdata()]
    return areas


def copy_saves(name, log=print, run=None):
    src = projects.pdir(name) / "playtest_saves"
    if projects.settings(name).get("engine") == "pgmmv" and run is not None:
        for a in _pgmmv_save_areas(run):
            shutil.rmtree(a, ignore_errors=True)          # each test starts from the user's saves only
            if src.exists() and any(src.rglob("*")):
                a.mkdir(parents=True, exist_ok=True)
                for f in src.rglob("*"):
                    if f.is_file():
                        d = a / f.name                    # the save folder is flat (play_*.json)
                        shutil.copy2(f, d)
        if src.exists() and any(src.rglob("*")):
            log(f"copied {sum(1 for _ in src.rglob('*') if _.is_file())} save file(s) into the game's save folder")
        return
    area = _save_area(name)
    if not src.exists() or not any(src.iterdir()):
        return
    if not area:
        log("saves are waiting in playtest_saves: they'll be used from the second run on (the first run finds the "
            "game's save folder)")
        return
    _overlay(src, area)
    log(f"copied {sum(1 for _ in src.rglob('*') if _.is_file())} save file(s) into the game's save folder")


# --- running ---------------------------------------------------------------------------------------------------------
def press_keys(keys, log=print):
    """keys: ["wait 3", "key Return", "type hello", "key z"] (xdotool names)."""
    if not keys or not shutil.which("xdotool"):
        return
    e = env()
    for k in keys:
        k = str(k).strip()
        if k.startswith("wait"):
            time.sleep(float((k.split() + ["1"])[1]))
        elif k.startswith("key "):
            subprocess.run(["xdotool", "key", "--delay", "80"] + k[4:].split(), env=e, capture_output=True)
            time.sleep(0.3)
        elif k.startswith("type "):
            subprocess.run(["xdotool", "type", "--delay", "60", k[5:]], env=e, capture_output=True)


KEY_NAMES = {"enter": "Return", "ok": "Return", "esc": "Escape", "cancel": "Escape", "up": "Up", "down": "Down",
             "left": "Left", "right": "Right", "space": "space", "shift": "Shift_L", "ctrl": "Control_L"}


def _key_requests(run, done):
    """Keys the test plug-in asked for (ms_test_keys_N.txt files), in order."""
    out = []
    for f in sorted(Path(run).glob("ms_test_keys_*.txt"), key=lambda f: int(re.sub(r"\D", "", f.stem) or 0)):
        if f.name in done:
            continue
        done.add(f.name)
        k = f.read_text(encoding="utf-8", errors="replace").strip()
        if k:
            out.append(KEY_NAMES.get(k.lower(), k))
    return out


def run_game(name, run, seconds, keys=None, log=print, cancel=None, gamemaker=True, shots_set="shots", wall=None,
             command=None, cwd=None, watch_keys=False):
    """-> {"status": ok|crash|timeout|no_start|exited, "error": str, "shots": [file names], "log": str}
    command: run this instead of the game's .exe under Wine (a native player)."""
    t = tools(projects.settings(name).get("engine"))
    if not t["ready"]:
        raise RuntimeError("cloud testing isn't installed on this machine (missing: " + ", ".join(t["missing"]) +
                           "). Run once in the Jupyter terminal: bash /workspace/modstudio/app/install_testing.sh")
    ensure_display(log)
    if command is None:
        ensure_prefix(log)
        exe = find_exe(run)
        if not exe:
            raise RuntimeError("no .exe found in the game: cloud testing runs the Windows version of the game")
        kill_wine()
    _clear_results(run)
    for f in Path(run).glob("ms_test_keys_*.txt"):
        f.unlink()
    copy_saves(name, log, run=run)
    shots_dir = projects.pdir(name) / "work" / "playtest" / shots_set
    shutil.rmtree(shots_dir, ignore_errors=True)
    shots_dir.mkdir(parents=True)
    logf = projects.pdir(name) / "work" / "playtest" / f"wine-{shots_set}.log"
    if command is None:
        log(f"starting {exe.name} under Wine")
        argv, wd = [t["wine"], str(exe)], str(exe.parent)
    else:
        log(f"starting {Path(command[0]).name}")
        argv, wd = command, str(cwd or run)
    with open(logf, "wb") as lf:
        proc = subprocess.Popen(argv, cwd=wd, env=env(), stdin=subprocess.DEVNULL,
                                stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    asked = set()
    t0 = time.time()
    limit = float(wall or float(seconds) + GRACE) + 60   # the watchdog's real-time limit + boot time
    shots, n, result, status, frozen = [], 0, None, None, None
    import threading
    if keys:
        threading.Thread(target=press_keys, args=(keys, log), daemon=True).start()
    while True:
        if cancel is not None and cancel.is_set():
            status = "stopped"
            break
        time.sleep(1)
        el = time.time() - t0
        if watch_keys:
            for k in _key_requests(run, asked):
                log(f"  key press: {k}")
                press_keys([f"key {k}"])
        if int(el) % 5 == 0 or el < 2:
            fn = f"shot_{n:03d}.png"
            if screenshot(shots_dir / fn):
                shots.append(fn)
                n += 1
        rf = _find_result(run)
        if rf is not None:
            result = rf.read_text(encoding="utf-8", errors="replace")
            if rf.parent != run:                       # remember the game's save folder (for test saves)
                (projects.pdir(name) / "work" / "playtest" / "save_area.txt").write_text(str(rf.parent))
            time.sleep(1.5)
            break
        if proc.poll() is not None:
            time.sleep(2)
            rf = _find_result(run)
            result = rf.read_text(encoding="utf-8", errors="replace") if rf else None
            status = None if result else "exited"
            break
        bf = _find_result(run, BEAT)
        if bf is not None:
            beat_age = time.time() - bf.stat().st_mtime
            if beat_age > FROZEN_AFTER and proc.poll() is None:
                beat = parse_report(bf.read_text(encoding="utf-8", errors="replace"))
                status, frozen = "frozen", (beat, int(beat_age))
                break
        if el > limit:
            status = "timeout"
            break
    fn = f"shot_{n:03d}.png"
    if screenshot(shots_dir / fn):
        shots.append(fn)
    try:
        proc.terminate()
        if command is not None:
            os.killpg(proc.pid, 9)
    except Exception:  # noqa: BLE001
        pass
    if command is None:
        kill_wine()
    wlog = logf.read_text(encoding="utf-8", errors="replace")[-4000:] if logf.exists() else ""
    black = all_black(shots_dir, shots)
    if result is not None:
        rep = parse_report(result)
        base = {"shots": shots, "log": wlog, "black": black, "report": rep}
        if result.startswith("CRASH"):
            return dict(base, status="crash", error=result[5:].split("\nMARKS:")[0].strip())
        if result.startswith("SLOW"):
            return dict(base, status="slow", error=(
                f"the game ran too slowly on the test machine to finish the script in time: it {result.splitlines()[0][5:]}"
                f" frames ({_where(rep)}). That's the machine (software drawing), not a crash."))
        if rep["draws"] == 0 or (black and gamemaker):
            return dict(base, status="inconclusive", error=(
                "the game never drew anything in the test (its Draw events didn't run" if rep["draws"] == 0
                else "every screenshot was black") + "), so code in Draw events wasn't tested")
        if result.startswith("FAIL"):
            return dict(base, status="failed", error=result.split("\n")[0][5:].strip())
        return dict(base, status="ok", error="")
    if status == "exited" and time.time() - t0 < 8:
        status = "no_start"
    if frozen:
        beat, age = frozen
        return {"status": "frozen", "shots": shots, "log": wlog, "black": black, "report": beat,
                "error": (f"the game FROZE: no new frames for {age} s while it was still open, at {_where(beat)}. That's "
                          "an endless loop (a while/for/repeat that never ends) or a wait that never finishes in the "
                          "code that runs there.")}
    bf = _find_result(run, BEAT)
    last = parse_report(bf.read_text(encoding="utf-8", errors="replace")) if bf else {}
    err = ""
    if status == "timeout":
        err = (f"the test didn't finish in time; last heartbeat: {_where(last)}" if last else
               "the test didn't finish in time and the test object never reported (did the game start?)")
    return {"status": status or "exited", "error": err, "shots": shots, "log": wlog, "black": black, "report": last}


def parse_report(text):
    rep = {"marks": "", "draws": None, "room": "", "instances": None, "objects": []}
    for line in text.splitlines():
        if line.startswith("OBJ "):
            parts = line[4:].split("|")
            if len(parts) >= 6:
                try:
                    rep["objects"].append({"object": parts[0], "depth": int(float(parts[1])),
                                           "visible": parts[2].strip() in ("1", "true"), "sprite": parts[3],
                                           "alpha": round(float(parts[4]), 2), "at": parts[5]})
                except ValueError:
                    pass
            continue
        k, _, v = line.partition(":")
        k = k.strip().upper()
        if k == "MARKS":
            rep["marks"] = v.strip()
        elif k == "DRAWS":
            try:
                rep["draws"] = int(float(v.strip()))
            except ValueError:
                pass
        elif k == "ROOM":
            rep["room"] = v.strip()
        elif k in ("FRAME", "FPS", "REACTIVATED"):
            try:
                rep[k.lower()] = int(float(v.strip()))
            except ValueError:
                pass
        elif k == "INSTANCES":
            try:
                rep["instances"] = int(float(v.strip()))
            except ValueError:
                pass
    return rep


def all_black(shots_dir, shots):
    """True if every screenshot is (nearly) black: the game isn't rendering on the virtual screen."""
    from PIL import Image
    if not shots:
        return True
    for fn in shots:
        try:
            im = Image.open(shots_dir / fn).convert("L")
            im.thumbnail((160, 90))
            if max(im.getextrema()[1], 0) > 24:
                return False
        except OSError:
            continue
    return True


ERRSHOT_PROMPT = """This is a screenshot of a game running in a test. Is an error message, crash dialog or "ERROR in" box
on screen? If yes, transcribe its text EXACTLY. Reply with JSON only: {"error": true or false, "text": "...",
"screen": "one line describing what's on screen"}"""


def read_screen(name, shot, shots_set="shots"):
    """Qwen reads a screenshot (for crashes the catcher couldn't write, or non-GameMaker games)."""
    from . import artcheck, llm
    from PIL import Image
    im = Image.open(projects.pdir(name) / "work" / "playtest" / shots_set / shot)
    reply = llm.chat([{"role": "user", "content": [{"type": "text", "text": ERRSHOT_PROMPT},
                                                    {"type": "image_url", "image_url": {"url": artcheck._url(im, 1024)}}]}],
                     temperature=0.1, max_tokens=600, think=False)
    return llm.extract_json(reply)


def test_once(name, scenario_gml="", seconds=30, keys=None, log=print, cancel=None, modded=True, wall=None,
              disabled=None):
    """Build a test copy (the mod, or the untouched original when modded=False) and run it once.
    -> result dict (see run_game) + "screen" (what was on screen) + "set" (where its screenshots are)."""
    eng = projects.settings(name).get("engine")
    from . import webtest
    if eng == "pgmmv":
        return _test_pgmmv(name, scenario_gml, seconds, keys, log, cancel, modded, wall, disabled)
    if eng == "rpgmaker" and webtest.available():
        run = assemble(name, log, modded=modded, disabled=disabled)
        shots_set = "shots" if modded else "shots_base"
        res = webtest.run(name, run, scenario_gml, seconds, log, cancel, shots_set=shots_set)
        res["set"], res["renderer"] = shots_set, "browser"
        return res
    if tools()["ready"]:
        use_renderer(name, log, cancel)
    run = assemble(name, log, modded=modded, disabled=disabled)
    gm = eng == "gamemaker"
    shots_set = "shots" if modded else "shots_base"
    if gm:
        log("adding the test hook (crash catcher + scenario) to the test copy")
        inject(name, run, scenario_gml, seconds, log, wall=wall)
    res = run_game(name, run, seconds, keys, log, cancel, gamemaker=gm, shots_set=shots_set, wall=wall)
    res["set"] = shots_set
    res["renderer"] = _RENDERER["r"]
    if res.get("black") and res["status"] in ("timeout", "exited", "ok") and not gm:
        res["status"], res["error"] = "inconclusive", "every screenshot was black (the game didn't render here)"
    if res["shots"] and not res.get("black") and (res["status"] in ("timeout", "exited", "no_start", "frozen", "slow")
                                                  or not gm):
        try:
            seen = read_screen(name, res["shots"][-1], shots_set)
            res["screen"] = seen.get("screen", "")
            if seen.get("error") and seen.get("text"):
                res["status"], res["error"] = "crash", seen["text"]
        except Exception as e:  # noqa: BLE001
            log(f"  (couldn't read the screen: {e})")
    if not gm and res["status"] in ("timeout", "exited") and not res["error"] and not res.get("black"):
        res["status"] = "ok" if res["status"] == "timeout" else res["status"]   # ran the whole time without errors
    return res


def _test_pgmmv(name, scenario_js, seconds, keys, log, cancel, modded, wall, disabled=None):
    """Pixel Game Maker MV: the test plug-in goes into the test copy; the open-source Linux player runs it (it reads
    plain and encrypted files), or the game's own player.exe under Wine (files go back to encrypted for it)."""
    from . import pgmmv
    p = projects.pdir(name)
    run = assemble(name, log, modded=modded, disabled=disabled)
    shots_set = "shots" if modded else "shots_base"
    secs = max(5, int(float(seconds)))
    hook = pgmmv.inject_hook(p, run, scenario_js, secs, wall=wall or secs + GRACE, log=log)
    from . import review
    node = review._node()
    if node and scenario_js.strip():
        chk = p / "work" / "playtest" / "test_script_check.js"
        chk.parent.mkdir(parents=True, exist_ok=True)
        chk.write_text("(function(ms) {\n" + scenario_js + "\n});\n", encoding="utf-8")
        r = subprocess.run([node, "--check", str(chk)], capture_output=True, text=True)
        if r.returncode:                    # the player would silently drop a plug-in that doesn't parse
            m = re.search(r":(\d+)\n(.*?)\n.*?\n\s*(SyntaxError: [^\n]+)", r.stderr, re.S)
            err = (f"line {int(m.group(1)) - 1}: {m.group(3)} in: {m.group(2).strip()[:200]}" if m
                   else r.stderr.strip()[-400:])
            return {"status": "failed", "shots": [], "log": "", "report": {}, "set": shots_set, "renderer": "",
                    "error": f"the TEST SCRIPT has a JavaScript syntax error (the game wasn't started): {err}"}
    native = pgmmv.player_path()
    if native:
        cmd, renderer = [native, f"--game-dir={run}"], "linux player"
    else:
        log("the Linux player isn't installed: running the game's player.exe under Wine")
        pgmmv.encrypt_tree(p, run, log)
        cmd, renderer = None, "wine"
        if tools()["ready"]:
            use_renderer(name, log, cancel)
    res = run_game(name, run, secs, keys, log, cancel, gamemaker=False, shots_set=shots_set, wall=wall,
                   command=cmd, cwd=run, watch_keys=True)
    res["set"], res["renderer"] = shots_set, renderer if native else _RENDERER["r"]
    logf = p / "work" / "playtest" / f"wine-{shots_set}.log"
    plog = logf.read_text(encoding="utf-8", errors="replace") if logf.exists() else ""
    m = re.findall(r"\[MS_TEST_RESULT\] ([^\n]+)", plog + "\n" + ((run / "action_log.txt").read_text(
        encoding="utf-8", errors="replace") if (run / "action_log.txt").exists() else ""))
    if m and not (res.get("report") or {}).get("draws"):
        txt = m[-1].replace(" ||| ", "\n")                  # the result file couldn't be written: use the log line
        res["report"] = parse_report(txt)
        first = txt.split("\n", 1)[0]
        res["status"] = {"OK": "ok", "FAIL": "failed", "CRASH": "crash", "SLOW": "slow"}.get(first.split(" ")[0],
                                                                                           res["status"])
        if res["status"] != "ok":
            res["error"] = first.partition(" ")[2]
    pm = re.search(r"(?m)^player: (.+)$", plog)
    if pm and res["status"] in ("no_start", "exited", "timeout", "inconclusive"):
        res["status"], res["error"] = "inconclusive", (f"the Linux player couldn't load the game: {pm.group(1)[:300]} "
                                                       "(an encryption problem, not the mod)")
    for lf in ("action_log.txt", "script.log"):
        f = run / lf
        if f.exists():
            txt = f.read_text(encoding="utf-8", errors="replace")[-3000:]
            res["log"] = (res.get("log") or "") + f"\n--- {lf}\n" + txt
            if res["status"] in ("ok", "timeout", "exited") and re.search(r"(?i)\b(error|exception)\b", txt):
                m = re.search(r"(?im)^.*\b(?:error|exception)\b.*$", txt)
                res["status"], res["error"] = "crash", f"{lf}: {m.group(0).strip()[:400]}"
    rep = res.get("report") or {}
    if res["status"] == "ok" and not rep.get("draws"):
        res["status"], res["error"] = "inconclusive", "the test plug-in never ran a frame (did the game start?)"
    if res.get("black") and res["status"] in ("ok", "timeout", "exited"):
        res["status"], res["error"] = "inconclusive", "every screenshot was black (the game didn't render here)"
    if res["shots"] and not res.get("black") and res["status"] in ("timeout", "exited", "no_start", "frozen"):
        try:
            seen = read_screen(name, res["shots"][-1], shots_set)
            res["screen"] = seen.get("screen", "")
            if seen.get("error") and seen.get("text"):
                res["status"], res["error"] = "crash", seen["text"]
        except Exception as e:  # noqa: BLE001
            log(f"  (couldn't read the screen: {e})")
    return res


# --- the known-good baseline: the untouched original through the same scenario -------------------------------------
def baseline_key(name, gml, seconds, keys):
    import hashlib
    g = projects.pdir(name) / "game"
    stamp = ""
    for f in sorted(g.glob("*")):
        if f.is_file():
            st = f.stat()
            stamp += f"{f.name}:{st.st_size}:{int(st.st_mtime)};"
    c = chosen_renderer(name) or {}
    return hashlib.sha1(json.dumps([gml, seconds, keys, stamp, c.get("renderer")]).encode()).hexdigest()[:12]


def baseline(name, gml, seconds, keys=None, log=print, cancel=None):
    """Run the ORIGINAL game through the scenario (cached: the original never changes). If the script uses names only
    the mod has (it won't compile into the original), the original runs its start-up only. -> result + "mode"."""
    key = baseline_key(name, gml, seconds, keys)
    cache = projects.pdir(name) / "work" / "playtest" / f"baseline-{key}.json"
    if cache.exists():
        log("using the saved result of the original game for this scenario")
        return dict(json.loads(cache.read_text(encoding="utf-8")), cached=True)
    mode = "same scenario"
    try:
        res = test_once(name, gml, seconds, keys, log, cancel, modded=False)
    except RuntimeError as e:
        if not gml.strip():
            raise
        log(f"the test script doesn't fit the original game ({str(e)[:160]}), so the original runs its start-up only")
        mode = "start-up only (the script uses names only the mod has)"
        res = test_once(name, "", min(seconds, 30), keys, log, cancel, modded=False)
    res["mode"] = mode
    if res.get("status") != "stopped":
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res


def summary(res):
    rep = res.get("report") or {}
    return (f"{res.get('status')}" + (f" ({res['error'][:300]})" if res.get("error") else "") +
            (f"; checkpoints: {rep.get('marks') or 'none'}; frames drawn: {rep.get('draws')}; room at the end: "
             f"{rep.get('room') or '?'}" if rep else "") + (f"; ran: {res['mode']}" if res.get("mode") else ""))
