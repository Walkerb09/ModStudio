"""Memory tests. Run: python3 tests/test_memory.py"""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import coder, memory, projects  # noqa: E402


def test_rules():
    r = memory.add_rule("Put new features in their own plugin file", "code", source="explicit")
    assert r["status"] == "active" and r["count"] == 1
    c = memory.add_rule("Keep Japanese honorifics like -san", "translate", source="learned", example="ex1")
    assert c["status"] == "candidate"
    c2 = memory.add_rule("keep japanese honorifics like -san.", "translate", source="learned", example="ex2")
    assert c2["id"] == c["id"] and c2["count"] == 2 and c2["status"] == "active" and c2["examples"] == ["ex1", "ex2"]
    memory.add_rule("Name new GML scripts scr_mod_*", "engine:gamemaker", source="learned")
    code = [x["text"] for x in memory.rules_for("gamemaker")]
    tr = [x["text"] for x in memory.rules_for("gamemaker", translate=True)]
    assert "Put new features in their own plugin file" in code and not any("honorifics" in t for t in code)
    assert any("honorifics" in t for t in tr) and not any("plugin" in t for t in tr)
    assert not any("scr_mod" in t for t in code)            # candidate: not used until seen twice
    memory.update_rule(r["id"], status="off")
    assert "Put new features" not in memory.prompt_block("gamemaker")
    memory.update_rule(r["id"], status="active")
    print("  rules OK")


def test_learning():
    memory.record_correction("p", "rpgmaker", "translation_edit", "source: はい", "Yes, Master.", "Yes, Master-sama.")
    memory.record_correction("p", "rpgmaker", "file_edit", "js/plugins/X.js",
                             "function a(){\n  return 1;\n}", "function a() {\n    return 1;\n}")
    assert len(memory.pending()) == 2
    seen = {}

    def fake_chat(msgs, **kw):
        seen["prompt"] = msgs[1]["content"]
        ids = [c["id"] for c in memory.pending()]
        rules = memory.load_habits()["rules"]
        hon = next(r for r in rules if "honorifics" in r["text"])
        return json.dumps({"rules": [
            {"text": "Keep honorifics", "scope": "translate", "same_as": hon["id"], "evidence": [ids[0]]},
            {"text": "Indent JavaScript with 4 spaces", "scope": "code", "same_as": None, "evidence": [ids[1]]}]})
    res = memory.learn(llm_chat=fake_chat, log_fn=lambda *_: None)
    assert res == {"learned": 1, "reinforced": 1}, res
    assert "Master-sama" in seen["prompt"] and "CURRENT RULES" in seen["prompt"]
    assert memory.pending() == []
    rules = {r["text"]: r for r in memory.load_habits()["rules"]}
    assert rules["Indent JavaScript with 4 spaces"]["status"] == "candidate"
    assert rules["Keep Japanese honorifics like -san"]["count"] == 3
    assert memory.stats()["training_entries"] >= 2
    print("  learning OK")


def test_notes_and_chat_tools():
    projects.create("gm")
    p = projects.pdir("gm")
    projects.save_settings("gm", {"engine": "gamemaker"})
    reply = ("Got it.\n<<<NOTE Dialogue is drawn by scr_textbox; lines come from global.dialogue[]>>>\n"
             "<<<HABIT [engine:gamemaker] Prefix new objects with obj_mod_>>>\n<<<NOTE Dialogue is drawn by "
             "scr_textbox; lines come from global.dialogue[]>>>")
    saved = coder._save_memory("gm", reply)
    assert sorted(s["kind"] for s in saved) == ["habit", "note", "note"], saved
    assert len(memory.load_notes(p)) == 1                     # duplicate note merged
    sysmsg = coder.system_prompt("gm")
    assert "scr_textbox" in sysmsg and "Prefix new objects with obj_mod_" in sysmsg and "<<<NOTE" in sysmsg
    # Qwen wrote a file; the user edits it -> recognised as a correction
    f = p / "mod" / "gml" / "gml_Script_scr_mod.gml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("function scr_mod(){\nreturn 0;\n}\n")
    memory.remember_ai_files(p, [{"path": "mod/gml/gml_Script_scr_mod.gml", "kind": "file", "ok": True}], "add a script")
    ai = memory.ai_version(p, "mod/gml/gml_Script_scr_mod.gml")
    assert ai and "return 0" in ai["content"] and ai["request"] == "add a script"
    print("  notes + chat tools OK")


def test_sync():
    # stand-in Hugging Face download: the repo has one extra rule and one extra training entry
    remote = TMP / "remote"
    (remote / "memory").mkdir(parents=True)
    hab = memory.load_habits()
    hab["rules"].append({"id": "zz999999", "text": "Write commit-style summaries", "scope": "all", "source": "explicit",
                         "status": "active", "count": 1, "examples": [], "created": "x", "updated": "x"})
    (remote / "memory" / "habits.json").write_text(json.dumps(hab))
    (remote / "memory" / "training.jsonl").write_text(json.dumps({"id": "remote1", "kind": "chat"}) + "\n")
    fake = types.ModuleType("huggingface_hub")
    fake.hf_hub_download = lambda repo, path, **kw: str(remote / path)
    sys.modules["huggingface_hub"] = fake
    before = memory.stats()["training_entries"]
    assert memory.sync_down("me/backups", lambda *_: None) == 2
    assert any(r["id"] == "zz999999" for r in memory.load_habits()["rules"])
    assert memory.stats()["training_entries"] == before + 1
    memory.sync_down("me/backups", lambda *_: None)           # again: nothing duplicated
    assert memory.stats()["training_entries"] == before + 1
    assert sum(1 for r in memory.load_habits()["rules"] if r["id"] == "zz999999") == 1
    print("  sync restore OK (merged, no duplicates)")


def test_lessons():
    from studio import coder, crash, known_good, projects
    projects.create("lib")
    projects.save_settings("lib", {"engine": "gamemaker"})
    crash.message("lib", "ERROR in\naction number 1\nof Draw Event\nfor object obj_god:\nDoAdd :2: undefined value")
    reply = ("Fixed it.\n<<<LESSON [avoid] Variables the mod's Draw event reads must be set in Create first; Draw "
             "runs the same frame the instance is created>>>\n<<<LESSON short>>>")
    saved = coder._save_memory("lib", reply)
    assert [x["kind"] for x in saved] == ["lesson"]
    ls = memory.load_lessons()
    assert sum(1 for x in ls if x["source"] == "studio") == 3                       # seeded from real crashes
    l = next(x for x in ls if x["engine"] == "gamemaker" and x["source"] == "qwen")
    assert l["status"] == "unconfirmed" and "DoAdd" in l["error"] and l["projects"] == ["lib"]
    # the same lesson again (reworded slightly): counted, not duplicated
    coder._save_memory("lib", "<<<LESSON [avoid] Variables the mod's Draw event reads must be set in Create first; "
                              "Draw runs the same frame the instance is created.>>>")
    assert sum(1 for x in memory.load_lessons() if x["source"] == "qwen") == 1 and memory.load_lessons()[-1]["count"] == 2
    blk = memory.lessons_block("gamemaker")
    assert "BUILDING LIBRARY" in blk and "AVOID, fix not yet confirmed" in blk and "Draw runs" in blk
    assert memory.lessons_block("rpgmaker") == ""                                    # per engine
    assert "Draw runs" in coder.system_prompt("lib")                                 # Qwen reads it every time
    # the user says the mod works -> confirmed
    known_good.save("lib", "game over screen fine", log=lambda *_: None)
    assert memory.load_lessons()[-1]["status"] == "confirmed" and "[AVOID]" in memory.lessons_block("gamemaker")
    memory.add_lesson("Save sprites in saves as names and load them with asset_get_index()", "all", "works",
                      status="confirmed", source="you")
    assert "[PROVEN] Save sprites" in memory.lessons_block("gamemaker")
    lid = next(x["id"] for x in memory.load_lessons() if x["source"] == "qwen")
    memory.update_lesson(lid, status="off")
    assert "Draw runs" not in memory.lessons_block("gamemaker")
    print("  lessons OK (saved after a fix with its error, deduped, per engine, in the prompt, confirmed by "
          "'This version works', user lessons, turn off)")


def test_big_library():
    # hundreds of lessons: the prompt shows the proven core + the ones matching the task, not just the first 60
    import random
    rnd = random.Random(5)
    words = ("tilemap layer depth sprite bitmap actor party enemy troop skill state buff battle map region terrain "
             "vehicle airship boat shop gold equipment armor weapon timer picture tint shake weather fog parallax "
             "balloon animation sound volume save slot autosave option menu title gameover common event switch "
             "variable selfswitch route move speed frequency priority trigger").split()
    for i in range(300):
        memory.add_lesson(" ".join(rnd.sample(words, 9)) + f" rule {i}", "rpgmaker", "works", status="manual",
                          source="manual: x")
    memory.add_lesson("Window_Message text codes: escape backslashes in plugin strings before convertEscapeCharacters",
                      "rpgmaker", "avoid", status="manual", source="manual: messages")
    blk = memory.lessons_block("rpgmaker", "the message window shows raw text codes after my convertEscapeCharacters change")
    assert "convertEscapeCharacters before" in blk or "escape backslashes" in blk
    assert "showing" in blk and blk.count("\n- [") <= memory.MAX_LESSONS_IN_PROMPT
    assert "escape backslashes" not in memory.lessons_block("rpgmaker", "tilemap depth")    # not relevant -> not shown
    print("  big library OK (picks lessons for the task; the prompt stays the same size)")


def test_auto_lesson():
    from studio import coder, llm, projects
    projects.create("al")
    projects.save_settings("al", {"engine": "gamemaker"})
    asked = []
    llm.chat = lambda msgs, **kw: (asked.append(msgs[0]["content"]),
                                   "<<<LESSON [avoid] GameMaker plays only sounds inside data.win: add new sounds as sound "
                                   "assets, never loose .ogg files next to the game>>>")[1]
    ch = [{"path": "mod/gml/gml_Object_obj_game_over_Create_0.gml", "ok": True}]
    evs = list(coder.auto_lesson("al", "the game crashes: defeat_sad not set before reading it", "", ch,
                                 ["Moved the sounds into the game's sounds and fixed the lookup."]))
    assert any(e["t"] == "memory" for e in evs) and any("Building library: saved" in str(e["v"]) for e in evs)
    assert "defeat_sad" in asked[0] and "gml_Object_obj_game_over_Create_0.gml" in asked[0]
    assert any("loose .ogg" in l["text"] for l in memory.load_lessons())
    asked.clear()
    # no code changed, or an ordinary feature without research: nothing asked
    assert not list(coder.auto_lesson("al", "fix the crash", "", [{"path": "strings.json", "ok": True}], ["x"]))
    assert not list(coder.auto_lesson("al", "add a shop to the town", "", ch, ["Added the shop."]))
    assert not asked
    # research counts even without a fix
    list(coder.auto_lesson("al", "add a shop", "", ch, ["<<<DOCS shop_open>>> then wrote it"]))
    assert len(asked) == 1
    llm.chat = lambda msgs, **kw: "NONE"
    assert not [e for e in coder.auto_lesson("al", "fix it", "", ch, ["x"]) if e["t"] == "memory"]
    print("  auto lesson OK (after a fix or research, a lesson is asked for and saved; nothing for plain features)")


if __name__ == "__main__":
    print("rules"); test_rules()
    print("learning"); test_learning()
    print("notes"); test_notes_and_chat_tools()
    print("sync"); test_sync()
    print("lessons"); test_lessons()
    print("big library"); test_big_library()
    print("auto lesson"); test_auto_lesson()
    print("ALL MEMORY TESTS PASSED")
