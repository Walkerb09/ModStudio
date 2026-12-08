"""Engine docs library + research tests (no network: the manual is a few local pages). Run: python3 tests/test_docs.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import coder, docs, memory, projects  # noqa: E402

PAGES = {
    "GameMaker_Language/GML_Reference/Variable_Functions/variable_struct_get.htm":
        "<html><head><title>x</title></head><body><h1>variable_struct_get</h1><p>With this function you can get the "
        "value of a given variable in a struct. If the variable doesn't exist, the function returns "
        "<b>undefined</b>.</p><h4>Syntax:</h4><p class='code'>variable_struct_get(struct, name);</p>"
        "<div class=\"footer\">Back: index</div></body></html>",
    "GameMaker_Language/GML_Reference/Asset_Management/asset_get_index.htm":
        "<h1>asset_get_index</h1><p>This function gets the unique identifying index for a game asset from its name. "
        "If the asset is not found, the function will return a value of -1.</p>",
    "GameMaker_Language/GML_Overview/Instance_Variables.htm":
        "<h1>Instance Variables</h1><p>Instance variables are created in the Create event; reading one before it is "
        "set gives an error. Event order: Create runs before Step and Draw.</p>",
    "Short.htm": "<h1>Tiny</h1>",
}


def fake_fetch(engine, dst, log):
    root = dst / "Manual" / "contents"
    for rel, body in PAGES.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body, encoding="utf-8")
    return root


def test_download_search():
    docs._fetch = fake_fetch
    n = docs.download("gamemaker", log=lambda *_: None)
    assert n == 3                                                       # the near-empty page is skipped
    st = docs.status("gamemaker")["gamemaker"]
    assert st["downloaded"] and st["pages"] == 3
    hits = docs.search("gamemaker", "variable_struct_get")
    assert hits[0][1]["title"] == "variable_struct_get"                 # exact function name first
    txt = docs.lookup("gamemaker", "variable_struct_get")
    assert "returns undefined" in txt and "Back: index" not in txt and "<b>" not in txt
    assert docs.search("gamemaker", "event order create draw")[0][1]["title"] == "Instance Variables"
    assert "isn't downloaded" in docs.lookup("renpy", "label")
    assert "no manual for unity" in docs.lookup("unity", "x")
    print("  download/search OK (html to text, exact function first, word search, missing manuals explained)")


def test_version_block():
    projects.create("V")
    projects.save_settings("V", {"engine": "gamemaker"})
    p = projects.pdir("V")
    assert "unknown" in docs.gm_version_block(p)
    (p / "work" / "gamemaker").mkdir(parents=True, exist_ok=True)
    f = p / "work" / "gamemaker" / "version.json"
    f.write_text(json.dumps({"major": 1, "minor": 4, "release": 9999, "build": 0, "gms2": False, "gms23": False}))
    old = docs.gm_version_block(p)
    assert "1.4 or older" in old and "NO structs" in old and "CRASHES" in old
    f.write_text(json.dumps({"major": 2022, "minor": 0, "release": 0, "build": 0, "gms2": True, "gms23": True,
                             "v2022": True}))
    new = docs.gm_version_block(p)
    assert "2022.x" in new and "structs" in new and "NO structs" not in new
    assert "era 2022.x" in coder.system_prompt("V")                    # Qwen is told which GML exists here
    print("  version OK (old GML vs modern GML rules, in Qwen's instructions)")


def test_docs_tool():
    text, calls, _ = coder.run_tools("V", "<<<DOCS asset_get_index>>>")
    assert "[DOCS asset_get_index]" in text and "return a value of -1" in text and calls == ["docs asset_get_index"]
    assert "<<<DOCS" in coder.system_prompt("V")
    print("  DOCS tool OK (Qwen can look things up while coding)")


def test_study():
    prompts = []

    def fake_chat(msgs, **kw):
        prompts.append((msgs[0]["content"], kw))
        return ("<<<LESSON [avoid] Reading a struct variable that doesn't exist returns undefined; check "
                "variable_struct_exists first>>>\n<<<LESSON [works] Turn saved asset names back into ids with "
                "asset_get_index() and check the result isn't -1>>>\nsome chatter")
    n = docs.study("gamemaker", log=lambda *_: None, topics=["Structs and variable_struct_* functions (what happens "
                                                             "with undefined)"],
                   version_text="This game was built with GameMaker 2022.", chat=fake_chat)
    assert n == 2 and len(prompts) == 1
    body, kw = prompts[0]
    assert "variable_struct_get" in body and "GameMaker 2022" in body and kw["think"] is True
    ls = [l for l in memory.load_lessons() if l["status"] == "manual"]
    assert len(ls) == 2 and ls[0]["engine"] == "gamemaker" and ls[0]["source"].startswith("manual: Structs")
    blk = memory.lessons_block("gamemaker")
    assert "AVOID, from the manual] Reading a struct variable" in blk
    # proven lessons from real games rank above manual rules
    assert blk.index("[AVOID]") < blk.index("from the manual")
    assert docs.status("gamemaker")["gamemaker"]["studied"] == ["Structs and variable_struct_* functions (what "
                                                                "happens with undefined)"]
    # studying again doesn't duplicate rules
    docs.study("gamemaker", log=lambda *_: None, topics=["Structs and variable_struct_* functions (what happens "
                                                         "with undefined)"], chat=fake_chat)
    assert len([l for l in memory.load_lessons() if l["status"] == "manual"]) == 2
    print("  study OK (manual pages -> rules in the library, version-aware, thinking on, no duplicates, ranked "
          "below proven lessons)")


def test_rpgmaker_source():
    projects.create("R")
    projects.save_settings("R", {"engine": "rpgmaker"})
    p = projects.pdir("R")
    js = p / "game" / "js"
    (js / "plugins").mkdir(parents=True, exist_ok=True)
    (js / "rmmz_core.js").write_text('Utils.RPGMAKER_NAME = "MZ";\nUtils.RPGMAKER_VERSION = "1.8.0";\n'
                                     "function Utils() {\n    throw new Error('static');\n}\n")
    (js / "rmmz_objects.js").write_text(
        "// Game_Battler\nfunction Game_Battler() {\n    this.initialize(...arguments);\n}\n\n"
        "/** Changes HP (clamped). */\nGame_Battler.prototype.gainHp = function(value) {\n"
        "    this._result.hpDamage = -value;\n    this.setHp(this.hp + value);\n};\n\n"
        "Game_Party.prototype.gainItem = function(item, amount, includeEquip) {\n    const container = this.itemContainer(item);\n};\n")
    (js / "plugins" / "VisuMZ_Core.js").write_text(
        "/*:\n * @plugindesc Core engine fixes\n * @command Refresh\n */\n(() => {\n"
        "const _old = Scene_Map.prototype.start;\n})();\nScene_Map.prototype.start = function() {\n    _old.call(this);\n};\n")
    n = docs.rpgm_index(p, log=lambda *_: None)
    assert n >= 5
    txt = docs.lookup("rpgmaker", "gainHp", project_dir=p)
    assert txt.startswith("== Game_Battler.prototype.gainHp") and "Changes HP" in txt and "setHp" in txt
    assert "rmmz_objects.js:" in txt                                   # where it lives, with the line
    assert docs.lookup("rpgmaker", "Game_Party.prototype.gainItem", project_dir=p).startswith("== Game_Party.prototype.gainItem")
    pl = docs.lookup("rpgmaker", "plugin VisuMZ_Core", project_dir=p)
    assert "Core engine fixes" in pl and "NOT in plugins.js" in pl
    vb = docs.rpgm_version_block(p)
    assert "RPG Maker MZ 1.8.0" in vb and "registerCommand" in vb
    assert "RPG Maker MZ 1.8.0" in coder.system_prompt("R")
    text, _, _ = coder.run_tools("R", "<<<DOCS gainHp>>>")
    assert "Game_Battler.prototype.gainHp" in text
    st = docs.status(project_dir=p)["rpgmaker"]
    assert st["downloaded"] and st["pages"] == n and st["source"]
    # MV is told the MZ-only API crashes there
    (js / "rmmz_core.js").unlink()
    (js / "rpg_core.js").write_text('Utils.RPGMAKER_VERSION = "1.6.2";\n')
    assert "MV 1.6.2" in docs.rpgm_version_block(p) and "NO PluginManager.registerCommand" in docs.rpgm_version_block(p)
    # study reads the engine's own code
    seen = []

    def fake_chat(msgs, **kw):
        seen.append(msgs[0]["content"])
        return "<<<LESSON [works] Change HP with Game_Battler.prototype.gainHp(value) so the damage result and death state update>>>"
    k = docs.study("rpgmaker", log=lambda *_: None, topics=["Party, actors and items: Game_Party.gainItem, Game_Actor, "
                                                            "equipment"], chat=fake_chat, project_dir=p)
    assert k == 1 and "OWN ENGINE SOURCE CODE" in seen[0] and "gainItem" in seen[0] and "plugin files" in seen[0]
    assert "rpgmaker" == [l for l in memory.load_lessons() if "gainHp" in l["text"]][0]["engine"]
    assert docs.status(project_dir=p)["rpgmaker"]["studied"]
    print("  RPG Maker OK (engine code as the manual: one page per function, plugins, MV vs MZ, study)")


if __name__ == "__main__":
    print("download/search"); test_download_search()
    print("version"); test_version_block()
    print("docs tool"); test_docs_tool()
    print("study"); test_study()
    print("rpgmaker"); test_rpgmaker_source()
    print("ALL DOCS TESTS PASSED")
