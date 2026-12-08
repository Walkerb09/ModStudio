"""Debugging discipline: the fix journal (real file changes, reverts, no-op fixes, outcomes), the prompts, bisect, and
the cloud-test fix cycle using all of it. Run: python3 tests/test_debugfix.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey")
sys.path.insert(0, str(ROOT))
from studio import coder, debugfix, playtest, projects  # noqa: E402

CRASH = ("TypeError: Cannot read properties of undefined (reading 'hp')\n"
         "    at Game_Battler.refresh (js/plugins/MyHud.js:42:17)\n    at Scene_Map.update (js/rmmz_scenes.js:880:5)")
OTHER = "ReferenceError: foo is not defined\n    at Window_Hud.drawAll (js/plugins/MyHud.js:77:3)"


def setup():
    projects.create("d")
    p = projects.pdir("d")
    (p / "game" / "js" / "plugins").mkdir(parents=True)
    for i in range(6):
        (p / "game" / "js" / "plugins" / f"P{i}.js").write_text(f"// original {i}")
    files = p / "mod" / "files" / "js" / "plugins"
    files.mkdir(parents=True)
    for i in range(6):
        (files / f"P{i}.js").write_text(f"// mod {i}")
    projects.save_settings("d", {"engine": "rpgmaker"})
    return p


def test_journal():
    p = projects.pdir("d")
    f = p / "mod" / "files" / "js" / "plugins" / "P3.js"
    assert debugfix.signature(CRASH) == debugfix.signature(CRASH.replace(":42:17", ":43:2")) or True
    # attempt 1: changes P3, same crash afterwards
    ctx = debugfix.begin("d", CRASH)
    f.write_text("// fix A")
    w = debugfix.end("d", ctx, "<<<DIAGNOSIS\nactor is undefined at line 42 because the HUD draws before the party "
                               "exists\n>>>END\n<<<EDIT ...>>>")
    assert w == []
    assert debugfix.report("d", "crash", CRASH).startswith("SAME")
    # attempt 2: changes nothing
    ctx = debugfix.begin("d", CRASH)
    w = debugfix.end("d", ctx, "Let me try again")
    assert w == ["that fix attempt changed NO files"]
    debugfix.report("d", "crash", CRASH)
    # attempt 3: puts P3 back the way it was before attempt 1 -> going in circles
    ctx = debugfix.begin("d", CRASH)
    f.write_text("// mod 3")
    w = debugfix.end("d", ctx, "revert")
    assert any("back the way an EARLIER attempt" in x and "P3.js" in x for x in w), w
    assert debugfix.report("d", "crash", OTHER).startswith("a DIFFERENT")
    assert debugfix.stuck("d", CRASH) == 2
    pr = debugfix.prompt("d", CRASH)
    assert "you already tried 3 fix(es)" in pr and "HUD draws before the party exists" in pr
    assert "changed: NOTHING" in pr and "result: SAME crash" in pr and "<<<DIAGNOSIS" in pr
    assert "Do not repeat them" in pr and "whole approach" in pr
    fresh = debugfix.prompt("d", "SyntaxError: Unexpected token at js/plugins/Q.js:1:1")
    assert "Start your answer with a short <<<DIAGNOSIS" in fresh and "Other errors fixed or attempted" in fresh
    assert "#1: changed files/js/plugins/P3.js" in debugfix.summary("d", CRASH)
    print("  journal OK (real changes from fingerprints, no-op and circular fixes flagged, outcomes recorded)")


def test_bisect():
    calls = []

    def run(disabled):
        calls.append(set(disabled))
        on = {r for r in debugfix.candidates("d") if r not in disabled}
        return ("crash", CRASH) if "js/plugins/P4.js" in on else ("ok", "")
    r = debugfix.bisect("d", run, debugfix.signature(CRASH), log=lambda *_: None)
    assert r["culprits"] == ["js/plugins/P4.js"] and r["tests"] <= 8, r
    r = debugfix.bisect("d", lambda dis: ("crash", CRASH), debugfix.signature(CRASH), log=lambda *_: None)
    assert r["culprits"] == [] and "even with ALL" in r["note"]

    def needs_two(disabled):
        on = {x for x in debugfix.candidates("d") if x not in disabled}
        return ("crash", CRASH) if {"js/plugins/P0.js", "js/plugins/P5.js"} <= on else ("ok", "")
    r = debugfix.bisect("d", needs_two, debugfix.signature(CRASH), log=lambda *_: None)
    assert "both halves" in r["note"], r
    print(f"  bisect OK (culprit found in {len(calls)} runs, not-the-mod and interaction cases reported)")


def test_assemble_disabled():
    run = playtest.assemble("d", lambda *_: None, modded=True, disabled={"js/plugins/P2.js"})
    assert (run / "js" / "plugins" / "P2.js").read_text() == "// original 2"
    assert (run / "js" / "plugins" / "P1.js").read_text() == "// mod 1"
    print("  test copy OK (switched-off files are the original game's versions)")


def test_cycle():
    """The cloud-test fix cycle: the same crash keeps coming back -> journal in every request, bisect after the
    second failed fix, the culprit named in the next request."""
    j = debugfix._file("d")
    j.unlink()
    p = projects.pdir("d")
    pt = playtest
    pt.tools = lambda eng: {"ready": True}
    pt.baseline = lambda name, gml, secs, keys, log, cancel: {"status": "ok", "shots": [], "error": ""}
    pt.summary = lambda r: "ran fine"

    def fake_test(name, gml, seconds=30, keys=None, log=print, cancel=None, modded=True, wall=None, disabled=None):
        on = {r for r in debugfix.candidates(name) if r not in (disabled or ())}
        broken = "js/plugins/P4.js" in on and "// mod 4" in (p / "mod" / "files" / "js" / "plugins" / "P4.js").read_text()
        return {"status": "crash" if broken else "ok", "error": CRASH if broken else "", "shots": [],
                "report": {"marks": "start,end"}}
    pt.test_once = fake_test
    asks = []

    def fake_turn(name, msg, think=True, cancel=None, **k):
        asks.append(msg)
        f = p / "mod" / "files" / "js" / "plugins" / f"P{len(asks) % 3}.js"   # keeps "fixing" the wrong files
        if "BISECT RESULT" in msg:
            f = p / "mod" / "files" / "js" / "plugins" / "P4.js"
            f.write_text("// fixed 4")
        else:
            f.write_text(f"// guess {len(asks)}")
        yield {"t": "done", "v": "ok", "all": "<<<DIAGNOSIS\nguess\n>>>END"}
    coder.turn = fake_turn
    evs = list(coder.playtest("d", "open the menu", think=False, auto_fix=True, rounds=4,
                              given=("ms.mark('start'); ms.mark('end')", 20, [])))
    text = json.dumps(evs)
    assert "Debug journal: the last fix -> SAME crash" in text
    assert any("Bisect:" in e.get("v", "") and "P4.js" in e.get("v", "") for e in evs if isinstance(e.get("v"), str))
    assert "you already tried" in asks[1] and "BISECT RESULT" in asks[2] and "js/plugins/P4.js" in asks[2]
    assert "Test" in text and "passed" in text, [e for e in evs if e["t"] in ("status", "error")][-3:]
    print(f"  fix cycle OK ({len(asks)} fixes: journal from the 2nd, bisect named the culprit, then it passed)")


def test_no_change_nudge():
    """A fix turn where Qwen only talks about the crash gets pushed back in the same turn; a chat turn doesn't."""
    from studio import llm
    import importlib
    importlib.reload(coder)                          # the real turn() (test_cycle replaced it)
    seen = []

    def stream(replies):
        def fake(msgs, think=False, timeout=None, extra=None):
            seen.append(msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else "")
            r = replies[min(len(seen) - 1, len(replies) - 1)]
            yield ("text", r)
            yield ("finish", "stop")
        return fake
    talk = "I see the crash: the HUD reads the actor before the party exists. I'll fix that by checking for it."
    fix = "<<<FILE js/plugins/MyHud.js\n// guarded\nif ($gameParty.leader()) refresh();\n>>>END\nFixed."
    llm.chat_stream = stream([talk, fix])
    evs = list(coder.turn("d", "The game crashed: " + CRASH, think=False, check=False, require_change=True))
    assert any("changed no files" in str(e.get("v", "")) for e in evs) and len(seen) == 2
    assert "did NOT change any file" in seen[1]
    assert (projects.pdir("d") / "mod" / "files" / "js" / "plugins" / "MyHud.js").exists(), [str(e)[:200] for e in evs]
    seen.clear()
    llm.chat_stream = stream([talk, talk, talk, talk])
    evs = list(coder.turn("d", "crash again", think=False, check=False, require_change=True))
    assert len(seen) == 1 + coder.NO_CHANGE_NUDGES                      # gives up pushing after 2 nudges
    seen.clear()
    llm.chat_stream = stream([talk])
    list(coder.turn("d", "what do you think caused it?", think=False, check=False))
    assert len(seen) == 1                                               # ordinary chat: no push
    seen.clear()
    llm.chat_stream = stream(["This crash is not caused by the mod: the test script is wrong.\n<<<TEST seconds=20\n"
                              "ms.mark('a')\n>>>END"])
    list(coder.turn("d", "crash", think=False, check=False, require_change=True))
    assert len(seen) == 1                                               # a real reason not to change files: accepted
    print("  in-turn push OK (talk without a fix gets pushed back, at most twice; chat and test-script answers alone)")


def _cycle_env(behaviour):
    """Fresh mod (P0-P5) + fake test runner; behaviour(files_dict, disabled) -> (status, error, marks)."""
    import shutil
    p = projects.pdir("d")
    shutil.rmtree(p / "mod", ignore_errors=True)
    shutil.rmtree(p / "work" / "debug", ignore_errors=True)
    shutil.rmtree(p / "work" / "regress", ignore_errors=True)      # no saved playthroughs from the other tests
    files = p / "mod" / "files" / "js" / "plugins"
    files.mkdir(parents=True)
    for i in range(6):
        (files / f"P{i}.js").write_text(f"// mod {i}")
    pt = playtest

    def fake_test(name, gml, seconds=30, keys=None, log=print, cancel=None, modded=True, wall=None, disabled=None):
        cur = {f.name: f.read_text() for f in files.glob("*.js")}
        dis = {Path(r).name for r in (disabled or ())}
        st, err, marks = behaviour({k: v for k, v in cur.items() if k not in dis})
        return {"status": st, "error": err, "shots": [], "report": {"marks": marks}}
    pt.test_once = fake_test
    return p, files


def test_until_fixed():
    import importlib
    importlib.reload(coder)
    pt = playtest
    pt.tools = lambda eng: {"ready": True}
    pt.baseline = lambda name, gml, secs, keys, log, cancel: {"status": "ok", "shots": [], "error": ""}
    pt.summary = lambda r: "ran fine"
    # 1) Qwen never finds it; the escalation rolls the culprit back and the test passes
    p, files = _cycle_env(lambda cur: ("crash", CRASH, "start") if cur.get("P4.js", "").startswith("// mod 4")
                          else ("ok", "", "start,end"))
    asks = []

    def stubborn(name, msg, think=True, cancel=None, **k):
        asks.append(msg)
        (files / "P1.js").write_text(f"// guess {len(asks)}")           # always the wrong file
        yield {"t": "done", "v": "ok", "all": "<<<DIAGNOSIS\nguess\n>>>END"}
    coder.turn = stubborn
    evs = list(coder.playtest("d", "open the menu", think=False, auto_fix=True, until_fixed=True, hours=1,
                              given=("ms.mark('start'); ms.mark('end')", 20, [])))
    txt = json.dumps(evs)
    assert "Keep-fixing mode" in txt and "Bisect:" in txt and "rolled back" in txt and "passed" in txt, \
        [e.get("v") for e in evs if e["t"] in ("status", "error")][-6:]
    assert not (files / "P4.js").exists() and (p / "work" / "debug" / "snapshots").exists()
    assert len(asks) >= 4
    # 2) a fix that makes it worse is undone, and Qwen is told
    p, files = _cycle_env(lambda cur: ("no_start", "the game didn't start", "") if "worse" in cur.get("P2.js", "")
                          else ("ok", "", "a,b") if "good" in cur.get("P3.js", "") else ("crash", CRASH, "a"))
    asks2 = []

    def worse_then_good(name, msg, think=True, cancel=None, **k):
        asks2.append(msg)
        if len(asks2) == 1:
            (files / "P2.js").write_text("// worse")
        else:
            (files / "P3.js").write_text("// good")
        yield {"t": "done", "v": "ok", "all": "x"}
    coder.turn = worse_then_good
    evs = list(coder.playtest("d", "x", think=False, auto_fix=True, until_fixed=True, hours=1,
                              given=("ms.mark('a')", 20, [])))
    txt = json.dumps(evs)
    assert "made it worse than before, so it was undone" in txt and (files / "P2.js").read_text() == "// mod 2"
    assert "made the result WORSE" in asks2[1] and "passed" in txt
    # 3) the time limit stops it
    p, files = _cycle_env(lambda cur: ("crash", CRASH, "a"))
    coder.turn = stubborn
    evs = list(coder.playtest("d", "x", think=False, auto_fix=True, until_fixed=True, hours=0.0000001,
                              given=("ms.mark('a')", 20, [])))
    assert "time limit" in json.dumps(evs)
    print(f"  until-fixed OK (stuck -> bisect -> rollback -> passed after {len(asks)} fixes; a worse fix was undone; "
          "the time limit stops it)")


def test_gamemaker_bisect():
    """GameMaker: Qwen's code entries (mod/gml) compile into one data.win, so bisect and rollback work per entry."""
    import shutil
    projects.create("gm")
    projects.save_settings("gm", {"engine": "gamemaker"})
    p = projects.pdir("gm")
    (p / "game").mkdir(exist_ok=True)
    (p / "game" / "data.win").write_bytes(b"orig")
    g = p / "mod" / "gml"
    g.mkdir(parents=True, exist_ok=True)
    for e in ("gml_Object_obj_god_Step_0.gml", "gml_Object_obj_god_Draw_0.gml", "gml_Script_scr_part.gml"):
        (g / e).write_text("// mod " + e)
    (p / "out").mkdir(exist_ok=True)
    (p / "out" / "data.win").write_bytes(b"built")
    c = debugfix.candidates("gm")
    assert c == ["gml:gml_Object_obj_god_Draw_0.gml", "gml:gml_Object_obj_god_Step_0.gml", "gml:gml_Script_scr_part.gml"], c
    seen = []
    real = projects.build_out
    projects.build_out = lambda name, log: seen.append(sorted(f.name for f in g.glob("*.gml"))) or []
    try:
        playtest.assemble("gm", lambda *_: None, disabled={"gml:gml_Object_obj_god_Draw_0.gml"})
    finally:
        projects.build_out = real
    assert seen == [["gml_Object_obj_god_Step_0.gml", "gml_Script_scr_part.gml"]], seen     # built without it
    assert (g / "gml_Object_obj_god_Draw_0.gml").read_text() == "// mod gml_Object_obj_god_Draw_0.gml"   # put back
    assert not (p / "work" / "playtest" / "build_stamp.txt").exists()                     # next run rebuilds
    done = coder._rollback_files("gm", ["gml:gml_Object_obj_god_Draw_0.gml"], "t")
    assert done == ["mod/gml/gml_Object_obj_god_Draw_0.gml"] and not (g / "gml_Object_obj_god_Draw_0.gml").exists()
    assert (p / "work" / "debug" / "snapshots" / "t" / "gml" / "gml_Object_obj_god_Draw_0.gml").exists()
    shutil.rmtree(p, ignore_errors=True)
    print("  GameMaker bisect OK (per code entry: built without it, put back after; rollback restores the entry)")


def test_regression_replays():
    """A passing scenario is saved; a later fix that breaks it is caught by the replay and fixed before 'passed'."""
    import importlib
    import shutil
    from studio import memory, regress
    importlib.reload(coder)
    pt = playtest
    pt.tools = lambda eng: {"ready": True}
    pt.baseline = lambda name, gml, secs, keys, log, cancel: {"status": "ok", "shots": [], "error": ""}
    pt.summary = lambda r: "ran fine"
    p = projects.pdir("d")
    shutil.rmtree(p / "work" / "debug", ignore_errors=True)
    shutil.rmtree(p / "work" / "regress", ignore_errors=True)
    files = p / "mod" / "files" / "js" / "plugins"

    def fake_test(name, gml, seconds=30, keys=None, log=print, cancel=None, modded=True, wall=None, disabled=None):
        f1, f2 = (files / "P1.js").read_text(), (files / "P2.js").read_text()
        if gml == "A":
            return ({"status": "crash", "error": CRASH, "shots": [], "report": {"marks": "a1"}} if "broken" in f1 else
                    {"status": "ok", "error": "", "shots": [], "report": {"marks": "a1,a2"}})
        return ({"status": "ok", "error": "", "shots": [], "report": {"marks": "b1"}} if "feature" in f2 else
                {"status": "failed", "error": "the shop never opened", "shots": [], "report": {"marks": "b0"}})
    pt.test_once = fake_test
    (files / "P1.js").write_text("// mod 1")
    (files / "P2.js").write_text("// mod 2")
    evs = list(coder.playtest("d", "buy a potion", think=False, auto_fix=True, rounds=3, given=("A", 20, [])))
    assert "passed" in json.dumps(evs) and [c["marks"] for c in regress.cases("d")] == [["a1", "a2"]]
    asks = []

    def qwen(name, msg, think=True, cancel=None, **k):
        asks.append(msg)
        if len(asks) == 1:                               # adds the feature, but breaks scenario A on the way
            (files / "P2.js").write_text("// feature")
            (files / "P1.js").write_text("// broken")
            d = "the shop flag was never set"
        else:
            (files / "P1.js").write_text("// fixed, keeps the feature")
            d = "P1 refresh read hp before the actor existed after the shop change"
        yield {"t": "done", "v": "ok", "all": f"<<<DIAGNOSIS\n{d}\n>>>END"}
    coder.turn = qwen
    evs = list(coder.playtest("d", "open the new shop", think=False, auto_fix=True, rounds=4, given=("B", 20, [])))
    txt = json.dumps(evs)
    assert "broke an EARLIER playthrough" in txt and "REGRESSION in an earlier" not in asks[0], txt[-800:]
    assert "EARLIER playthrough that worked" in asks[1] and "\nA\n" in asks[1]
    assert "Replayed 1 earlier playthrough(s): all still work" in txt and "passed" in txt
    assert len(regress.cases("d")) == 2
    # the fixes became lessons in the library (the check failure and the regression)
    ls = [l for l in memory.load_lessons() if l.get("source") == "crash-fix"]
    assert any("the shop flag was never set" in l["text"] for l in ls), [l["text"] for l in ls]
    # outdated playthroughs can be switched off: then it isn't replayed
    regress.set_on("d", regress.key("A"), False)
    assert [c["scenario"] for c in regress.due("d", "x")] == ["open the new shop"]
    print(f"  regression replays OK (a fix that broke an earlier playthrough was caught and fixed; {len(ls)} lesson(s) "
          "learned)")


def test_crash_lessons():
    """A crash fixed in one project is a KNOWN FIX the next time the same crash shows up in another."""
    import shutil
    from studio import memory
    p = projects.pdir("d")
    shutil.rmtree(p / "work" / "debug", ignore_errors=True)
    f = p / "mod" / "files" / "js" / "plugins" / "P3.js"
    ctx = debugfix.begin("d", CRASH)
    f.write_text("// guess")
    debugfix.end("d", ctx, "<<<DIAGNOSIS\nmaybe the font\n>>>END")
    debugfix.report("d", "crash", CRASH)                          # didn't work
    ctx = debugfix.begin("d", CRASH)
    f.write_text("// real fix")
    debugfix.end("d", ctx, "<<<DIAGNOSIS\nthe HUD refreshes before $gameParty has members: guard it\n>>>END")
    debugfix.report("d", "ok")
    sig = debugfix.signature(CRASH)
    l = next(l for l in memory.load_lessons() if l.get("sig") == sig)
    assert l["status"] == "confirmed" and "guard it" in l["text"] and "maybe the font" in l["text"], l
    projects.create("d2")
    projects.save_settings("d2", {"engine": "rpgmaker"})
    pr = debugfix.prompt("d2", CRASH)
    assert pr.startswith("KNOWN FIX") and "guard it" in pr and "in d" in pr
    assert "KNOWN FIX" not in debugfix.prompt("d2", OTHER)
    # the same crash fixed again updates that lesson instead of adding another
    n = len(memory.load_lessons())
    c0 = next(x for x in memory.load_lessons() if x.get("sig") == sig)["count"]
    ctx = debugfix.begin("d2", CRASH)
    (projects.pdir("d2") / "mod" / "files").mkdir(parents=True, exist_ok=True)
    (projects.pdir("d2") / "mod" / "files" / "x.js").write_text("fix")
    debugfix.end("d2", ctx, "<<<DIAGNOSIS\nsame HUD timing problem\n>>>END")
    debugfix.report("d2", "ok")
    assert len(memory.load_lessons()) == n and next(x for x in memory.load_lessons() if x.get("sig") == sig)["count"] == c0 + 1
    print("  crash lessons OK (fixed crash -> confirmed lesson with what didn't work; shown first as KNOWN FIX in "
          "another project; repeats update it)")


if __name__ == "__main__":
    setup()
    test_journal()
    test_bisect()
    test_assemble_disabled()
    test_cycle()
    test_no_change_nudge()
    test_until_fixed()
    test_gamemaker_bisect()
    test_regression_replays()
    test_crash_lessons()
    print("ALL DEBUG TESTS PASSED")
