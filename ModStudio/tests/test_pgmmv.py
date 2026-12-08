"""Pixel Game Maker MV support (an encrypted stand-in game). Run: python3 tests/test_pgmmv.py"""
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import adapters, coder, docs, pgmm_crypto, pgmmv, projects, review  # noqa: E402

KEY = b"gamekey_12345"
PLUGIN = """(function() {
  var plugin = {};
  plugin.getInfo = function(category) {
    if (category == 'name') return 'Shake Plus';
    if (category == 'description') return 'Screen shake with more options';
    if (category == 'author') return 'Someone';
    if (category == 'help') return 'Use the action "Shake hard" with a power from 1 to 10. Needs the switch ShakeOK.';
    if (category == 'parameter') return [{id: 1, name: 'Power:', type: 'Number', defaultValue: 3}];
    if (category == 'actionCommand') return [{id: 1, name: 'Shake hard', description: 'shakes', parameter: [{id: 1, name: 'Power', type: 'Number', defaultValue: 5}]}];
    if (category == 'linkCondition') return [];
    if (category == 'internal') return {};
    return null;
  };
  plugin.initialize = function() {}; plugin.finalize = function() {};
  plugin.setParamValue = function() {}; plugin.setInternal = function() {}; plugin.call = function() {};
  return plugin;
}())
"""


def project_doc():
    return {
        "gameInformation": {"title": "テストゲーム", "author": "me", "genre": "", "description": "",
                            "language": ["ja_JP", "en_US"], "mainLanguage": "ja_JP"},
        "screenWidth": 640, "screenHeight": 360, "tileWidth": 16, "tileHeight": 16,
        "textList": [
            {"id": 1, "name": "title", "folder": False, "fontId": 1, "text": {"ja_JP": "はじめる", "en_US": ""}},
            {"id": 2, "name": "Story", "folder": True, "children": [
                {"id": 3, "name": "intro", "folder": False, "fontId": 1,
                 "text": {"ja_JP": "むかしむかし、ある村に\n勇者がいました。\\V[0,HP]", "en_US": ""}},
                {"id": 4, "name": "sign", "folder": False, "fontId": 2, "text": {"ja_JP": "かんばん"}}]}],
        "fontList": [
            {"id": 1, "name": "Main", "folder": False, "imageFontFlag": False, "fontName": "x", "ttfName": "",
             "fontSize": 16, "localeSettings": {}},
            {"id": 2, "name": "Dots", "folder": False, "imageFontFlag": True, "imageId": 1, "fixedWidth": True,
             "hankakuWidth": 8, "zenkakuWidth": 16, "letterLayout": "かんばはじめる\n0123456789", "fontSize": 16,
             "localeSettings": {}}],
        "imageList": [{"id": 1, "name": "hero", "folder": False, "filename": "img/hero.png", "horzDivCount": 3,
                       "vertDivCount": 4}],
        "seList": [{"id": 1, "name": "jump", "folder": False, "filename": "audio/se/jump.ogg"}],
        "pluginList": [{"id": 1, "name": "ShakePlus", "folder": False, "filename": "plugins/ShakePlus.js",
                        "enabled": True, "internalJson": {}, "paramValueJson": [{"id": 1, "value": 3}]}],
        "variableList": [{"id": 1, "name": "HP", "folder": False, "initialValue": 10, "toBeSaved": True}],
        "switchList": [{"id": 1, "name": "ShakeOK", "folder": False, "initialValue": False}],
        "objectList": [{"id": 1, "name": "Player", "folder": False, "actionList": [
            {"id": 1, "name": "Talk", "commandList": [
                {"id": 1, "commandType": 30, "messageShow": {"textFlag": True, "textId": 3, "fontId": 1,
                                                             "windowWidth": 300, "windowHeight": 80,
                                                             "leftRightMargin": 10}},
                {"id": 2, "commandType": 60, "scriptEvaluate": {"script": "var a = 1;\nreturn Agtk.constants."
                                                                          "actionCommands.commandBehavior.CommandBehaviorNext;"}}]}]}],
        "sceneList": [{"id": 1, "name": "Title", "folder": False, "layerList": []}],
    }


def make_game(d: Path):
    res = d / "Resources"
    (res / "data").mkdir(parents=True)
    (res / "img").mkdir()
    (res / "plugins").mkdir()
    (res / "audio" / "se").mkdir(parents=True)
    (d / "player.exe").write_bytes(b"MZ" + b"\0" * 100)
    (res / "data" / "info.json").write_text(json.dumps({"key": pgmm_crypto.encode_key(KEY)}))
    raw = json.dumps(project_doc(), ensure_ascii=False, separators=(",", ":")).encode()
    (res / "data" / "project.json").write_bytes(pgmm_crypto.encrypt(raw, KEY))
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (96, 128), (200, 0, 0, 255)).save(buf, "PNG")
    (res / "img" / "hero.png").write_bytes(pgmm_crypto.encrypt(buf.getvalue(), KEY))
    (res / "plugins" / "ShakePlus.js").write_bytes(pgmm_crypto.encrypt(PLUGIN.encode(), KEY))
    (res / "audio" / "se" / "jump.ogg").write_bytes(b"OggS" + b"\0" * 60)       # sounds aren't encrypted


def main():
    assert pgmm_crypto.selftest() == []
    projects.create("G")
    p = projects.pdir("G")
    make_game(p / "game")
    det = adapters.detect(p / "game")
    assert det[0]["engine"] == "pgmmv" and det[0]["score"] >= 90, det
    projects.save_settings("G", {"engine": "pgmmv", "target": "English"})
    # extract works even before Prepare (reads the encrypted file)
    ad = adapters.get("pgmmv")
    pre = ad.extract(p / "game", p, {})
    assert len(pre) == 3 and pre[0]["text"] == "はじめる"
    # Prepare: decrypt in place, originals kept, views, docs
    projects.prepare("G", log=lambda *_: None)
    meta = pgmmv.crypto_meta(p)
    assert meta["encrypted"] and meta["cipher"] == "twofish-128" and len(meta["files"]) == 3, meta
    assert "Resources/audio/se/jump.ogg" not in meta["files"]
    pj = p / "game" / "Resources" / "data" / "project.json"
    assert json.loads(pj.read_text())["gameInformation"]["title"] == "テストゲーム"     # plain now
    assert pgmm_crypto.is_encrypted((p / pgmmv.ENC_STORE / "Resources/img/hero.png").read_bytes())
    assert (p / "game" / "Resources" / "img" / "hero.png").read_bytes()[:4] == b"\x89PNG"
    v = p / pgmmv.VIEWS
    ov = (v / "overview.txt").read_text()
    assert "#3 intro  @/textList/1/children/0" in ov and "IMAGE font" in ov and "file=plugins/ShakePlus.js" in ov
    assert "[ja_JP] むかしむかし" in (v / "texts.txt").read_text() and "1 message window(s), width 300" in (v / "texts.txt").read_text()
    assert list((v / "objects").glob("0001_Player.json")) and "CommandBehaviorNext" in (v / "scripts.js").read_text()
    pjx = p / "work" / "docs" / "pgmmv.json"
    assert pjx.exists()
    assert "Agtk API quick reference" in docs.lookup("pgmmv", "Agtk API quick reference", project_dir=p)
    # plugins: getInfo read (node sandbox or source), in DOCS and the Plugins card
    pls = pgmmv.plugins("G")
    assert len(pls) == 1 and pls[0]["on"] and not pls[0]["missing"] and not pls[0]["added_by_mod"]
    assert "Shake hard" in json.dumps(pls[0]["header"]) or "power from 1 to 10" in pls[0]["header"]["help"], pls[0]["header"]
    assert "power from 1 to 10" in docs.lookup("pgmmv", "plugin ShakePlus", project_dir=p)
    # the original comes back encrypted (reboot / Restore original): reading it decrypts it again by itself
    import shutil
    for rel in meta["files"]:
        shutil.copy2(p / pgmmv.ENC_STORE / rel, p / "game" / rel)
    assert pgmm_crypto.is_encrypted(pj.read_bytes())
    assert projects.current_json("G", "Resources/data/project.json")["gameInformation"]["title"] == "テストゲーム"
    assert not pgmm_crypto.is_encrypted(pj.read_bytes()) and pgmmv.crypto_meta(p)["files"] == meta["files"]
    # double prepare doesn't re-decrypt or lose the encrypted originals
    projects.prepare("G", log=lambda *_: None)
    assert pgmmv.crypto_meta(p)["files"] == meta["files"]
    # translation: every listed language gets the text; tags kept; image-font letters checked
    rows = ad.extract(p / "game", p, {})
    assert any("message window 300 px wide" in r["ctx"] for r in rows) and any("bitmap font" in r["ctx"] for r in rows)
    res = {r["id"]: {"はじめる": "Start", "かんばん": "Sign"}.get(r["text"],
                                                         "Once upon a time, in a small village, there lived a brave "
                                                         "hero who was very strong.\\V[0,HP]") for r in rows}
    logs = []
    out = p / "out"
    out.mkdir(exist_ok=True)
    ad.apply(p / "game", p, out, res, projects.settings("G"), logs.append)
    doc = json.loads((out / "Resources/data/project.json").read_text())
    t1 = doc["textList"][0]["text"]
    assert t1 == {"ja_JP": "Start", "en_US": "Start"}, t1
    assert any("font #2 Dots: an image font without" in l and "switched to the TTF MS_" in l for l in logs), logs
    f2 = doc["fontList"][1]
    assert f2["imageFontFlag"] is False and f2["fontName"].startswith("MS_") and f2["fontSize"] == 16
    assert list((out / "Resources" / "fonts").glob(f2["fontName"] + ".*"))          # the font file is in the game
    assert not any("!!" in l for l in logs)                                        # nothing left without letters
    # with the fix switched off, the problem is reported instead
    logs2 = []
    ad.apply(p / "game", p, p / "out2", res, dict(projects.settings("G"), pgmmv_fix_fonts=False), logs2.append)
    assert any("!! image font #2 Dots" in l for l in logs2), logs2
    # pixel wrap: the message window (300 px minus margins) sets the width
    from studio import fonts
    fit = fonts.fit_results(res, {r["id"]: r for r in rows}, projects.settings("G"), "pgmmv", p, None)
    intro = [v for k, v in fit.items() if "hero" in v][0]
    m = pgmmv.measurer(p, project_doc()["fontList"][0])
    if m:
        assert "\n" in intro and all(m(ln) <= 300 for ln in intro.split("\n")), intro
    # Qwen's PATCH of project.json + a new plugin, then the crash scan
    rel = "Resources/data/project.json"
    projects.add_patch("G", rel, [
        {"op": "add", "path": "/pluginList/-", "value": {"id": 2, "name": "MyMod", "folder": False,
                                                         "filename": "plugins/MyMod.js", "enabled": True,
                                                         "internalJson": {}, "paramValueJson": []}},
        {"op": "replace", "path": "/objectList/0/actionList/0/commandList/1/scriptEvaluate/script",
         "value": "Agtk.fakeThing.go(); return Agtk.constants.actionCommands.commandBehavior.CommandBehaviorNext;"},
        {"op": "replace", "path": "/objectList/0/actionList/0/commandList/0/messageShow/textId", "value": 99},
        {"op": "add", "path": "/textList/-", "value": {"id": 3, "name": "dup", "folder": False, "text": {"en_US": "x"}}},
        {"op": "replace", "path": "/seList/0/filename", "value": "audio/se/new.wav"}])
    mp = p / "mod" / "files" / "Resources" / "plugins"
    mp.mkdir(parents=True)
    (mp / "MyMod.js").write_text("var leaked = 1;\nfunction() {")
    issues = [i["msg"] for i in review.lint("G")]
    joined = "\n".join(issues)
    assert "MyMod: no getInfo" in joined and "ONE expression" in joined, issues
    assert "Agtk.fakeThing doesn't exist" in joined, issues
    assert "/messageShow/textId = 99: there is no text with id 99" in joined, issues
    assert "textList: id 3 is used twice" in joined, issues
    assert "audio/se/new.wav doesn't exist" in joined and "must be .ogg" in joined, issues
    if review._node():
        assert "MyMod: JavaScript syntax error" in joined, issues
    assert "REVIEW FOR CRASHES (Pixel Game Maker MV)" in review.review_message("G")[0]
    # fix the mod, then export: unchanged files go back as the original encrypted bytes, changed ones re-encrypted
    (p / "mod" / "patches" / (rel + ".json")).write_text(json.dumps([
        {"op": "add", "path": "/pluginList/-", "value": {"id": 2, "name": "MyMod", "folder": False,
                                                         "filename": "plugins/MyMod.js", "enabled": True,
                                                         "internalJson": {}, "paramValueJson": []}}]))
    (mp / "MyMod.js").write_text("(function(){ var p = {}; p.getInfo = function(c){ return c === 'name' ? 'MyMod' : "
                                 "null; }; p.initialize = function(){}; p.finalize = function(){}; return p; })()\n")
    assert not [i for i in review.lint("G") if "MyMod" in i["msg"]], review.lint("G")
    projects.save_strings("G", [dict(r, out=res[r["id"]]) for r in rows])
    zname = projects.export_zip("G", lambda *_: None)
    with zipfile.ZipFile(p / "exports" / zname) as z:
        names = set(z.namelist())
        hero = z.read("Resources/img/hero.png")
        pjz = z.read("Resources/data/project.json")
        plug = z.read("Resources/plugins/MyMod.js")
        info = z.read("Resources/data/info.json")
        ogg = z.read("Resources/audio/se/jump.ogg")
    assert hero == (p / pgmmv.ENC_STORE / "Resources/img/hero.png").read_bytes()          # untouched original bytes
    assert pgmm_crypto.is_encrypted(pjz)
    key = pgmm_crypto.decode_key(info.decode())
    final = json.loads(pgmm_crypto.decrypt(pjz, key))
    assert final["textList"][0]["text"]["en_US"] == "Start" and final["pluginList"][-1]["name"] == "MyMod"
    assert plug.startswith(b"(function()")          # a new file the original didn't have: plain (the player reads both)
    assert ogg.startswith(b"OggS") and "player.exe" in names
    # the test copy: hook plugin injected; for the Windows player the files go back to encrypted
    from studio import playtest
    run = playtest.assemble("G", lambda *_: None, modded=True)
    pgmmv.inject_hook(p, run, 'ms.wait(2); ms.key("Return"); ms.step(function(ms){ ms.mark("x"); });', 20)
    d2 = json.loads((run / rel).read_text())
    hook = d2["pluginList"][-1]
    assert hook["name"] == "MS_Test" and hook["enabled"] and hook["filename"] == "plugins/MS_Test.js"
    assert hook["id"] == 3 and isinstance(hook["internalJson"], dict) and isinstance(hook["paramValueJson"], list)
    code = (run / "Resources/plugins/MS_Test.js").read_text()
    assert 'ms.key("Return")' in code and str(run.resolve()) in code and "__SECS__" not in code
    if review._node():
        import subprocess
        r = subprocess.run([review._node(), "--check", str(run / "Resources/plugins/MS_Test.js")], capture_output=True,
                           text=True)
        assert r.returncode == 0, r.stderr
    assert (p / "game" / rel).read_text().count("MS_Test") == 0              # the project's game is untouched
    pgmmv.encrypt_tree(p, run, lambda *_: None)
    assert pgmm_crypto.is_encrypted((run / rel).read_bytes())
    assert "MS_Test" in pgmm_crypto.decrypt((run / rel).read_bytes(), KEY).decode()
    assert (run / "Resources/img/hero.png").read_bytes() == (p / pgmmv.ENC_STORE / "Resources/img/hero.png").read_bytes()
    # key requests from the hook become key presses
    (run / "ms_test_keys_1.txt").write_text("ok")
    (run / "ms_test_keys_2.txt").write_text("z")
    seen = set()
    assert playtest._key_requests(run, seen) == ["Return", "z"] and playtest._key_requests(run, seen) == []
    # Qwen's instructions
    sp = coder.system_prompt("G")
    assert "Pixel Game Maker MV" in sp and "work/pgmmv/views/overview.txt" in sp and "IMAGE FONTS" in sp
    assert "ShakePlus (ON)" in sp
    assert "ms.key(" in coder.PLAYTEST_PGMMV.format(saves="none")
    t = playtest.tools("pgmmv")
    assert "missing" in t
    # the art tool puts PGMMV images under Resources/
    from studio import art
    (p / "art").mkdir(exist_ok=True)
    from PIL import Image
    Image.new("RGBA", (96, 128), (0, 0, 255, 255)).save(p / "art" / "a.png")
    assert art.place("G", "a.png", "img/hero.png") == "mod/files/Resources/img/hero.png"
    # plugin research / study use the PGMMV plugin list
    from studio import plugin_research
    assert plugin_research.engine_tag(p) == "PGMMV"
    assert "Pixel Game Maker MV plugin" in plugin_research.queries({"name": "ShakePlus"}, "PGMMV")[0]
    asked = []

    def chat(msgs, **kw):
        asked.append(msgs[0]["content"])
        return "<<<LESSON [works] [ShakePlus] Use its 'Shake hard' action with power 1-10>>>"
    n = docs.study_plugins("G", log=lambda *_: None, chat=chat, web_research=False)
    assert n == 1 and "Pixel Game Maker MV games" in asked[0] and "power from 1 to 10" in asked[0]
    from studio import memory
    assert [l for l in memory.load_lessons() if l["source"] == "plugin: ShakePlus"][0]["engine"] == "pgmmv"
    # the spec PDF download path (stand-in PDF text)
    import studio.docs as D
    orig = D._pdf_text
    D._pdf_text = lambda path: "Plug-in Specifications\nAgtk.log arg1\n\fShared Script API\nAgtk.objectInstances.get\n"
    try:
        n = docs.pgmm_spec_download(lambda *_: None, get=lambda url: b"<html><h1>Plug-ins</h1>" + b"<p>x</p>" * 100
                                    if url.endswith(".html") else b"%PDF")
    finally:
        D._pdf_text = orig
    assert n >= 2 and docs.pgmm_spec_available()
    docs.pgmm_index(p, lambda *_: None)
    assert "Shared Script API" in docs.lookup("pgmmv", "Shared Script API objectInstances", project_dir=p)
    # the hook plug-in itself, run in Node against a stand-in Agtk (steps, waits, keys, crash catching, checks)
    if review._node():
        import subprocess
        harness = Path(__file__).with_name("pgmmv_hook_harness.js")

        def hook_run(scn, secs=15, wall=None, mode="ok"):
            code = (pgmmv.HOOK_PLUGIN.replace("__PATHS__", '["/r/"]').replace("__SECS__", str(secs))
                    .replace("__WALL__", str(wall or secs + 50)).replace("__SCENARIO__", scn))
            f = p / "work" / "hook_t.js"
            f.write_text(code)
            r = subprocess.run([review._node(), str(harness), str(f), mode], capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)
        scn = ('ms.wait(2); ms.key("Return"); ms.wait(1);\n'
               'ms.step(function(ms){ ms.mark("after title: " + ms.scene()); });\n'
               'ms.step(function(ms){ ms.setVariable("HP", 0); ms.mark("HP 0"); });\nms.wait(5);\n'
               'ms.step(function(ms){ ms.expect(ms.scene().indexOf("GameOver") >= 0, "no game over"); ms.mark("ok"); });')
        r = hook_run(scn)
        assert r["result"].startswith("OK") and "after title: Title (#1)" in r["result"] and r["keys"] == ["Return"]
        assert r["hp"] == 0 and r["beat"]
        assert hook_run(scn.replace("GameOver", "Victory"))["result"].startswith("FAIL no game over")
        assert hook_run("ms.wait(10);", mode="crash")["result"].startswith("CRASH plugin Buggy.update:")
        assert hook_run('ms.step(function(ms){ ms.setVariable("Nope", 1); });')["result"].startswith(
            "CRASH test step 1: no variable Nope")
        assert hook_run("ms.wait(100);", secs=200, wall=8)["result"].startswith("SLOW")
        from studio import playtest as pt
        bad = pt._test_pgmmv("G", "ms.wait(2);\nms.step(function(ms){ ms.mark('a' ); ", 10, None, lambda *_: None,
                             None, True, None)
        assert bad["status"] == "failed" and "syntax error" in bad["error"], bad
    # cross-check with an independent decoder (a stand-in pgmm_decrypt): agreeing, disagreeing, and as a fallback
    import types
    fake = types.ModuleType("pgmm_decrypt")
    real_dec = pgmm_crypto.decrypt
    fake.decrypt_pgmm_key = lambda b64: pgmm_crypto.decode_key(json.dumps({"key": b64})).ljust(16, b"\0")
    fake.decrypt_pgmm_resource = lambda data, k: pgmm_crypto.decrypt(data, k.rstrip(b"\0"))
    sys.modules["pgmm_decrypt"] = fake
    for nm, mode in (("H1", "agree"), ("H2", "disagree"), ("H3", "fallback")):
        projects.create(nm)
        ph = projects.pdir(nm)
        make_game(ph / "game")
        projects.save_settings(nm, {"engine": "pgmmv", "target": "English"})
        if mode == "disagree":
            fake.decrypt_pgmm_resource = lambda data, k: pgmm_crypto.decrypt(data, k.rstrip(b"\0")) \
                if b"ms_check" not in pgmm_crypto.decrypt(data, k.rstrip(b"\0"))[:20] else b"nope"
        if mode == "fallback":
            fake.decrypt_pgmm_resource = lambda data, k: real_dec(data, k.rstrip(b"\0"))
            orig_dec = pgmm_crypto.decrypt
            pgmmv.pgmm_crypto.decrypt = lambda d, k: b"garbage"          # the studio's own decoder fails
        lg = []
        try:
            meta = pgmmv.decrypt_game(ph, lg.append)
        finally:
            if mode == "fallback":
                pgmmv.pgmm_crypto.decrypt = orig_dec
        if mode == "agree":
            assert meta["cross_check"]["decrypt_ok"] and meta["cross_check"]["encrypt_ok"] and "encrypt_ok" not in meta
            assert any("Cross-checked" in l for l in lg)
        elif mode == "disagree":
            assert meta["encrypt_ok"] is False and any("disagrees" in l for l in lg), lg
        else:
            assert meta["cipher"] == "external" and len(meta["files"]) == 3 and meta["encrypt_ok"] is False
            assert json.loads((ph / "game/Resources/data/project.json").read_text())["textList"]
        if mode != "agree":
            projects.add_patch(nm, "Resources/data/project.json", [{"op": "replace", "path": "/textList/0/name",
                                                                    "value": "x"}])
            lg2 = []
            zn = projects.export_zip(nm, lg2.append)
            with zipfile.ZipFile(ph / "exports" / zn) as z:
                assert not pgmm_crypto.is_encrypted(z.read("Resources/data/project.json"))       # changed: plain
                assert pgmm_crypto.is_encrypted(z.read("Resources/img/hero.png"))              # untouched original
            assert any("exported plain" in l for l in lg2), lg2
    del sys.modules["pgmm_decrypt"]
    print("  pgmmv OK (Twofish known answers, encrypted game detected and decrypted in place with originals kept, "
          "views with JSON pointers, texts into every language, image-font letter check, pixel wrap at the message "
          "window, plugins via getInfo, crash scan, export re-encrypts only what changed, test hook plugin + Windows "
          "copy re-encrypted, key requests, Qwen's prompt, art paths, plugin study, spec docs)")
    print("ALL PGMMV TESTS PASSED")


if __name__ == "__main__":
    main()
