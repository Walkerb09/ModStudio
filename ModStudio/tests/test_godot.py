"""Godot game builder tests. The unit parts always run; the engine parts run the real Godot binary when it is
installed (MODSTUDIO_TOOLS/godot, e.g. after `python3 -m studio.godot install`). Run: python3 tests/test_godot.py"""
import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
os.environ.setdefault("MODSTUDIO_TOOLS", str(TMP / "tools"))
sys.path.insert(0, str(ROOT))
from studio import adapters, coder, godot, llm, projects, validate  # noqa: E402

SCRIPT, SEEN = [], []


def fake_stream(msgs, think=True, **kw):
    SEEN.append(msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else msgs[-1]["content"][0]["text"])
    for ev in (SCRIPT.pop(0) if SCRIPT else [("text", "Done.")]):
        yield ev


llm.chat_stream = fake_stream

Q = lambda *_: None  # noqa: E731


def test_units():
    bad = ('extends KinematicBody2D\nonready var s = $S\nexport var speed = 1\nfunc _ready():\n'
           '\t$B.connect("pressed", self, "_p")\n\tyield(get_tree(), "idle_frame")\n\tif a.empty(): pass\n')
    probs = godot.gd3_problems("x.gd", bad)
    for word in ("KinematicBody2D", "@onready", "@export", "connect(", "await", "is_empty"):
        assert any(word in p for p in probs), (word, probs)
    assert not godot.gd3_problems("x.gd", "# onready var in a comment\nextends Node\n@onready var s := $S\n")
    for f in (godot.SKELETONS["battle"]["dir"] / "scripts").glob("*.gd"):
        assert not godot.gd3_problems(f.name, f.read_text()), f
    out = ("Godot Engine v4.7.2\nMS_TEST: DATA_OK battles=2\nSCRIPT ERROR: Parse Error: The \"onready\" keyword was "
           "removed in Godot 4.\n          at: GDScript::reload (res://scripts/oops.gd:2)\nERROR: Failed to load "
           "\"x\".\n   at: load (modules/gdscript/gdscript_resource_format.cpp:46)\nWARNING: careful\n"
           "MS_TEST: FAIL boom\n")
    probs, warns, marks = godot.parse(out)
    assert probs[0].startswith("Parse Error") and "oops.gd" in probs[0] and "line 2" in probs[0], probs
    assert "modules/" not in probs[1] and warns == ["careful"] and marks == ["DATA_OK battles=2", "FAIL boom"]
    assert "godot" in adapters.ADAPTERS and adapters.ADAPTERS["godot"].detect(TMP) == 0
    assert "Godot 4" in coder.ENGINE["godot"] and "GODOTCHECK" in coder.TOOL_RX.pattern
    st = godot.status()
    assert st["kinds"][0]["kind"] == "battle" and "ready" in st
    print("  units OK (Godot 3 habits, output parsing, adapter, coder prompt)")


def test_engine():
    if not godot.available():
        print("  SKIPPED: Godot isn't installed in", godot.home())
        return
    n = godot.new_game("Quest", "battle", "My Quest")
    p = projects.pdir(n)
    assert projects.settings(n)["engine"] == "godot" and '"My Quest"' in (p / "game/project.godot").read_text()
    r = godot.check(n, Q)
    assert r["ok"] and r["done"] and any(m.startswith("VICTORY cave") for m in r["markers"]), r
    # a script with a Godot 4 error is reported at its own file and line, and the auto-test doesn't run
    oops = p / "mod/files/scripts/oops.gd"
    oops.parent.mkdir(parents=True, exist_ok=True)
    oops.write_text("extends Node\nfunc _ready() -> void:\n\tvar x := undefined_thing\n")
    probs = validate.check_changes(n, [{"path": "mod/files/scripts/oops.gd", "ok": True, "kind": "file"}])
    assert any("mod/files/scripts/oops.gd line 3" in x for x in probs), probs
    oops.unlink()
    # a game that waits for input during the auto-test is stopped quickly, not after minutes
    b = (p / "game/scripts/battle.gd").read_text().replace("if Game.autotest:\n\t\tvar pick", "if false:\n\t\tvar pick")
    (p / "mod/files/scripts/battle.gd").write_text(b)
    t = time.time()
    r = godot.check(n, Q)
    assert not r["ok"] and time.time() - t < 60 and any("stopped" in x for x in r["problems"]), r["problems"]
    (p / "mod/files/scripts/battle.gd").unlink()
    # JSON data changes go through patches and reach the game
    projects.add_patch(n, "data/battle.json", [{"op": "replace", "path": "/battles/forest/enemies/0/name",
                                                "value": "Dire Wolf"}])
    r = godot.check(n, Q)
    assert r["ok"] and "Dire Wolf" in r["output"]
    assert json.loads((godot.src_dir(n) / "data/battle.json").read_text())["battles"]["forest"]["enemies"][0][
        "name"] == "Dire Wolf"
    # exports: web (served to the Play box) and the Godot project
    e = godot.export(n, ("web", "project"), Q)
    assert e["web"] and godot.web_ready(n) and godot.web_file(n, "index.html").exists()
    assert godot.web_file(n, "index.wasm").stat().st_size > 1_000_000
    try:
        godot.web_file(n, "../../../project.json")
        raise AssertionError("path escape allowed")
    except FileNotFoundError:
        pass
    pz = [f for f in e["files"] if "godot-project" in f][0]
    with zipfile.ZipFile(p / "exports" / pz) as z:
        names = z.namelist()
    assert any(x.endswith("/project.godot") for x in names) and not any("/.godot/" in x for x in names)
    print("  engine OK (new game, auto-test, errors with file+line, stuck test stopped, JSON patch, exports)")


def test_ai_loop():
    """Qwen adds a boss battle but writes a Godot 3 line; the check sends it back, the fix passes the auto-test."""
    if not godot.available():
        print("  SKIPPED: Godot isn't installed")
        return
    n = godot.new_game("Loop", "battle", "Loop")
    boss = {"name": "Dragon Lair", "intro": "A dragon!", "background": "", "bg_color": "#401010",
            "enemies": [{"id": "dragon", "name": "Dragon", "hp": 90, "atk": 15, "def": 6, "spd": 8,
                         "color": "#c0392b", "skills": ["attack", "fire_breath"]}],
            "victory": {"text": "The dragon falls!", "next": ""}, "defeat": {"text": "Burnt...", "next": ""}}
    ops = [{"op": "add", "path": "/skills/fire_breath", "value": {"name": "Fire Breath", "kind": "damage",
                                                                   "power": 1.2, "mp": 0, "target": "all_enemies"}},
           {"op": "add", "path": "/battles/lair", "value": boss},
           {"op": "replace", "path": "/battles/cave/victory/next", "value": "lair"}]
    first = ("Adding the dragon.\n<<<PATCH mod/files/data/battle.json\n" + json.dumps(ops) + "\n>>>END\n"
             "<<<FILE mod/files/scripts/dragon_fx.gd\nextends Node\nonready var heat = 3\n>>>END\nSTEP DONE")
    fix = "Fixed.\n<<<FILE mod/files/scripts/dragon_fx.gd !replace\nextends Node\n@onready var heat := 3\n>>>END"
    SCRIPT[:] = [[("text", first)], [("text", fix)], [("text", "All good.")]]
    checks = [ev["v"] for ev in coder.turn(n, "Add a dragon boss after the cave") if ev["t"] == "check"]
    assert checks and any("@onready" in x for x in checks[0]), checks
    assert any("@onready" in m for m in SEEN[1:]), "the problem wasn't sent back to the model"
    assert checks[-1] == [], checks
    r = godot.last_check(n)
    assert r["ok"] and any(m.startswith("VICTORY lair") for m in r["markers"]), r["markers"]
    print("  AI loop OK (Godot 3 line caught and sent back, the fix passes, the new boss battle is won)")


if __name__ == "__main__":
    print("units"); test_units()
    print("engine"); test_engine()
    print("ai loop"); test_ai_loop()
    print("ALL GODOT TESTS PASSED")
