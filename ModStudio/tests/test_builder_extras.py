"""Builder extras: whole-file rewrites that drop code are refused, the visual check after a pass, the end-of-run report,
and undo per plan step. Run: python3 tests/test_builder_extras.py"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey")
sys.path.insert(0, str(ROOT))
from studio import coder, llm, playtest, projects, vischeck  # noqa: E402

LONG = "\n".join(["/*: plugin */", "(() => {"] +
                 [f"  Game_Hud.prototype.part{i} = function() {{ return {i}; }};" for i in range(45)] +
                 ["  function helper() { return 1; }", "})();"])


def setup():
    projects.create("x")
    projects.save_settings("x", {"engine": "rpgmaker"})
    p = projects.pdir("x")
    (p / "game" / "js" / "plugins").mkdir(parents=True)
    (p / "game" / "js" / "plugins" / "Hud.js").write_text(LONG)
    return p


def test_rewrite_guard():
    p = projects.pdir("x")
    # a "rewrite" from memory that loses most of the plugin: refused, nothing written
    short = "\n".join(LONG.splitlines()[:12]) + "\n})();"
    ch = coder.apply_blocks("x", f"<<<FILE mod/files/js/plugins/Hud.js\n{short}\n>>>END")
    assert not ch[0]["ok"] and "NOT written" in ch[0]["error"] and "EDIT" in ch[0]["error"], ch
    assert not (p / "mod" / "files" / "js" / "plugins" / "Hud.js").exists()
    # same file with one line changed: fine
    ok = LONG.replace("return 7;", "return 70;")
    ch = coder.apply_blocks("x", f"<<<FILE mod/files/js/plugins/Hud.js\n{ok}\n>>>END")
    assert ch[0]["ok"], ch
    # dropping a single function is refused too
    bad = ok.replace("  function helper() { return 1; }\n", "")
    ch = coder.apply_blocks("x", f"<<<FILE mod/files/js/plugins/Hud.js\n{bad}\n>>>END")
    assert not ch[0]["ok"] and "helper" in ch[0]["error"]
    # ...unless it's said on purpose
    ch = coder.apply_blocks("x", f"<<<FILE mod/files/js/plugins/Hud.js !replace\n{short}\n>>>END")
    assert ch[0]["ok"] and (p / "mod" / "files" / "js" / "plugins" / "Hud.js").read_text().count("\n") < 20
    # new files and short files are never blocked
    ch = coder.apply_blocks("x", "<<<FILE mod/files/js/plugins/New.js\n// new\n>>>END\n"
                                 "<<<FILE mod/files/data/notes.txt\nhello\n>>>END")
    assert all(c["ok"] for c in ch), ch
    print("  rewrite guard OK (rewrites that drop code are refused with the reason; small changes, new files and "
          "'!replace' go through)")


def _png(path, color):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path)


def _fake_env(files_ok):
    pt = playtest
    pt.tools = lambda eng: {"ready": True}
    pt.summary = lambda r: "ran fine"
    pdir = projects.pdir("x") / "work" / "playtest"

    def base(name, gml, secs, keys, log, cancel):
        _png(pdir / "shots_base" / "b1.png", (200, 0, 0))
        return {"status": "ok", "shots": ["b1.png"], "error": ""}

    def test(name, gml, seconds=30, keys=None, log=print, cancel=None, modded=True, wall=None, disabled=None):
        _png(pdir / "shots" / "s1.png", (0, 0, 200))
        return {"status": "ok", "error": "", "shots": ["s1.png"], "report": {"marks": "a,b"}}
    pt.baseline, pt.test_once = base, test


def test_visual_check_and_report():
    import shutil
    from studio import memory
    p = projects.pdir("x")
    shutil.rmtree(p / "work" / "regress", ignore_errors=True)
    _fake_env(True)
    coder.save_chat("x", [{"role": "user", "content": "remove the title screen picture from the battle background"}])
    looked = []

    def vision(msgs, **k):
        content = msgs[0]["content"]
        looked.append(sum(1 for c in content if c.get("type") == "image_url"))
        fixed = "fixed" in (p / "mod" / "files" / "js" / "plugins" / "Bg.js").read_text() \
            if (p / "mod" / "files" / "js" / "plugins" / "Bg.js").exists() else False
        return json.dumps({"visual": True, "visible": fixed,
                           "why": "the battle background is plain now" if fixed else
                           "the title art is still drawn behind the battle, same as the original"})
    real_chat = llm.chat
    llm.chat = vision
    asks = []

    def qwen(name, msg, think=True, cancel=None, **k):
        asks.append(msg)
        (p / "mod" / "files" / "js" / "plugins").mkdir(parents=True, exist_ok=True)
        (p / "mod" / "files" / "js" / "plugins" / "Bg.js").write_text("// fixed: no title layer in battle")
        yield {"t": "done", "v": "ok", "all": "<<<DIAGNOSIS\nScene_Battle kept the title sprite layer\n>>>END"}
    coder.turn = qwen
    try:
        evs = list(coder.playtest("x", "start a battle", think=False, auto_fix=True, rounds=3,
                                  given=("ms.mark('a'); ms.mark('b')", 20, [])))
    finally:
        llm.chat = real_chat
    txt = json.dumps(evs, ensure_ascii=False)
    assert "doesn't show in the screenshots" in txt and "the change shows on screen" in txt, txt[-1500:]
    assert looked and looked[0] == 2                                  # original + modded screenshot
    assert "title art is still drawn" in asks[0] and "remove the title screen" in asks[0]
    rep = next(e["v"] for e in evs if e["t"] == "report")
    assert rep["passed"] and rep["fixes"] == 1 and rep["tests"] == 2, rep
    assert "mod/files/js/plugins/Bg.js" in [("mod/" + c) for c in rep["changed"]] or \
        any(c.endswith("Bg.js") for c in rep["changed"]), rep["changed"]
    assert rep["visual"].startswith("👁") and rep["shots"] == ["s1.png"]
    assert (p / "work" / "playtest" / "report_shots" / "s1.png").exists()
    saved = json.loads((p / "work" / "playtest" / "last_report.json").read_text())
    assert saved["passed"] and saved["scenario"] == "start a battle"
    assert sum(1 for e in evs if e["t"] == "done") == 1 and evs[-1]["t"] == "done"
    # not visual at all ("make enemies hit harder"): no fix round
    coder.save_chat("x", [{"role": "user", "content": "make enemies hit harder"}])
    llm.chat = lambda msgs, **k: json.dumps({"visual": False, "visible": False, "why": "damage isn't shown"})
    try:
        evs = list(coder.playtest("x", "fight", think=False, auto_fix=True, rounds=3, given=("ms.mark('a')", 20, [])))
    finally:
        llm.chat = real_chat
    r2 = next(e["v"] for e in evs if e["t"] == "report")
    assert r2["passed"] and r2["fixes"] == 0, r2
    print("  visual check OK (runs-but-not-visible went back to Qwen with what the screenshots show, then passed; "
          "non-visual requests skip it); report OK (result, fixes, files, screenshots kept)")


def test_step_undo():
    import shutil
    p = projects.pdir("x")
    shutil.rmtree(p / "mod", ignore_errors=True)
    (p / "mod" / "files").mkdir(parents=True)
    (p / "mod" / "files" / "a.txt").write_text("v0")
    plan = {"id": "pl1", "goal": "g", "steps": [{"title": f"S{i}", "status": "todo"} for i in range(4)]}
    coder.save_plan("x", plan)
    for i, content in enumerate(["v1", "v2", "v3"]):           # build steps 1-3, each changes the file
        sid = coder.step_snapshot("x")
        coder._set_step("x", "pl1", f"S{i}", i, status="done", snap=sid, snap_t=time.time())
        (p / "mod" / "files" / "a.txt").write_text(content)
        (p / "mod" / "files" / f"step{i}.txt").write_text("x")
        time.sleep(0.01)
    r = coder.undo_step("x", 1)                                # undo step 2 (and 3, built on top of it)
    assert r["undone"] == [2, 3], r
    assert (p / "mod" / "files" / "a.txt").read_text() == "v1"
    assert (p / "mod" / "files" / "step0.txt").exists() and not (p / "mod" / "files" / "step1.txt").exists()
    st = coder.load_plan("x")["steps"]
    assert [s["status"] for s in st] == ["done", "todo", "todo", "todo"] and "snap" not in st[1]
    assert (p / "work" / "steps" / r["saved_current"] / "files" / "a.txt").read_text() == "v3"   # undo is undoable
    try:
        coder.undo_step("x", 3)
        raise AssertionError("a step that never ran has no undo point")
    except ValueError as e:
        assert "no undo point" in str(e)
    print("  step undo OK (files back to before the step, later steps reset too, the current state saved first)")


if __name__ == "__main__":
    setup()
    test_rewrite_guard()
    test_visual_check_and_report()
    test_step_undo()
    print("ALL BUILDER EXTRAS TESTS PASSED")
