"""Cloud test for RPG Maker MV/MZ: the game's web build in headless Chromium (Playwright). No Wine needed.

A hook installed before the game boots catches every error (window errors, promise rejections, the engine's own
SceneManager.catchException / onError and Graphics.printError) with its stack, records checkpoints, and runs the
scenario: an async JavaScript function Qwen writes, with helpers:
  await ms.wait(seconds)        ms.mark("text")          ms.fail("what's wrong")
  ms.scene()  -> "Scene_Map"    ms.newGame()             await ms.loadSave(1)
  await ms.waitFor(() => cond, seconds)                  await ms.key("ok"), ms.key("cancel"), ms.key("down")...
Save files the user provided (file1.rmmzsave / file1.rpgsave, global, config) are served to the game.
"""
import base64
import functools
import os
import http.server
import json
import mimetypes
import shutil
import socketserver
import threading
import time
from pathlib import Path

from . import projects

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("text/javascript", ".js")

HOOK = r"""
(() => {
  // Desktop-only (NW.js) functions some plugins call without checking: harmless stand-ins, so they don't crash the
  // browser test. The engine is told it's in a browser (Utils.isNwjs = false) so saves still use the browser path.
  const nwUsed = [];
  const nwFail = (what) => { throw new Error("MS_DESKTOP_ONLY: " + what + " needs the desktop (NW.js) version"); };
  const fsStub = {existsSync: () => false, readFileSync: (f) => nwFail("reading file " + f),
    writeFileSync: () => {}, mkdirSync: () => {}, readdirSync: () => [], unlinkSync: () => {},
    statSync: () => ({isDirectory: () => false, isFile: () => false, size: 0}), renameSync: () => {},
    readFile: (f, a, cb) => (cb || a)(new Error("MS_DESKTOP_ONLY: reading " + f)), writeFile: (f, d, a, cb) => (cb || a || (() => {}))(null)};
  const pathStub = {join: (...a) => a.join("/").replace(/\/+/g, "/"), dirname: p => String(p).replace(/\/[^\/]*$/, ""),
    basename: p => String(p).replace(/.*\//, ""), extname: p => (String(p).match(/\.[^.\/]*$/) || [""])[0],
    resolve: (...a) => a.join("/"), sep: "/"};
  const nwWin = {on() {}, close() {}, focus() {}, showDevTools() {}, maximize() {}, enterFullscreen() {},
    leaveFullscreen() {}, isFullscreen: false, width: 816, height: 624};
  if (typeof window.require === "undefined") {
    window.require = (m) => { nwUsed.push(m); return ({fs: fsStub, path: pathStub, os: {platform: () => "linux", homedir: () => "/home"},
      "nw.gui": {Window: {get: () => nwWin}, App: {argv: [], quit() {}}}, child_process: {exec() {}, execSync: () => ""}})[m] || {}; };
    window.nw = window.nw || {Window: {get: () => nwWin}, App: {argv: [], quit() {}}};
    window.process = window.process || {env: {}, platform: "linux", argv: [], versions: {}, cwd: () => "/",
                                         mainModule: {filename: location.pathname}, on() {}, exit() {}};
  }
  const ms = window.__ms = {marks: [], _fail: "", errors: [], done: false, started: false, saves: __SAVES__, nwUsed};
  const errText = (e, where) => {
    if (!e) return where + ": (no details)";
    const msg = (e && e.message) ? e.message : String(e);
    return (where ? where + ": " : "") + msg + (e && e.stack ? "\n" + e.stack : "");
  };
  window.addEventListener("error", ev => ms.errors.push(errText(ev.error || ev.message, "window error")));
  window.addEventListener("unhandledrejection", ev => ms.errors.push(errText(ev.reason, "unhandled promise")));
  ms.mark = t => ms.marks.push(String(t));
  ms.fail = t => { ms._fail = String(t); };
  ms.wait = s => new Promise(r => setTimeout(r, s * 1000));
  ms.scene = () => (window.SceneManager && SceneManager._scene) ? SceneManager._scene.constructor.name : "";
  ms.newGame = () => { DataManager.setupNewGame(); SceneManager.goto(Scene_Map); };
  ms.loadSave = async id => {
    const r = DataManager.loadGame(id);
    if (r && r.then) await r; else if (!r) throw new Error("loadGame(" + id + ") returned false");
    if ($gameSystem && $gameSystem.onAfterLoad) $gameSystem.onAfterLoad();     // same order as Scene_Load
    try { if (window.Scene_Load && Scene_Load.prototype.reloadMapIfUpdated) Scene_Load.prototype.reloadMapIfUpdated.call({}); } catch (e) {}
    SceneManager.goto(Scene_Map);
  };
  ms.waitFor = async (fn, s) => { const t = Date.now() + (s || 10) * 1000;
    while (Date.now() < t) { try { if (fn()) return true; } catch (e) {} await ms.wait(0.1); } return false; };
  const KEYS = {ok: "Enter", enter: "Enter", cancel: "Escape", escape: "Escape", up: "ArrowUp", down: "ArrowDown",
                left: "ArrowLeft", right: "ArrowRight", shift: "Shift", z: "z", x: "x", space: " ", pageup: "PageUp",
                pagedown: "PageDown"};
  ms.key = async (k, hold) => {
    const key = KEYS[String(k).toLowerCase()] || k;
    document.dispatchEvent(new KeyboardEvent("keydown", {key, code: key, keyCode: ({Enter:13,Escape:27,ArrowUp:38,
      ArrowDown:40,ArrowLeft:37,ArrowRight:39,Shift:16," ":32,z:90,x:88,PageUp:33,PageDown:34})[key] || 0, bubbles: true}));
    await ms.wait(hold || 0.15);
    document.dispatchEvent(new KeyboardEvent("keyup", {key, code: key, keyCode: ({Enter:13,Escape:27,ArrowUp:38,
      ArrowDown:40,ArrowLeft:37,ArrowRight:39,Shift:16," ":32,z:90,x:88,PageUp:33,PageDown:34})[key] || 0, bubbles: true}));
    await ms.wait(0.1);
  };
  // MV keeps browser saves in localStorage under "RPG File1" / "RPG Global" / "RPG Config"
  try {
    for (const [name, data] of Object.entries(ms.saves)) {
      const m = name.match(/^(file(\d+)|global|config)\.rpgsave$/i);
      if (m) localStorage.setItem(m[2] ? "RPG File" + m[2] : (m[1].toLowerCase() === "global" ? "RPG Global" : "RPG Config"), data);
    }
  } catch (e) {}
  let hooked = false;
  const nwIv = setInterval(() => { if (window.Utils) { Utils.isNwjs = () => false; clearInterval(nwIv); } }, 1);
  const tryHook = () => {
    if (hooked || !window.SceneManager || !window.Graphics) return;
    hooked = true;
    for (const fn of ["catchException", "onError", "catchNormalError", "catchLoadError"]) {
      const old = SceneManager[fn];
      if (typeof old === "function") SceneManager[fn] = function(e) { ms.errors.push(errText(e && (e.error || e),
        "SceneManager." + fn)); return old.apply(this, arguments); };
    }
    const pe = Graphics.printError;
    if (typeof pe === "function") Graphics.printError = function(name, message, error) {
      ms.errors.push(errText(error || {message: name + ": " + message}, "Graphics.printError")); return pe.apply(this, arguments); };
    // MZ keeps browser saves in localforage: serve the user's save files to it
    if (window.StorageManager && StorageManager.loadFromForage && Object.keys(ms.saves).length) {
      const mz = {};
      for (const [name, data] of Object.entries(ms.saves)) { const m = name.match(/^(.+)\.rmmzsave$/i); if (m) mz[m[1]] = data; }
      const lf = StorageManager.loadFromForage.bind(StorageManager), fe = StorageManager.forageExists.bind(StorageManager);
      StorageManager.isLocalMode = () => false;
      StorageManager.loadFromForage = n => (n in mz) ? Promise.resolve(mz[n]) : lf(n);
      StorageManager.forageExists = n => (n in mz) || fe(n);
      if (StorageManager.updateForageKeys) { const uk = StorageManager.updateForageKeys.bind(StorageManager);
        StorageManager.updateForageKeys = () => uk().then(() => { for (const n of Object.keys(mz)) StorageManager._forageKeys.push(n); }); }
    }
    // Save files uploaded without the game's global save (global.rpgsave / global.rmmzsave), or from another
    // playthrough: the game only lists and loads a slot it has an entry for in its global info, so it acted as if
    // there were no saves. Add an entry for every uploaded slot that has none (title and id from THIS game).
    const ids = [];
    for (const name of Object.keys(ms.saves)) { const m = name.match(/^file(\d+)\.(rpgsave|rmmzsave)$/i); if (m) ids.push(+m[1]); }
    const fill = info => {
      if (!Array.isArray(info)) info = [];
      for (const id of ids) {
        if (!info[id] || (window.$dataSystem && info[id].title !== $dataSystem.gameTitle)) {
          info[id] = {globalId: DataManager._globalId, title: window.$dataSystem ? $dataSystem.gameTitle : "",
                      characters: [], faces: [], playtime: "--:--:--", timestamp: Date.now()};
        }
      }
      return info;
    };
    if (ids.length && window.DataManager) {
      if (typeof DataManager.loadGlobalInfo === "function" && !DataManager.savefileInfo) {       // MV
        const lg = DataManager.loadGlobalInfo.bind(DataManager);
        DataManager.loadGlobalInfo = () => fill(lg());
      } else if (typeof DataManager.savefileInfo === "function") {                              // MZ
        const si = DataManager.savefileInfo.bind(DataManager), se = DataManager.savefileExists.bind(DataManager);
        DataManager.savefileInfo = id => { if (ids.includes(id)) DataManager._globalInfo = fill(DataManager._globalInfo); return si(id); };
        DataManager.savefileExists = id => ids.includes(id) || se(id);
        if (DataManager.latestSavefileId) { const ls = DataManager.latestSavefileId.bind(DataManager);
          DataManager.latestSavefileId = () => { DataManager._globalInfo = fill(DataManager._globalInfo); return ls(); }; }
      }
    }
  };
  const iv = setInterval(() => { tryHook(); if (hooked) clearInterval(iv); }, 2);
  // the scenario starts once the title screen (or a map) is up
  const startIv = setInterval(async () => {
    if (ms.started || !hooked) return;
    const sc = ms.scene();
    if (sc === "Scene_Title" || sc === "Scene_Map") {
      ms.started = true; clearInterval(startIv);
      try { await (async (ms) => { __SCENARIO__ })(ms); }
      catch (e) { ms.errors.push(errText(e, "in the test script")); ms.scriptError = true; }
      ms.done = true;
    }
  }, 100);
})();
"""


def available():
    try:
        import playwright  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def web_root(run):
    for c in (run / "www", run):
        if (c / "index.html").exists():
            return c
    return None


def _nocase(path, root):
    """Windows ignores letter case in file names, so games ask for "Window.png" when the file is "window.png".
    Linux doesn't: find the real name one path segment at a time (only when the exact name is missing)."""
    if os.path.exists(path):
        return path
    root = os.path.realpath(root)
    rel = os.path.relpath(os.path.realpath(path), root)
    if rel.startswith(".."):
        return path
    cur = root
    for part in rel.split(os.sep):
        nxt = os.path.join(cur, part)
        if not os.path.exists(nxt):
            try:
                low = part.lower()
                hit = next((n for n in os.listdir(cur) if n.lower() == low), None)
            except OSError:
                return path
            if hit is None:
                return path
            nxt = os.path.join(cur, hit)
        cur = nxt
    return cur


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, path):
        return _nocase(super().translate_path(path), self.directory)


def _serve(root):
    handler = functools.partial(_Quiet, directory=str(root))
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _saves(name):
    sd = projects.pdir(name) / "playtest_saves"
    out = {}
    if sd.exists():
        for f in sd.rglob("*"):
            if f.is_file() and f.suffix.lower() in (".rpgsave", ".rmmzsave"):
                out[f.name] = f.read_text(encoding="utf-8", errors="replace").strip()
    return out


def run(name, run_dir, scenario_js, seconds, log=print, cancel=None, shots_set="shots"):
    """-> the same result shape as playtest.run_game: status ok/crash/failed/inconclusive/timeout/no_start, error,
    shots, report {marks, draws, room}."""
    from . import playtest
    root = web_root(run_dir)
    if not root:
        return {"status": "no_start", "error": "no index.html in the game (is this RPG Maker MV/MZ?)", "shots": [],
                "report": {}, "black": True, "log": ""}
    from playwright.sync_api import sync_playwright
    shots_dir = projects.pdir(name) / "work" / "playtest" / shots_set
    shutil.rmtree(shots_dir, ignore_errors=True)
    shots_dir.mkdir(parents=True)
    hook = HOOK.replace("__SAVES__", json.dumps(_saves(name))).replace("__SCENARIO__", scenario_js or "await ms.wait(1);")
    srv = _serve(root)
    url = f"http://127.0.0.1:{srv.server_address[1]}/index.html"
    console, shots, n = [], [], 0
    state = {}
    t0 = time.time()
    try:
        with sync_playwright() as pw:
            log("starting the game in a headless browser")
            br = pw.chromium.launch(headless=True, args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                                                         "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required",
                                                         "--mute-audio"])
            page = br.new_page(viewport={"width": 816, "height": 624})
            page.add_init_script(hook)
            page.on("console", lambda m: console.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
            page.goto(url, wait_until="load", timeout=60000)
            limit = float(seconds) + 40
            while True:
                if cancel is not None and cancel.is_set():
                    state["stopped"] = True
                    break
                time.sleep(1)
                el = time.time() - t0
                if int(el) % 5 == 0:
                    fn = f"shot_{n:03d}.png"
                    try:
                        page.screenshot(path=str(shots_dir / fn))
                        shots.append(fn)
                        n += 1
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    st = page.evaluate("""() => { const m = window.__ms || {}; return {errors: m.errors || [],
                        marks: m.marks || [], fail: m._fail || "", done: !!m.done, started: !!m.started,
                        scene: m.scene ? m.scene() : "", frames: (window.Graphics && Graphics.frameCount) || 0,
                        map: (window.$gameMap && $gameMap.mapId) ? $gameMap.mapId() : 0,
                        scriptError: !!m.scriptError, nwUsed: m.nwUsed || []}; }""")
                    state.update(st)
                except Exception as e:  # noqa: BLE001
                    console.append(f"evaluate failed: {e}")
                if state.get("errors"):
                    time.sleep(1.5)
                    break
                if state.get("done") and el > 3:
                    time.sleep(2)              # let the last scene draw a few frames
                    break
                if el > limit:
                    state["timeout"] = True
                    break
            fn = f"shot_{n:03d}.png"
            try:
                page.screenshot(path=str(shots_dir / fn))
                shots.append(fn)
            except Exception:  # noqa: BLE001
                pass
            br.close()
    finally:
        srv.shutdown()
    black = playtest.all_black(shots_dir, shots)
    rep = {"marks": "; ".join(state.get("marks") or []) + ("; " if state.get("marks") else ""),
           "draws": int(state.get("frames") or 0),
           "room": (state.get("scene") or "?") + (f" (map {state['map']})" if state.get("map") else "")}
    if state.get("nwUsed"):
        rep["desktop_only"] = sorted(set(state["nwUsed"]))
    base = {"shots": shots, "black": black, "report": rep, "log": "\n".join(console[-60:])}
    if state.get("stopped"):
        return dict(base, status="stopped", error="")
    if state.get("errors"):
        err = state["errors"][0]
        if "MS_DESKTOP_ONLY" in err:
            return dict(base, status="inconclusive", error=(
                "a plugin needs the desktop (NW.js) version of the game (" + err.split("MS_DESKTOP_ONLY: ", 1)[1]
                .split("\n")[0][:200] + "), which the browser test can't provide. Test this part on your PC."))
        if state.get("scriptError") and len(state["errors"]) == 1:
            return dict(base, status="failed", error="the test script itself failed: " + err[:3000])
        return dict(base, status="crash", error=err[:6000])
    if not state.get("started"):
        return dict(base, status="no_start" if rep["draws"] == 0 else "inconclusive",
                    error="the game never reached its title screen" + (f" (console: {console[-1][:300]})" if console else ""))
    if rep["draws"] == 0 or black:
        return dict(base, status="inconclusive", error="the game never drew anything here" if rep["draws"] == 0
                    else "every screenshot was black")
    if state.get("fail"):
        return dict(base, status="failed", error=state["fail"])
    if state.get("timeout") and not state.get("done"):
        return dict(base, status="timeout", error="the test script didn't finish in time")
    return dict(base, status="ok", error="")
