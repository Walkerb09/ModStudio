"""'Game crashed' helper tests. Run: python3 tests/test_crash.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import crash, projects  # noqa: E402

GM_ERROR = """___________________________________________
############################################################################################
ERROR in
action number 1
of  Step Event0
for object obj_god:

variable_struct_get argument 1 incorrect type (undefined) expecting a Number (YYGI32)
at gml_Script_scr_part
############################################################################################
gml_Script_scr_part (line -1)
gml_Script_scr_part_control
gml_Object_obj_god_Step_0
"""


def test_gamemaker():
    projects.create("gm")
    p = projects.pdir("gm")
    orig, mod = p / "work/code/gml", p / "mod/gml"
    orig.mkdir(parents=True, exist_ok=True)
    mod.mkdir(parents=True, exist_ok=True)
    # scr_part lives in its own global script; scr_part_control is defined inside a bigger shared script
    (orig / "gml_GlobalScript_scr_part.gml").write_text("function scr_part(argument0)\n{\n    return variable_struct_get(global.parts, argument0);\n}\n")
    filler = "\n".join(f"function scr_other{i}()\n{{\n    return {i};\n}}" for i in range(3000))
    (orig / "gml_GlobalScript_scr_parts_misc.gml").write_text(
        "function scr_part_control()\n{\n    if (global.part_on)\n    {\n        scr_part(global.part_id);\n    }\n}\n" + filler)
    (orig / "gml_Object_obj_god_Step_0.gml").write_text("scr_part_control();\n")
    (mod / "gml_Object_obj_god_Step_0.gml").write_text("if (geo_game_over == 1)\n{\n    global.part_id = \"lose_final\";\n}\nscr_part_control();\n")
    (mod / "gml_GlobalScript_scr_text_lose_final.gml").write_text("function scr_text_lose_final()\n{\n    global.lose_parts = {};\n}\n")
    r = crash.message("gm", GM_ERROR, "as soon as the game over screen appears")
    assert r["chain"] == ["gml_Script_scr_part", "gml_Script_scr_part_control", "gml_Object_obj_god_Step_0"], r["chain"]
    found = r["found"]
    assert "work/code/gml/gml_GlobalScript_scr_part.gml (original)" in found
    assert "work/code/gml/gml_GlobalScript_scr_parts_misc.gml (original)" in found          # found by function name
    assert "mod/gml/gml_Object_obj_god_Step_0.gml (mod)" in found and \
        "work/code/gml/gml_Object_obj_god_Step_0.gml (original)" in found
    t = r["text"]
    assert "variable_struct_get argument 1" in t and "game over screen appears" in t
    assert "(function scr_part_control only" in t and "scr_other2999" not in t              # just that function
    assert "THE MOD'S VERSION" in t and "the mod changed this file" in t and "not changed by the mod" in t
    assert "mod/gml/gml_GlobalScript_scr_text_lose_final.gml" in t                          # what the mod touched
    assert "ROOT CAUSE" in t and "EDIT" in t and not r["missing"]
    print("  GameMaker OK (call chain -> mod + original code, functions found inside shared scripts)")


def test_js_and_renpy():
    projects.create("rm")
    p = projects.pdir("rm")
    js = p / "game/www/js/plugins"
    js.mkdir(parents=True, exist_ok=True)
    (js / "GameOver.js").write_text("\n".join(f"// line {i}" for i in range(1, 200)))
    (p / "mod/files/www/js/plugins").mkdir(parents=True, exist_ok=True)
    (p / "mod/files/www/js/plugins/GameOver.js").write_text("\n".join(f"var x{i} = {i};" for i in range(1, 200)))
    err = ("TypeError: Cannot read property 'name' of undefined\n"
           "    at Scene_Gameover.create (js/plugins/GameOver.js:120:15)\n"
           "    at SceneManager.changeScene (js/rpg_managers.js:2000:20)")
    r = crash.message("rm", err)
    assert "js/plugins/GameOver.js:120" in r["chain"]
    assert any(f.startswith("mod/files/www/js/plugins/GameOver.js") for f in r["found"])
    assert "120 >> var x120 = 120;" in r["text"] and "js/rpg_managers.js:2000" in r["missing"]
    projects.create("rp")
    q = projects.pdir("rp")
    (q / "game/game").mkdir(parents=True, exist_ok=True)
    (q / "game/game/script.rpy").write_text("\n".join(f"    e \"line {i}\"" for i in range(1, 100)))
    r = crash.message("rp", 'While running game code:\n  File "game/script.rpy", line 42, in script\nNameError: name \'x\' is not defined')
    assert "game/script.rpy:42" in r["chain"] and "42 >>" in r["text"], r
    print("  JS / Ren'Py OK (file:line from the stack -> numbered lines around it, mod and original)")


def test_lint_and_review():
    import json
    from studio import review
    projects.create("lint")
    p = projects.pdir("lint")
    orig, mod = p / "work/code/gml", p / "mod/gml"
    orig.mkdir(parents=True, exist_ok=True)
    mod.mkdir(parents=True, exist_ok=True)
    (p / "work/sprites").mkdir(parents=True, exist_ok=True)
    (p / "work/sprites/sprites.json").write_text(json.dumps([{"name": "spr_no"}, {"name": "spr_gameover_11"}]))
    (orig / "gml_Object_obj_god_Create_0.gml").write_text("geo_x = 0;\ngeo_h_spr = spr_no;\nglobal.story = {};\n" * 60)
    (orig / "gml_Object_obj_god_Draw_0.gml").write_text("draw_sprite(geo_h_spr, 0, geo_x, y);\n")
    (mod / "gml_Object_obj_god_Create_0.gml").write_text(
        (orig / "gml_Object_obj_god_Create_0.gml").read_text() + "geo_game_over = 0;\n")
    # today's bugs: a value used in Draw that's only set in Step; a sprite stored as text; a global nobody sets
    (mod / "gml_Object_obj_god_Step_0.gml").write_text(
        "if (keyboard_check(vk_space))\n{\n    geo_lose_alpha = 1;\n    image_alpha = 0.5;\n}\n")
    (mod / "gml_Object_obj_god_Draw_0.gml").write_text(
        "var _a = geo_lose_alpha * 2;\nif (geo_game_over == 1) exit;\ndraw_sprite(geo_h_spr, 0, geo_x, y);\n"
        "draw_set_alpha(image_alpha);\ndraw_text(10, 10, \"spr_no\");\nvar _s = asset_get_index(\"spr_gameover_11\");\n"
        "if (global.lose_parts.ready) {}\n")
    (mod / "gml_GlobalScript_scr_text_lose_final.gml").write_text(
        "function scr_text_lose_final()\n{\n    global.lose_text = {img: \"spr_gameover_11\", txt: \"Defeat\"};\n}\n")
    issues = review.lint("lint")
    kinds = {(i["kind"], i["file"]) for i in issues}
    msgs = " | ".join(i["msg"] for i in issues)
    assert ("not set in Create", "gml_Object_obj_god_Draw_0.gml") in kinds and "geo_lose_alpha" in msgs, issues
    assert "image_alpha" not in msgs and "geo_game_over is used" not in msgs                  # builtin / set in Create
    assert ("asset as text", "gml_GlobalScript_scr_text_lose_final.gml") in kinds
    assert sum(1 for i in issues if i["kind"] == "asset as text") == 1                       # draw_text / asset_get_index ok
    assert ("global never set", "gml_Object_obj_god_Draw_0.gml") in kinds and "global.lose_parts" in msgs
    assert "global.story" not in msgs and "global.lose_text" not in msgs
    # a cut-off rewrite
    (mod / "gml_Object_obj_god_Create_0.gml").write_text("geo_x = 0;\n")
    assert any(i["kind"] == "much shorter" for i in review.lint("lint"))
    text, iss = review.review_message("lint")
    assert "REVIEW FOR CRASHES" in text and "SAVING and LOADING" in text and "automatic scan flagged" in text
    assert "--- original/mod/gml/gml_Object_obj_god_Draw_0.gml" in text and "NEW FILE mod/gml/gml_GlobalScript_scr_text_lose_final.gml" in text
    print(f"  lint/review OK ({len(iss)} findings: value set only in Step, sprite as text, unset global, cut-off file;"
          " builtins, locals and safe text uses not flagged)")


def test_lint_functions_and_version():
    import json
    from studio import docs, review
    projects.create("fnv")
    p = projects.pdir("fnv")
    orig, mod = p / "work/code/gml", p / "mod/gml"
    orig.mkdir(parents=True, exist_ok=True)
    mod.mkdir(parents=True, exist_ok=True)
    (orig / "gml_Script_scr_part.gml").write_text("var a = ds_map_create();\nshow_debug_message(a);\n")
    (mod / "gml_Object_obj_over_Create_0.gml").write_text(
        "scr_part();\nvar m = ds_map_create();\ndraw_sprite_fancy(spr, 0, 0, 0);\nmy_helper(1);\n"
        "function my_helper(x) { return x; }\nstate = { hp: 1 };\n")
    # without the manual: no guessing about built-ins, so no "unknown function" findings
    assert not [i for i in review.lint("fnv") if i["kind"] == "unknown function"]
    d = docs.ddir("gamemaker")
    d.mkdir(parents=True, exist_ok=True)
    (d / "pages.json").write_text(json.dumps([{"path": "a.htm", "title": "draw_sprite", "text": "x" * 100},
                                              {"path": "b.htm", "title": "ds_map_create", "text": "x" * 100}]))
    (d / "meta.json").write_text(json.dumps({"pages": 2, "at": "", "studied": []}))
    docs._cache.clear()
    iss = review.lint("fnv")
    unk = [i for i in iss if i["kind"] == "unknown function"]
    assert len(unk) == 1 and "draw_sprite_fancy()" in unk[0]["msg"] and "<<<DOCS draw_sprite_fancy>>>" in unk[0]["msg"]
    # an old (pre-2.3) game: struct literals and function declarations crash there
    assert not [i for i in iss if i["kind"] == "newer GML"]                         # version unknown: no claim
    (p / "work" / "gamemaker").mkdir(parents=True, exist_ok=True)
    (p / "work" / "gamemaker" / "version.json").write_text(json.dumps({"major": 1, "minor": 4, "gms23": False}))
    newer = [i for i in review.lint("fnv") if i["kind"] == "newer GML"]
    whats = " ".join(i["msg"] for i in newer)
    assert "function declarations" in whats and "struct literals" in whats and "GameMaker 1.4" in whats
    (p / "work" / "gamemaker" / "version.json").write_text(json.dumps({"major": 2022, "minor": 0, "gms23": True}))
    assert not [i for i in review.lint("fnv") if i["kind"] == "newer GML"]
    # a function shown only inside another page's text/example counts as real
    (d / "pages.json").write_text(json.dumps([{"path": "a.htm", "title": "Drawing", "text": "Use draw_sprite_fancy(spr, 0, x, y) to..."},
                                              {"path": "b.htm", "title": "ds_map_create", "text": "x" * 100}]))
    docs._cache.clear()
    assert not [i for i in review.lint("fnv") if i["kind"] == "unknown function"]
    import shutil
    shutil.rmtree(d)
    docs._cache.clear()
    print("  lint OK (guessed functions flagged once the manual is here; 2.3+ GML flagged in older games)")


def test_lint_missing_assets():
    from studio import review
    projects.create("ma")
    p = projects.pdir("ma")
    (p / "work/code/gml").mkdir(parents=True, exist_ok=True)
    (p / "mod/gml").mkdir(parents=True, exist_ok=True)
    (p / "work/code/gml/gml_Object_obj_god_Create_0.gml").write_text("geo_spr = -1;\nbgm_main = 3;\n")
    (p / "mod/gml/gml_Object_obj_game_over_Create_0.gml").write_text(
        "if (sound_exists(defeat_sad)) scr_bgm(defeat_sad);\nif (sprite_exists(geo_spr)) draw_sprite(geo_spr, 0, 0, 0);\n"
        "audio_play_sound(bgm_main, 1, false);\ninstance_create_depth(0, 0, -100, obj_menu_x);\n"
        "var _s = 2; draw_sprite(_s, 0, 0, 0);\n")
    miss = [i for i in review.lint("ma") if i["kind"] == "missing asset"]
    assert len(miss) == 2 and "defeat_sad" in miss[0]["msg"] and "obj_menu_x" in miss[1]["msg"]
    (p / "mod/sounds").mkdir(exist_ok=True)
    (p / "mod/sounds/defeat_sad.ogg").write_bytes(b"x")
    miss = [i for i in review.lint("ma") if i["kind"] == "missing asset"]
    assert len(miss) == 1 and "obj_menu_x" in miss[0]["msg"]
    print("  lint OK (names that aren't assets or variables anywhere are flagged before you play)")


def test_fix_loop():
    from studio import coder, llm, review
    p = projects.pdir("lint")
    mod = p / "mod/gml"
    (mod / "gml_Object_obj_god_Create_0.gml").write_text((p / "work/code/gml/gml_Object_obj_god_Create_0.gml").read_text()
                                                        + "geo_game_over = 0;\n")
    before = review.lint("lint")
    kinds = sorted(i["kind"] for i in before)
    assert kinds == ["asset as text", "global never set", "not set in Create"], before   # no false alarm in Step
    num = {i["kind"]: n for n, i in enumerate(before, 1)}
    seen = []

    def fake_stream(msgs, think=True, **kw):
        seen.append(msgs[-1]["content"])
        # fix the sprite-as-text one; mark the global safe; ignore the third
        yield ("text", "<<<EDIT mod/gml/gml_GlobalScript_scr_text_lose_final.gml\n<<<<<<< SEARCH\n"
                       "    global.lose_text = {img: \"spr_gameover_11\", txt: \"Defeat\"};\n=======\n"
                       "    global.lose_text = {img: spr_gameover_11, txt: \"Defeat\"};\n>>>>>>> REPLACE\n>>>END\n"
                       f"<<<SAFE {num['global never set']}: global.lose_parts is created by the game's own scr_parts_init>>>\n"
                       f"{num['asset as text']}. fixed")
    llm.chat_stream = fake_stream
    evs = list(coder.fix_lint("lint", think=False))
    st = [str(e["v"]) for e in evs if e["t"] == "status"]
    assert "Findings:" in seen[0] and "<<<SAFE" in seen[0]
    assert any("3 → 1 remaining" in x and "scr_parts_init" in x and "geo_lose_alpha" in x for x in st), st
    left = review.lint("lint")
    assert [i["kind"] for i in left] == ["not set in Create"]               # the loop is broken: only the real one stays
    assert len(review.lint("lint", include_acked=True)) == 2
    # a "safe" mark only lasts while the file is unchanged
    f = mod / "gml_Object_obj_god_Draw_0.gml"
    f.write_text(f.read_text() + "\n// changed\n")
    assert len(review.lint("lint")) == 2
    # the user can silence the current findings at export
    review.ack("lint", review.lint("lint"), "checked by the user", by="user")
    assert review.lint("lint") == []
    # set every frame at the top of Step, read in Draw: safe, not flagged
    (mod / "gml_Object_obj_god_Step_0.gml").write_text("geo_lose_alpha = 1;\nimage_alpha = 0.5;\n")
    assert not [i for i in review.lint("lint", include_acked=True) if "geo_lose_alpha" in i["msg"]]
    print("  fix loop OK (each finding fixed or marked safe with a reason; rescan shows what's left; marks expire on change)")


def test_known_good():
    import zipfile
    from studio import known_good as kg
    projects.create("kg")
    p = projects.pdir("kg")
    (p / "mod" / "gml").mkdir(parents=True, exist_ok=True)
    f = p / "mod" / "gml" / "gml_Object_obj_god_Draw_0.gml"
    f.write_text("draw_self();\n", encoding="utf-8")
    projects.save_strings("kg", [{"id": "1", "text": "a", "out": "A"}])
    assert kg.info("kg") is None and kg.crash_context("kg") == ""
    kg.save("kg", "title screen ok", log=lambda *_: None)
    assert kg.info("kg")["files"] == 1
    assert "IDENTICAL" in kg.crash_context("kg")                     # nothing changed -> not a mod change
    f.write_text("draw_self();\nDoAdd(undefined, 1);\n", encoding="utf-8")
    (p / "mod" / "gml" / "gml_Object_obj_over_Create_0.gml").write_text("x = 1;\n", encoding="utf-8")
    blocks, summ = kg.changes("kg")
    assert summ == "1 changed, 1 new" and any("+DoAdd(undefined, 1);" in b for b in blocks)
    msg = crash.message("kg", GM_ERROR)["text"]
    assert "LAST KNOWN WORKING VERSION" in msg and "title screen ok" in msg and "+DoAdd" in msg
    projects.save_strings("kg", [{"id": "1", "text": "a", "out": "B"}])
    kg.rollback("kg", log=lambda *_: None)
    assert f.read_text() == "draw_self();\n" and not (p / "mod" / "gml" / "gml_Object_obj_over_Create_0.gml").exists()
    assert projects.load_strings("kg")[0]["out"] == "A"
    kg.undo_rollback("kg", log=lambda *_: None)
    assert "DoAdd" in f.read_text() and projects.load_strings("kg")[0]["out"] == "B"
    # the project backup carries it to a new instance
    got = {}
    projects.hf_push = lambda name, repo, local, path, log: got.setdefault("zip", Path(local).read_bytes())
    projects.backup_project("kg", "me/b", lambda *_: None)
    import io
    names = zipfile.ZipFile(io.BytesIO(got["zip"])).namelist()
    assert "known_good/meta.json" in names and "known_good/mod/gml/gml_Object_obj_god_Draw_0.gml" in names
    import shutil
    shutil.rmtree(p / "known_good")
    zp = p / "work" / "b.zip"
    zp.write_bytes(got["zip"])
    projects.restore_backup("kg", zp, lambda *_: None)
    assert kg.info("kg")["note"] == "title screen ok"
    print("  known good OK (save, identical note, diffs in crash report, rollback + undo, carried by the backup)")


if __name__ == "__main__":
    print("gamemaker"); test_gamemaker()
    print("js/renpy"); test_js_and_renpy()
    print("lint/review"); test_lint_and_review()
    print("functions/version"); test_lint_functions_and_version()
    print("missing assets"); test_lint_missing_assets()
    print("fix loop"); test_fix_loop()
    print("known good"); test_known_good()
    print("ALL CRASH TESTS PASSED")
