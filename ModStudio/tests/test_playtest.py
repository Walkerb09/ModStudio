"""Cloud test tests (no Wine/GPU here: the game process, Wine and Qwen are stand-ins).
Run: python3 tests/test_playtest.py"""
import json
import os
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k", MODSTUDIO_WINEPREFIX=str(TMP / "wine"))
sys.path.insert(0, str(ROOT))
from studio import coder, llm, playtest as pt, projects  # noqa: E402


def setup():
    projects.create("pt")
    p = projects.pdir("pt")
    g = p / "game"
    (g / "sub").mkdir(parents=True, exist_ok=True)
    (g / "data.win").write_bytes(b"ORIGINAL DATA")
    (g / "Goddess.exe").write_bytes(b"MZ" + b"x" * 5000)
    (g / "unins000.exe").write_bytes(b"MZ" + b"x" * 90000)
    (g / "sub" / "text.txt").write_text("original text")
    (p / "mod" / "files" / "sub").mkdir(parents=True, exist_ok=True)
    (p / "mod" / "files" / "sub" / "text.txt").write_text("modded text")
    projects.save_settings("pt", {"engine": "gamemaker"})
    return p


def test_assemble_and_inject(p):
    from studio.adapters import gamemaker
    projects.build_out = lambda name, log=print: []           # export step (UTMT) not available here
    run = pt.assemble("pt")
    assert (run / "sub" / "text.txt").read_text() == "modded text"
    assert (p / "game" / "sub" / "text.txt").read_text() == "original text"          # original untouched
    assert pt.find_exe(run).name == "Goddess.exe"                                     # not the uninstaller
    seen = {}

    def fake_utmt(data, script, env, output=None, log=print):
        seen["script"], seen["plan"] = script.name, json.loads(Path(env["MS_IN"]).read_text())
        Path(output).write_bytes(Path(data).read_bytes() + b"+HOOK")
    gamemaker.run_utmt = fake_utmt
    pt.inject("pt", run, 'if (__ms_frame == 120) { scr_load(0); }', 20)
    assert (run / "data.win").read_bytes() == b"ORIGINAL DATA+HOOK"
    assert (p / "game" / "data.win").read_bytes() == b"ORIGINAL DATA"                  # hard link not written through
    plan = seen["plan"]
    assert seen["script"] == "ms_test_inject.csx"
    assert "exception_unhandled_handler" in plan["create23"] and "exception_unhandled_handler" not in plan["create_old"]
    assert "scr_load(0)" in plan["step"] and "global.__ms_t == round(20 * __ms_fps)" in plan["step"] and "game_end()" in plan["step"]
    assert (ROOT / "tools" / "ms_test_inject.csx").exists()
    print("  build OK (test copy from game + export + mod files; originals never written; hook with crash catcher)")
    return run


class FakeProc:
    def __init__(self, behaviour):
        self.behaviour, self.done = behaviour, False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        time.sleep(1.2)
        area = TMP / "wine" / "drive_c" / "users" / "root" / "AppData" / "Local" / "Goddess"
        area.mkdir(parents=True, exist_ok=True)
        if self.behaviour == "crash":
            (area / "ms_test_result.txt").write_text("CRASH\nERROR in action number 1 of Draw Event for object obj_god:\n"
                                                     "DoAdd :2: undefined value\ngml_Object_obj_god_Draw_0 (line 3)\n")
        elif self.behaviour == "ok":
            (area / "ms_test_result.txt").write_text("OK\nMARKS: save loaded; game over triggered; \nDRAWS: 840\n"
                                                     "ROOM: rm_gameover\nINSTANCES: 12\n"
                                                     "OBJ obj_ms_test|-15999|1|none|1|0,0\n"
                                                     "OBJ obj_bg|100|1|spr_bg|1|0,0\n"
                                                     "OBJ obj_black|-12000|1|spr_px|0.8|0,0\n"
                                                     "OBJ obj_game_over|-10000|1|spr_gameover_11|1|640,360\n")
        elif self.behaviour == "nodraw":
            (area / "ms_test_result.txt").write_text("OK\nMARKS: save loaded; \nDRAWS: 0\nROOM: rm_title\n")
        elif self.behaviour == "fail":
            (area / "ms_test_result.txt").write_text("FAIL game over screen never appeared\nMARKS: save loaded; \n"
                                                     "DRAWS: 600\nROOM: rm_battle\n")
        elif self.behaviour == "slow":
            (area / "ms_test_result.txt").write_text("SLOW reached frame 300 of 1200\nMARKS: save loaded; \nDRAWS: 290\n"
                                                     "FRAME: 300\nFPS: 4\nROOM: rm_gameover\nREACTIVATED: 1\n")
        elif self.behaviour == "frozen":
            b = area / "ms_test_beat.txt"
            b.write_text("BEAT\nMARKS: save loaded; game over opened; \nFRAME: 610\nFPS: 30\nROOM: rm_gameover\n")
            os.utime(b, (time.time() - 60, time.time() - 60))      # no heartbeat for a minute; the game is still open
            return
        elif self.behaviour == "quit":
            self.done = True
            return
        if self.behaviour in ("crash", "ok", "nodraw", "fail", "slow"):
            time.sleep(0.5)
            self.done = True

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True


def test_run_game(p, run):
    calls = []
    pt.tools = lambda *a: {"wine": "/usr/bin/wine", "xvfb": "/usr/bin/Xvfb", "xdotool": None, "ready": True, "missing": []}
    pt.ensure_display = lambda log=print: None
    pt.ensure_prefix = lambda log=print: None
    pt.kill_wine = lambda: None

    colour = {"v": (90, 40, 120)}

    def shot(path):
        from PIL import Image
        Image.new("RGB", (64, 36), colour["v"]).save(path)
        return True
    pt.screenshot = shot
    behaviour = {"v": "crash"}
    orig_popen = pt.subprocess.Popen

    def popen(cmd, **kw):
        calls.append((cmd, kw.get("cwd"), kw.get("env", {}).get("WINEPREFIX"), kw.get("env", {}).get("DISPLAY")))
        return FakeProc(behaviour["v"])
    pt.subprocess.Popen = popen
    try:
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "crash" and "DoAdd :2: undefined value" in res["error"], res
        assert calls[0][0][1].endswith("Goddess.exe") and calls[0][1].endswith("run") and calls[0][3] == pt.DISPLAY
        assert calls[0][2] == str(TMP / "wine") and res["shots"]
        area = (p / "work" / "playtest" / "save_area.txt").read_text()
        assert area.endswith("AppData/Local/Goddess")                      # the game's save folder, found
        # saves from playtest_saves are copied into it on the next run
        (p / "playtest_saves").mkdir(exist_ok=True)
        (p / "playtest_saves" / "save0.ini").write_text("[slot]\nlevel=5\n")
        behaviour["v"] = "ok"
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "ok" and (Path(area) / "save0.ini").read_text().startswith("[slot]")
        assert res["report"]["marks"].startswith("save loaded") and res["report"]["draws"] == 840
        ot = pt.objects_text(res["report"])
        assert "obj_ms_test" not in ot and ot.index("obj_black") < ot.index("obj_game_over") < ot.index("obj_bg")
        assert "alpha 0.8" in ot and "spr_gameover_11" in ot
        behaviour["v"] = "nodraw"                                           # game logic ran, but nothing was drawn
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "inconclusive" and "Draw events" in res["error"], res
        behaviour["v"] = "ok"
        colour["v"] = (2, 2, 2)                                             # every screenshot black
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "inconclusive" and "black" in res["error"], res
        colour["v"] = (90, 40, 120)
        behaviour["v"] = "fail"                                             # the test's own check failed
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "failed" and res["error"] == "game over screen never appeared", res
        behaviour["v"] = "slow"                                             # too slow to finish: not a crash
        res = pt.run_game("pt", run, 40)
        assert res["status"] == "slow" and "300 of 1200" in res["error"] and "4 fps" in res["error"], res
        assert res["report"]["reactivated"] == 1
        behaviour["v"] = "frozen"                                           # heartbeat stopped, game still open
        res = pt.run_game("pt", run, 40)
        assert res["status"] == "frozen" and "FROZE" in res["error"] and "rm_gameover" in res["error"]
        assert "game over opened" in res["error"]
        behaviour["v"] = "quit"                                             # closes at once, no result
        res = pt.run_game("pt", run, 20)
        assert res["status"] == "no_start", res
    finally:
        pt.subprocess.Popen = orig_popen
    print("  run OK (crash text read; pass needs drawn frames + checkpoints; black screen / no drawing = inconclusive;"
          " failed checks reported; saves copied)")


def test_loop():
    scripts = []

    def fake_stream(msgs, think=True, **kw):
        last = msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else msgs[-1]["content"][0]["text"]
        scripts.append(last)
        if "Test scenario:" in last:
            yield ("text", 'Script:\n<<<TEST seconds=25\nif (__ms_frame == 120) { scr_load(0); }\n>>>END\n'
                           '<<<KEYS ["wait 4", "key Return"]>>>')
        else:
            yield ("text", "Fixed: geo_x is now set in Create.\n<<<EDIT mod/gml/x.gml\n<<<<<<< SEARCH\na\n=======\nb\n"
                           ">>>>>>> REPLACE\n>>>END")
    llm.chat_stream = fake_stream
    results = iter([{"status": "crash", "error": "DoAdd :2: undefined value\ngml_Object_obj_god_Draw_0", "shots": ["s1.png"]},
                    {"status": "ok", "error": "", "shots": ["s2.png"],
                     "report": {"marks": "save loaded; game over triggered; ", "draws": 900, "room": "rm_gameover"}}])
    runs, base_runs = [], []
    base_ok = {"status": "ok", "error": "", "shots": ["b1.png"],
               "report": {"marks": "save loaded; ", "draws": 700, "room": "rm_title"}}

    def fake_once(name, gml, seconds, keys, log=print, cancel=None, modded=True, wall=None):
        if not modded:
            base_runs.append(gml)
            return dict(base_ok)
        runs.append((gml, seconds, keys))
        log("starting Goddess.exe under Wine")
        return next(results)
    pt.test_once = fake_once
    evs = list(coder.playtest("pt", "load the first save and trigger game over", think=False, rounds=3))
    status = [str(e["v"]) for e in evs if e["t"] == "status"]
    assert runs[0] == ("if (__ms_frame == 120) { scr_load(0); }", 25, ["wait 4", "key Return"]), runs[0]
    assert len(runs) == 2 and any("Test 1: the game crashed" in s for s in status)
    assert any("Test 2 passed" in s and "after 1 fix" in s for s in status), status
    assert [e["v"]["status"] for e in evs if e["t"] == "shots" and e["v"].get("set") == "shots"] == ["crash", "ok"]
    assert "CRASHED" in scripts[1] and "automatic cloud test" in scripts[1] and "obj_ms_test" in scripts[1]
    assert "the ORIGINAL (unmodded) game with the same test: ok" in scripts[1]          # the baseline, side by side
    assert len(base_runs) == 1                                                        # the original ran once
    titles = [e["v"]["title"] for e in evs if e["t"] == "step"]
    assert titles[:5] == ["Writing the test scenario", "Running the ORIGINAL game (baseline)", "Running the game (test 1)",
                          "Fixing the crash (1/3)", "Running the game (test 2)"], titles
    assert [e["v"].get("label") for e in evs if e["t"] == "shots"][0] == "original game"
    assert any("Checkpoints: save loaded; game over triggered" in s for s in status)
    # baseline cases: the original can't draw here -> the mod's "ok" is not a pass, and the reason is the machine
    def once_factory(base, mod):
        def f(name, gml, seconds, keys, log=print, cancel=None, modded=True, wall=None):
            return dict(base if not modded else mod)
        return f
    ok_mod = {"status": "ok", "error": "", "shots": [], "report": {"marks": "x; ", "draws": 0, "room": "r"}}
    pt.test_once = once_factory({"status": "inconclusive", "error": "every screenshot was black", "shots": []}, ok_mod)
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    evs = list(coder.playtest("pt", "x", think=False))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    assert "ORIGINAL game doesn't draw on this machine either" in st and "couldn't be tested on this machine" in st
    assert "✓" not in st
    # the original doesn't start -> stop, nothing else runs
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    pt.test_once = once_factory({"status": "no_start", "error": "", "shots": []}, ok_mod)
    evs = list(coder.playtest("pt", "x", think=False))
    assert any("doesn't start under Wine on this machine either" in str(e["v"]) for e in evs if e["t"] == "error")
    assert not any(e["t"] == "step" and "test 1" in e["v"]["title"] for e in evs)
    # a black-screen run is never a pass; a run without checkpoints isn't either
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    for res, needle in (({"status": "inconclusive", "error": "every screenshot was black", "shots": [], "report": {}},
                         "the mod broke drawing"),
                        ({"status": "ok", "error": "", "shots": [], "report": {"marks": "", "draws": 50, "room": "r"}},
                         "NOT proof")):
        pt.test_once = lambda *a, _r=res, modded=True, **k: dict(_r) if modded else {"status": "ok", "error": "",
                                                                                     "shots": [], "report": {}}
        for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
            f.unlink()
        evs = list(coder.playtest("pt", "x", think=False))
        errs = [str(e["v"]) for e in evs if e["t"] == "error"]
        assert any(needle in x for x in errs) and not any("passed" in str(e["v"]) for e in evs if e["t"] == "status"), errs
    # not installed: a clear message, nothing runs
    pt.tools = lambda *a: {"ready": False, "missing": ["wine", "Xvfb"]}
    evs = list(coder.playtest("pt", "x"))
    assert "install_testing.sh" in evs[0]["v"]
    print("  loop OK (scenario script + keys -> run -> crash -> Qwen fixes -> re-run -> passed)")


def test_baseline_crash_logic():
    """The original crashing with the script is normal when the script uses what only the mod adds: the mod gets
    tested anyway; only the SAME crash in both means the script is wrong."""
    asked = []

    def fake_stream(msgs, think=True, **kw):
        last = msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else msgs[-1]["content"][0]["text"]
        asked.append(last)
        if "Test scenario:" in last or "crashes the ORIGINAL game and the MODDED game" in last:
            yield ("text", "<<<TEST seconds=20\nglobal.__ms_marks += \"x; \";\n>>>END")
        else:
            yield ("text", "Fixed the mod.")
    llm.chat_stream = fake_stream
    pt.tools = lambda *a: {"wine": "/usr/bin/wine", "xvfb": "/usr/bin/Xvfb", "xdotool": None, "ready": True, "missing": []}
    go_crash = ("ERROR in\naction number 1\nof Create Event\nfor object obj_gameover:\n\nVariable obj_gameover.spr(100012, -1) "
                "not set before reading it.\n at gml_Object_obj_gameover_Create_0 (line 3)")
    orig_crash = ("ERROR in\naction number 1\nof Step Event\nfor object obj_ms_test:\n\nVariable obj_gameover not set\n"
                  " at gml_Object_obj_ms_test_Step_0 (line 4)")
    ok = {"status": "ok", "error": "", "shots": [], "report": {"marks": "x; ", "draws": 300, "room": "r"}}
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    mods = iter([{"status": "crash", "error": go_crash, "shots": []}, dict(ok)])
    pt.test_once = lambda name, gml, seconds, keys, log=print, cancel=None, modded=True, wall=None: (
        {"status": "crash", "error": orig_crash, "shots": []} if not modded else next(mods))
    evs = list(coder.playtest("pt", "trigger the game over screen", think=False, rounds=3))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    assert "That's expected when the scenario uses something only the mod adds" in st, st[:1500]
    assert "script is at fault" not in st.replace("only if it crashes in the SAME place is the script at fault", "")
    assert any("CRASHED" in a or "crash" in a.lower() for a in asked[1:]) and "✓ Test 2 passed" in st
    # the same crash in both -> the script gets rewritten, not the mod
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    asked.clear()
    mods = iter([{"status": "crash", "error": orig_crash, "shots": []}, dict(ok)])
    evs = list(coder.playtest("pt", "trigger the game over screen", think=False, rounds=3))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    assert "SAME crash the original game had" in st and any("Don't change the mod" in a for a in asked)
    assert "✓ Test 2 passed" in st
    print("  baseline crash logic OK (original crashing on mod-only things is normal; only the same crash blames "
          "the script)")


def test_slow_and_frozen():
    asked = []

    def fake_stream(msgs, think=True, **kw):
        last = msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else msgs[-1]["content"][0]["text"]
        asked.append(last)
        yield ("text", "<<<TEST seconds=40\nglobal.__ms_marks += \"x; \";\n>>>END")
    llm.chat_stream = fake_stream
    pt.tools = lambda *a: {"wine": "/usr/bin/wine", "xvfb": "/usr/bin/Xvfb", "xdotool": None, "ready": True, "missing": []}
    ok = {"status": "ok", "error": "", "shots": [], "report": {"marks": "x; ", "draws": 300, "room": "r"}}
    walls = []
    mods = iter([{"status": "slow", "error": "the game ran too slowly ...: it reached frame 300 of 1200 frames",
                  "shots": [], "report": {"marks": "x; ", "fps": 4}}, dict(ok)])

    def once(name, gml, seconds, keys, log=print, cancel=None, modded=True, wall=None):
        if not modded:
            return dict(ok)
        walls.append(wall)
        return next(mods)
    pt.test_once = once
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    evs = list(coder.playtest("pt", "trigger game over", think=False, rounds=3))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    # 90 s gave 300 of 1200 frames -> about 6 minutes of real time, once, and no Qwen fix (it isn't a bug)
    assert walls[0] is None and 400 < walls[1] < 500 and "runs slowly" in st and "✓ Test" in st
    assert not any("crash" in a.lower() and "Test scenario" not in a for a in asked)
    # frozen = a real bug: Qwen gets it like a crash
    asked.clear()
    mods = iter([{"status": "frozen", "error": "the game FROZE: no new frames for 30 s ... at room rm_gameover",
                  "shots": [], "report": {"marks": "x; "}}, dict(ok)])
    for f in (projects.pdir("pt") / "work" / "playtest").glob("baseline-*.json"):
        f.unlink()
    evs = list(coder.playtest("pt", "trigger game over", think=False, rounds=3))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    assert "the game FROZE" in st and any("FROZE" in a for a in asked[1:]) and "✓ Test 2 passed" in st
    print("  slow/frozen OK (slow machine -> one rerun with enough real time; a freeze goes to Qwen like a crash)")


def test_chat_cloudtest():
    # "test: ..." in the chat box is a cloud test; Qwen can ask for one with <<<CLOUDTEST ...>>>
    m = coder.CHAT_TEST_RX.match("Cloud test: load the first save and lose")
    assert m and m.group(1) == "load the first save and lose"
    assert coder.CHAT_TEST_RX.match("test - open the menu").group(1) == "open the menu"
    assert not coder.CHAT_TEST_RX.match("testing the menu is broken, fix it")
    calls = []

    def fake_turn(name, text, attach=None, images=None, think=True, cancel=None, **kw):
        yield {"t": "status", "v": "editing"}
        yield {"t": "done", "v": "Fixed the menu.\n<<<CLOUDTEST Open the game over screen and pick Quit to title>>>"}

    def fake_play(name, scenario, think=True, cancel=None, auto_fix=True, rounds=3):
        calls.append(scenario)
        yield {"t": "status", "v": "✓ Test 1 passed"}
        yield {"t": "done"}
    real = (coder.turn, coder.playtest, pt.tools)
    coder.turn, coder.playtest = fake_turn, fake_play
    pt.tools = lambda *a: {"ready": True, "missing": []}
    try:
        evs = list(coder.chat_then_test("pt", "fix the menu"))
        assert calls == ["Open the game over screen and pick Quit to title"]
        assert evs[-1] == {"t": "done", "v": "Fixed the menu.\n<<<CLOUDTEST Open the game over screen and pick Quit to title>>>"}
        assert [e["t"] for e in evs].count("done") == 1
        # the request came in an EARLY round (with the edits); the last round only says "done"
        calls.clear()
        coder.turn = lambda *a, **k: iter([{"t": "done", "v": "All done.",
                                            "all": "Editing now.\n<<<CLOUDTEST: Lose a battle; the menu must show>>>\n\nAll done."}])
        list(coder.chat_then_test("pt", "fix it"))
        assert calls == ["Lose a battle; the menu must show"], calls
        calls.clear()
        coder.turn = lambda *a, **k: iter([{"t": "done", "v": "ok", "all": "<<<CLOUDTEST\nOpen the menu\nand quit\n>>>END"}])
        list(coder.chat_then_test("pt", "fix it"))
        assert calls == ["Open the menu and quit"], calls
        # Qwen wrote a whole test script in its reply: it runs as written, with no writing step
        ran = []
        coder.playtest = lambda name, scenario, think=True, cancel=None, auto_fix=True, rounds=3, given=None, **k: (
            ran.append((scenario, given)), iter([{"t": "status", "v": "ran"}, {"t": "done"}]))[1]
        coder.turn = lambda *a, **k: iter([{"t": "done", "v": "Here's a test.", "all":
                                            "Fixed.\n<<<TEST seconds=60\nif (__ms_frame == 5) global.__ms_marks += \"a; \";\n>>>END"}])
        evs = list(coder.chat_then_test("pt", "test the defeat screen"))
        assert ran and ran[0][0] == "test the defeat screen" and ran[0][1][1] == 60
        assert ran[0][1][0] == 'if (__ms_frame == 5) global.__ms_marks += "a; ";'
        assert any("Qwen wrote a cloud test script" in str(e["v"]) for e in evs if e["t"] == "status")
        coder.playtest = fake_play
        coder.turn = lambda *a, **k: iter([{"t": "done", "v": "Just a text change."}])
        calls.clear()
        evs = list(coder.chat_then_test("pt", "rename it"))
        assert not calls and evs[-1]["v"] == "Just a text change."
    finally:
        coder.turn, coder.playtest, pt.tools = real
    assert "<<<CLOUDTEST" in coder.system_prompt("pt")
    print("  chat cloud test OK ('test: ...' runs a test; Qwen's CLOUDTEST runs right after its reply)")


def test_rerun_and_build_cache(p):
    # the export is skipped when nothing changed; any change to the mod rebuilds
    builds = []
    real_build = projects.build_out
    projects.build_out = lambda name, log: (builds.append(1), (projects.pdir(name) / "out").mkdir(exist_ok=True),
                                            (projects.pdir(name) / "out" / "x.txt").write_text("built"))
    try:
        (p / "work" / "playtest" / "build_stamp.txt").unlink(missing_ok=True)
        pt.assemble("pt", lambda *_: None)
        pt.assemble("pt", lambda *_: None)
        assert len(builds) == 1                                         # second time: reused
        (p / "mod" / "files").mkdir(parents=True, exist_ok=True)
        (p / "mod" / "files" / "new.txt").write_text("changed")
        pt.assemble("pt", lambda *_: None)
        assert len(builds) == 2                                         # the mod changed: rebuilt
    finally:
        projects.build_out = real_build
    # re-run: same script, no writing step
    asked = []

    def fake_stream(msgs, think=True, **kw):
        asked.append(msgs[-1]["content"])
        yield ("text", "<<<TEST seconds=30\nglobal.__ms_marks += \"y; \";\n>>>END")
    llm.chat_stream = fake_stream
    pt.tools = lambda *a: {"ready": True, "missing": []}
    seen = []
    ok = {"status": "ok", "error": "", "shots": [], "report": {"marks": "y; ", "draws": 100, "room": "r"}}
    pt.test_once = lambda name, gml, seconds, keys, log=print, cancel=None, modded=True, wall=None: (
        seen.append((gml, modded)), dict(ok))[1]
    import shutil
    shutil.rmtree(p / "work" / "regress", ignore_errors=True)      # no saved playthroughs from the other tests
    list(coder.playtest("pt", "open the menu", think=False))
    n_asked = len(asked)
    assert n_asked >= 1
    seen.clear()
    evs = list(coder.playtest("pt", "", think=False, rerun=True))
    st = " ".join(str(e["v"]) for e in evs if e["t"] in ("status", "error"))
    assert len(asked) == n_asked and "Running the last test again" in st and "open the menu" in st
    assert seen and seen[-1] == ('global.__ms_marks += "y; ";', True)
    (p / "work" / "playtest" / "scenario.json").unlink()
    evs = list(coder.playtest("pt", "", think=False, rerun=True))
    assert any("no earlier test" in str(e["v"]) for e in evs if e["t"] == "error")
    print("  re-run OK (no rebuild when nothing changed, the same script without a new writing step)")


def test_baseline_and_original(p):
    from studio import config
    # the original's test copy has no mod files; the baseline is cached per scenario
    run = pt.assemble("pt", modded=False)
    assert run.name == "base" and (run / "sub" / "text.txt").read_text() == "original text"
    calls = []

    def once(name, gml, seconds, keys, log=print, cancel=None, modded=True):
        calls.append((gml, modded))
        if gml and "obj_game_over" in gml:
            raise RuntimeError("UndertaleModCli failed (1): obj_game_over doesn't exist")
        return {"status": "ok", "error": "", "shots": [], "report": {"marks": "", "draws": 300, "room": "rm_title"}}
    real = pt.test_once
    pt.test_once = once
    try:
        for f in (p / "work" / "playtest").glob("baseline-*.json"):
            f.unlink()
        r1 = pt.baseline("pt", "if (instance_exists(obj_game_over)) {}", 20, [])
        assert r1["mode"].startswith("start-up only") and calls == [("if (instance_exists(obj_game_over)) {}", False),
                                                                    ("", False)]
        r2 = pt.baseline("pt", "if (instance_exists(obj_game_over)) {}", 20, [])
        assert r2.get("cached") and len(calls) == 2                                  # the original never changes
        assert "frames drawn: 300" in pt.summary(r1)
    finally:
        pt.test_once = real
    # original game backup on upload + restore on a new instance (translations kept, Prepare run)
    pushed, pulled = [], []
    projects.hf_push = lambda name, repo, local, path, log: pushed.append((path, Path(local).read_bytes()[:2]))
    config.HF_SYNC_REPO, config.HF_TOKEN = "me/backup", "tok"
    projects.create("orig")
    q = projects.pdir("orig")
    import zipfile
    up = q / "uploads" / "Game.zip"
    up.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(up, "w") as z:
        z.writestr("Game/data.win", b"DATA")
        z.writestr("Game/Game.exe", b"MZ")
    projects.import_source("orig", up, lambda *_: None)
    for _ in range(100):
        if pushed:
            break
        time.sleep(0.05)
    assert pushed and pushed[0][0] == "originals/orig/orig-original.zip" and pushed[0][1] == b"PK"
    time.sleep(0.2)
    assert projects.settings("orig")["original_backup"]["path"] == "originals/orig/orig-original.zip"
    assert not (q / "work" / "original_upload.zip").exists()                          # cleaned up after the upload
    projects.save_strings("orig", [{"id": "1", "text": "こんにちは", "out": "Hello"}])
    import shutil as _sh
    _sh.rmtree(q / "game")
    (q / "game").mkdir()
    zp = q / "uploads" / "pulled.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("Game/data.win", b"DATA")
    projects.hf_pull = lambda name, repo, path, log: (pulled.append(path), zp)[1]
    prepared = []
    projects.prepare = lambda name, log=print: prepared.append(name)
    ok = projects.restore_original("orig", lambda *_: None, files=["originals/orig/orig-original.zip"])
    assert ok and (q / "game" / "data.win").read_bytes() == b"DATA" and prepared == ["orig"]
    assert projects.load_strings("orig")[0]["out"] == "Hello"                        # translations kept
    assert len(pushed) == 1                                                           # a restore isn't re-uploaded
    assert projects.restore_original("orig", lambda *_: None, files=[]) is False
    print("  baseline/original OK (original-only test copy, cached baseline, start-up fallback; original backed up on "
          "upload, restored with Prepare, translations kept)")


def test_renderers(p):
    import tempfile as _t
    dx = Path(_t.mkdtemp())
    (dx / "x64").mkdir()
    (dx / "x64" / "d3d11.dll").write_bytes(b"MZ")
    os.environ["MODSTUDIO_DXVK"] = str(dx)
    real = (pt.run_game, pt.setup_renderer, pt.available, pt.tools)
    order = []
    pt.setup_renderer = lambda r, log=print: (order.append(r), pt._RENDERER.update(r=r))
    pt.available = lambda r: "no NVIDIA Vulkan driver in this container" if r == "dxvk-gpu" else ""

    def fake_run(name, run, seconds, keys=None, log=print, cancel=None, gamemaker=True, shots_set="shots"):
        draws = shots_set == "probe_wine-vulkan-cpu"
        return {"status": "timeout", "error": "", "shots": ["s.png"], "black": not draws, "report": {}}
    pt.run_game = fake_run
    try:
        pt._renderer_file("pt").unlink(missing_ok=True)
        out = pt.probe("pt", log=lambda *_: None)
        assert out["renderer"] == "wine-vulkan-cpu" and order == ["dxvk-cpu", "wine-vulkan-cpu"]
        assert [x["result"] for x in out["tried"]] == ["black (timeout)", "draws"]
        assert pt.chosen_renderer("pt")["renderer"] == "wine-vulkan-cpu"
        # later tests reuse it without probing again
        order.clear()
        assert pt.use_renderer("pt", log=lambda *_: None) == "wine-vulkan-cpu" and len(order) <= 1
        # nothing draws -> saved as such, NVIDIA skipped with its reason
        pt.run_game = lambda *a, **k: {"status": "timeout", "error": "", "shots": [], "black": True, "report": {}}
        out = pt.probe("pt", log=lambda *_: None)
        assert out["renderer"] is None and "skipped: no NVIDIA" in out["tried"][-1]["result"]
        # env: DXVK DLLs native only for DXVK; software Vulkan ICDs for the Vulkan renderers
        assert "d3d11,dxgi=n,b" not in pt.env("wine-gl-cpu")["WINEDLLOVERRIDES"]
        assert "d3d9,d3d10core,d3d11,dxgi=n,b" in pt.env("dxvk-cpu")["WINEDLLOVERRIDES"]
        assert "d3d9,d3d10core,d3d11,dxgi=b" in pt.env("wine-gl-cpu")["WINEDLLOVERRIDES"]
    finally:
        pt.run_game, pt.setup_renderer, pt.available, pt.tools = real
        pt._renderer_file("pt").unlink(missing_ok=True)
    print("  renderers OK (the original finds one that draws, saved and reused, missing pieces skipped)")


if __name__ == "__main__":
    p = setup()
    print("build/inject"); run = test_assemble_and_inject(p)
    print("run"); test_run_game(p, run)
    print("loop"); test_loop()
    print("baseline crash logic"); test_baseline_crash_logic()
    print("slow/frozen"); test_slow_and_frozen()
    print("chat cloud test"); test_chat_cloudtest()
    print("re-run"); test_rerun_and_build_cache(p)
    print("baseline/original"); test_baseline_and_original(p)
    print("renderers"); test_renderers(p)
    print("ALL PLAYTEST TESTS PASSED")
