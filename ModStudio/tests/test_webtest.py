"""RPG Maker browser test runner (Playwright is a stand-in; the hook's JavaScript is checked with Node if present).
Run: python3 tests/test_webtest.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402
from studio import playtest, projects, webtest  # noqa: E402

STATES = []


class Page:
    def __init__(self):
        self.i, self.hook, self.url = 0, "", ""

    def add_init_script(self, s):
        self.hook = s

    def on(self, *a):
        pass

    def goto(self, url, **k):
        self.url = url

    def screenshot(self, path):
        Image.new("RGB", (64, 48), (90, 120, 200)).save(path)

    def evaluate(self, js):
        st = STATES[min(self.i, len(STATES) - 1)]
        self.i += 1
        return st


PAGES = []


class Browser:
    def new_page(self, **k):
        p = Page()
        PAGES.append(p)
        return p

    def close(self):
        pass


class PW:
    def __enter__(self):
        return types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda **k: Browser()))

    def __exit__(self, *a):
        return False


sync_api = types.ModuleType("playwright.sync_api")
sync_api.sync_playwright = lambda: PW()
sys.modules["playwright"] = types.ModuleType("playwright")
sys.modules["playwright.sync_api"] = sync_api
webtest.time.sleep = lambda s: None


def setup():
    projects.create("W")
    projects.save_settings("W", {"engine": "rpgmaker"})
    p = projects.pdir("W")
    (p / "game" / "js").mkdir(parents=True, exist_ok=True)
    (p / "game" / "index.html").write_text("<html></html>")
    (p / "playtest_saves").mkdir(exist_ok=True)
    (p / "playtest_saves" / "file1.rmmzsave").write_text("ZIPDATA")
    return p


def st(**k):
    d = {"errors": [], "marks": [], "fail": "", "done": False, "started": True, "scene": "Scene_Map", "frames": 300,
         "map": 4, "scriptError": False}
    d.update(k)
    return d


def test_results(p):
    run = p / "game"
    global STATES
    STATES = [st(), st(marks=["on the map"], done=True)]
    r = webtest.run("W", run, "ms.mark('x')", 20, log=lambda *_: None)
    assert r["status"] == "ok" and r["report"]["marks"] == "on the map; " and r["report"]["room"] == "Scene_Map (map 4)"
    assert '"file1.rmmzsave": "ZIPDATA"' in PAGES[-1].hook and "ms.mark('x')" in PAGES[-1].hook
    STATES = [st(errors=["SceneManager.catchException: TypeError: x is undefined\n    at Game_Battler.gainHp"])]
    r = webtest.run("W", run, "", 20, log=lambda *_: None)
    assert r["status"] == "crash" and "gainHp" in r["error"]
    STATES = [st(errors=["in the test script: ReferenceError: foo"], scriptError=True)]
    assert webtest.run("W", run, "", 20, log=lambda *_: None)["status"] == "failed"
    STATES = [st(done=True, fail="the item menu didn't open")]
    r = webtest.run("W", run, "", 20, log=lambda *_: None)
    assert r["status"] == "failed" and "item menu" in r["error"]
    STATES = [st(errors=["SceneManager.catchException: Error: MS_DESKTOP_ONLY: reading file save/config.rpgsave needs "
                         "the desktop (NW.js) version\n at Plugin.load"])]
    r = webtest.run("W", run, "", 20, log=lambda *_: None)
    assert r["status"] == "inconclusive" and "desktop (NW.js)" in r["error"] and "Test this part on your PC" in r["error"]
    STATES = [st(done=True, frames=0)]
    assert webtest.run("W", run, "", 20, log=lambda *_: None)["status"] == "inconclusive"
    STATES = [st(started=False, frames=0, scene="")] * 3
    assert webtest.run("W", run, "", 1, log=lambda *_: None)["status"] == "no_start"
    # the test flow picks the browser for RPG Maker (no Wine needed)
    assert playtest.tools("rpgmaker")["ready"] and playtest.tools("rpgmaker").get("browser")
    projects.build_out = lambda name, log: None
    STATES = [st(marks=["a"], done=True)]
    r = playtest.test_once("W", "ms.mark('a')", 20, log=lambda *_: None)
    assert r["status"] == "ok" and r["renderer"] == "browser" and r["set"] == "shots"
    print("  results OK (ok / crash with stack / script error / check failed / nothing drawn / no start; browser "
          "chosen for RPG Maker; the user's saves passed to the game)")


def test_hook_js():
    node = shutil.which("node")
    if not node:
        print("  (node not installed: hook script check skipped)")
        return
    hook = webtest.HOOK.replace("__SAVES__", json.dumps({"file1.rmmzsave": "ZIPDATA"})).replace(
        "__SCENARIO__", 'ms.newGame(); await ms.waitFor(() => ms.scene() === "Scene_Map", 5); ms.mark("map");'
                        'await ms.loadSave(1); ms.mark("loaded " + loadedFrom); $gameParty.boom();')
    env = r'''
globalThis.window = globalThis; window.addEventListener = () => {}; globalThis.localStorage = {setItem(){}};
globalThis.KeyboardEvent = class {}; globalThis.document = {dispatchEvent(){}};
let loadedFrom = ""; class Scene_Title {}; class Scene_Map {}; globalThis.Scene_Title = Scene_Title; globalThis.Scene_Map = Scene_Map;
globalThis.$gameParty = {boom() { SceneManager.catchException(new Error("hp of undefined")); }}; globalThis.$gameSystem = {};
setTimeout(() => {
  globalThis.Graphics = {frameCount: 0};
  globalThis.StorageManager = {loadFromForage: n => Promise.resolve("disk"), forageExists: () => false};
  globalThis.SceneManager = {_scene: new Scene_Title(), goto(c) { this._scene = new c(); }, catchException() {}};
  globalThis.DataManager = {setupNewGame(){}, loadGame: id => StorageManager.loadFromForage("file" + id).then(d => { loadedFrom = d; return true; })};
}, 30);
'''
    env += r'''
setTimeout(() => { globalThis.Utils = {isNwjs: () => true}; }, 5);
setTimeout(() => { const fs = window.require("fs"); globalThis.__plug = [fs.existsSync("save"), Utils.isNwjs(), typeof window.require("path").join]; }, 60);
'''
    end = r'''setTimeout(() => { const m = window.__ms; console.log(JSON.stringify({marks: m.marks, errors: m.errors.length, plug: globalThis.__plug, nw: m.nwUsed})); process.exit(0); }, 2500);'''
    f = TMP / "hook.js"
    f.write_text(env + hook + end)
    out = json.loads(subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30).stdout)
    assert out["marks"] == ["map", "loaded ZIPDATA"] and out["errors"] == 1, out
    assert out["plug"] == [False, False, "function"] and "fs" in out["nw"], out      # stand-ins; still "a browser"
    print("  hook OK (runs the scenario at the title screen, serves the user's MZ save, catches engine errors)")

    # MV saves uploaded WITHOUT global.rpgsave (or from another playthrough): the slot is listed and loads anyway
    hook = webtest.HOOK.replace("__SAVES__", json.dumps({"file3.rpgsave": "SAVE3"})).replace(
        "__SCENARIO__", 'ms.mark("listed " + DataManager.isThisGameFile(3) + " " + DataManager.isThisGameFile(2));'
                        'await ms.loadSave(3); ms.mark("loaded " + loadedFrom);')
    mv = r'''
globalThis.window = globalThis; window.addEventListener = () => {}; const LS = {};
globalThis.localStorage = {setItem(k, v){ LS[k] = v; }, getItem(k){ return LS[k] || null; }};
globalThis.KeyboardEvent = class {}; globalThis.document = {dispatchEvent(){}};
let loadedFrom = ""; class Scene_Title {}; class Scene_Map {}; globalThis.Scene_Title = Scene_Title; globalThis.Scene_Map = Scene_Map;
globalThis.$gameSystem = {}; globalThis.$dataSystem = {gameTitle: "Hero Quest"};
setTimeout(() => {
  globalThis.Graphics = {frameCount: 0};
  globalThis.StorageManager = {};
  globalThis.SceneManager = {_scene: new Scene_Title(), goto(c) { this._scene = new c(); }, catchException() {}};
  globalThis.DataManager = {_globalId: "RPGMV", setupNewGame(){},
    loadGlobalInfo() { const g = localStorage.getItem("RPG Global"); return g ? JSON.parse(g) : null; },   // MV
    isThisGameFile(id) { const g = this.loadGlobalInfo(); return !!(g && g[id] && g[id].globalId === this._globalId
                                                                       && g[id].title === $dataSystem.gameTitle); },
    loadGame(id) { if (!this.isThisGameFile(id)) return false; loadedFrom = localStorage.getItem("RPG File" + id); return true; }};
}, 30);
'''
    f = TMP / "hook_mv.js"
    f.write_text(mv + hook + end)
    out = json.loads(subprocess.run([node, str(f)], capture_output=True, text=True, timeout=30).stdout)
    assert out["marks"] == ["listed true false", "loaded SAVE3"], out
    print("  hook OK (MV save uploaded without global.rpgsave: listed and loaded anyway)")


if __name__ == "__main__":
    p = setup()
    print("results"); test_results(p)
    print("hook"); test_hook_js()
    print("ALL WEBTEST TESTS PASSED")
