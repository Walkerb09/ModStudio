"""Manga -> RPG Maker MZ game: page import + panels, reading/translating, design, the built game's event structure,
Qwen's tools and the server routes. Run: python3 tests/test_manga.py"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey", MODSTUDIO_PORT="17868")
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw  # noqa: E402
from studio import artpipe, manga, projects  # noqa: E402


def page_with_panels(path, boxes, size=(800, 1200)):
    im = Image.new("RGB", size, "white")
    dr = ImageDraw.Draw(im)
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        dr.rectangle((x0, y0, x1, y1), fill=(200 - 40 * i, 180, 160), outline="black", width=4)
        dr.ellipse((x0 + 20, y0 + 20, x0 + 120, y0 + 80), fill="white", outline="black")
    im.save(path)


def make_manga():
    d = TMP / "manga_src"
    d.mkdir()
    three = [(30, 30, 770, 380), (30, 420, 380, 1170), (420, 420, 770, 1170)]
    page_with_panels(d / "1.png", three)
    page_with_panels(d / "2.png", [(30, 30, 770, 580), (30, 620, 770, 1170)])
    import random
    noisy = Image.new("RGB", (800, 1200))
    noisy.putdata([(random.randint(0, 255),) * 3 for _ in range(800 * 1200)])   # full-bleed art: no gutters
    noisy.save(d / "10.png")
    z = TMP / "manga.cbz"
    with zipfile.ZipFile(z, "w") as zz:
        for f in ("10.png", "2.png", "1.png"):
            zz.write(d / f, f"chapter1/{f}")
    return z


def make_mz(name="m"):
    projects.create(name)
    g = projects.pdir(name) / "game"
    (g / "js" / "plugins").mkdir(parents=True)
    (g / "js" / "rmmz_core.js").write_text("// core")
    (g / "js" / "plugins.js").write_text('var $plugins =\n[\n{"name":"Existing","status":true,"description":"","parameters":{}}\n];\n')
    (g / "data").mkdir()
    w = lambda f, o: (g / "data" / f).write_text(json.dumps(o))  # noqa: E731
    w("System.json", {"gameTitle": "", "switches": ["", ""], "partyMembers": [1, 2, 3, 4], "startMapId": 1})
    w("Actors.json", [None, {"id": 1, "name": "Reid", "characterName": "Actor1"}, {"id": 2, "name": "Priscilla"}])
    w("Enemies.json", [None, {"id": 1, "name": "Bat"}])
    w("Troops.json", [None, {"id": 1, "name": "Bat*2", "members": [], "pages": []}])
    w("Skills.json", [None, {"id": 1, "name": "Attack"}])
    w("MapInfos.json", [None, {"id": 1, "name": "MAP001"}])
    w("Map001.json", {"width": 17, "height": 13, "events": [None], "encounterList": [{"troopId": 1}],
                      "data": [1536] * (17 * 13 * 6), "specifyBattleback": False})
    w("Animations.json", [None, {"id": 1, "name": "Hit", "soundTimings": [{"frame": 0, "se": {"name": "Blow1",
                                                                                         "pan": 0, "pitch": 100, "volume": 90}}]}])
    (g / "audio" / "se").mkdir(parents=True)
    projects.save_settings(name, {"engine": "rpgmaker"})
    return name


def test_import():
    make_mz()
    manga.import_pages("m", make_manga(), lambda *_: None)
    pages = manga._jload(manga.mdir("m") / "pages.json")
    assert [p["source"] for p in pages] == ["1.png", "2.png", "10.png"], [p["source"] for p in pages]   # natural order
    assert [len(p["panels"]) for p in pages] == [3, 2, 1], [len(p["panels"]) for p in pages]
    assert (manga.mdir("m", "panels") / "p0001_3.png").exists()
    print("  import OK (cbz in natural page order, panels found at gutters, full-bleed page = one panel)")


def fake_reader(msgs, **k):
    txt = msgs[1]["content"][0]["text"]
    assert msgs[1]["content"][1]["type"] == "image_url"
    if "Page 0001" in txt:
        return json.dumps({"order": [1, 3, 2], "panels": [
            {"n": 1, "what": "Lilith wakes in a dungeon cell", "characters": ["Lilith"],
             "lines": [{"speaker": "Lilith", "kind": "speech", "zh": "这是哪里？", "en": "Where am I?"}],
             "mechanics": [{"type": "hp_bar", "detail": "HP 100/100 bar above her"}]},
            {"n": 2, "what": "A knight raises his sword", "characters": ["Black Knight"],
             "lines": [{"speaker": "Black Knight", "kind": "speech", "zh": "…", "en": "You will not leave this place alive, "
                        "witch. Your power was sealed the moment you were born, and the seal is mine to keep forever and ever."}],
             "mechanics": [{"type": "battle", "detail": "battle start"}]},
            {"n": 3, "what": "Close-up of her eyes", "characters": ["Lilith"], "lines": [], "mechanics": []}],
            "new_cast": [{"en": "Lilith", "zh": "莉莉丝", "desc": "dark elf witch"}, {"en": "Black Knight", "zh": "黑骑士", "desc": "jailer"}],
            "glossary": [{"zh": "封印", "en": "seal"}], "summary": "Lilith wakes; the Black Knight attacks."})
    if "Page 0002" in txt:
        assert "Lilith (莉莉丝)" in txt and "封印=seal" in txt          # the cast carries over
        return "```json\n" + json.dumps({"order": [1, 2], "panels": [
            {"n": 1, "what": "They clash", "lines": [{"speaker": "", "kind": "sfx", "zh": "铛", "en": "CLANG"}], "mechanics": []},
            {"n": 2, "what": "Lilith stands over the fallen knight", "lines": [{"speaker": "Lilith", "kind": "speech",
                                                                               "zh": "结束了。", "en": "It's over."}],
             "mechanics": [{"type": "level", "detail": "LEVEL UP 2"}]}], "summary": "She wins.",}) + "\n```"
    return "not json at all"


def test_read():
    logs = []
    manga.read("m", logs.append, chat=fake_reader)
    r1 = manga._jload(manga.mdir("m", "read") / "0001.json")
    assert [p["id"] for p in r1["panels"]] == ["p0001_1", "p0001_3", "p0001_2"]          # Qwen's reading order
    assert r1["panels"][0]["lines"][0]["en"] == "Where am I?" and r1["panels"][0]["mechanics"][0]["type"] == "hp_bar"
    r3 = manga._jload(manga.mdir("m", "read") / "0003.json")
    assert r3["error"] and [p["id"] for p in r3["panels"]] == ["p0003_1"]               # unreadable page: kept, flagged
    sc = (manga.mdir("m") / "script.md").read_text()
    assert "Lilith: Where am I?" in sc and "<GAME hp_bar: HP 100/100" in sc
    cast = manga._jload(manga.mdir("m") / "cast.json")
    assert [c["en"] for c in cast["cast"]] == ["Lilith", "Black Knight"]
    calls = []
    manga.read("m", calls.append, chat=fake_reader)                                     # resumable: nothing left
    assert "Reading 0 page(s)" in calls[0]
    print("  read OK (reading order, translation, mechanics, cast/glossary carried across pages, resumable)")


def fake_designer(msgs, **k):
    return json.dumps({"hero": "Lilith", "scenes": [
        {"id": "s01", "title": "Awakening", "panels": ["p0001_1", "p0001_3"], "hud": True},
        {"id": "s02", "title": "The knight", "panels": ["p0001_2", "p9999_9"],
         "battle": {"enemy": "Black Knight", "enemy_panel": "p0001_2", "hp": 150, "atk": 18}, "lose": "s02_lose"},
        {"id": "s03", "title": "Victory", "panels": ["p0002_2"]}],                       # p0002_1, p0003_1 left out
        "extra_scenes": [{"id": "s02_lose", "title": "Captured", "lines": [{"speaker": "Black Knight", "en": "Back to your cell."},
                                                                          {"speaker": "Lilith", "en": "Not yet..."}],
                          "images": [{"key": "s02_lose_1", "prompt": "witch in chains, dungeon", "characters": ["Lilith"]}],
                          "then": "retry"}],
        "notes": "ok"})


def test_design():
    d = manga.design("m", lambda *_: None, chat=fake_designer)
    all_p = [p for s in d["scenes"] for p in s["panels"]]
    assert sorted(all_p) == sorted(["p0001_1", "p0001_3", "p0001_2", "p0002_1", "p0002_2", "p0003_1"]), all_p
    assert len(all_p) == len(set(all_p)) and "p9999_9" not in all_p
    assert d["scenes"][1]["battle"]["enemy"] == "Black Knight" and d["scenes"][1]["lose"] == "s02_lose"
    assert d["hero"] == "Lilith" and d["extra_scenes"][0]["id"] == "s02_lose"
    print("  design OK (every panel exactly once, unknown panels dropped, battles + branches kept)")


def test_design_recovers():
    """Cut-off replies: retried without thinking, then the part is split by pages; "from" scenes; parts are kept."""
    calls = []

    def flaky(msgs, think=False, **k):
        u = msgs[-1]["content"]
        calls.append((think, u.count("Page ")))
        if think or u.count("Page ") > 1:
            return '{"hero": "Lilith", "scenes": [{"id": "s01", "title": "Awak'        # cut off by the length limit
        first = re.search(r"first panel of this part is (\S+)\.", u).group(1)
        return json.dumps({"hero": "Lilith", "scenes": [{"id": "sX", "title": "Page " + first, "from": first}]})
    import re
    log = []
    d = manga.design("m", log.append, chat=flaky, redo=True)
    all_p = [p for s in d["scenes"] for p in s["panels"]]
    assert sorted(all_p) == sorted(["p0001_1", "p0001_3", "p0001_2", "p0002_1", "p0002_2", "p0003_1"]), all_p
    assert len(d["scenes"]) == 3 and len({s["id"] for s in d["scenes"]}) == 3, [(s["id"], s["panels"]) for s in d["scenes"]]
    assert any("retrying without thinking" in x for x in log) and any("splitting this part in half" in x for x in log)
    n = len(calls)
    calls.clear()
    log.clear()
    d2 = manga.design("m", log.append, chat=flaky)                    # designed parts are kept
    assert not calls and any("already designed" in x for x in log) and d2["scenes"] == d["scenes"]

    def down(msgs, **k):
        raise RuntimeError("Model call failed: <urlopen error [Errno 111] Connection refused>")
    try:
        manga.design("m", log.append, chat=down, redo=True)
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "Connection refused" in str(e)
    manga.design("m", lambda *_: None, chat=fake_designer, redo=True)  # back to the design the later tests use
    print(f"  design recovery OK (cut-off replies -> no thinking -> split by pages, {n} calls; parts kept; "
          "Qwen down is reported, not split)")


def test_build():
    gen_calls = []

    def fake_gen(name, im, log):
        gen_calls.append(im["prompt"])
        f = TMP / f"gen_{len(gen_calls)}.png"
        Image.new("RGB", (832, 1216), (90, 10, 40)).save(f)
        return f
    rep = manga.build("m", lambda *_: None, generate=fake_gen)
    assert rep["battles"] == 1 and rep["branches"] == 1 and rep["generated"] == 1 and gen_calls == ["witch in chains, dungeon"]
    files = projects.pdir("m") / "mod" / "files"
    mp = json.loads((files / "data" / "Map001.json").read_text())
    ev = mp["events"][1]
    assert ev["pages"][0]["trigger"] == 3 and mp["encounterList"] == []
    cmds = ev["pages"][0]["list"]
    labels = {c["parameters"][0] for c in cmds if c["code"] == 118}
    jumps = {c["parameters"][0] for c in cmds if c["code"] == 119}
    assert jumps <= labels, jumps - labels
    assert {"s01", "s02", "s03", "s02_lose", "the_end"} <= labels
    pics = [c["parameters"][1] for c in cmds if c["code"] == 231]
    assert "manga/p0001_1" in pics and "manga/gen_s02_lose_1" in pics
    for pic in pics:
        assert (files / "img" / "pictures" / (pic + ".png")).exists(), pic
    texts = [c for c in cmds if c["code"] == 401]
    assert all(len(c["parameters"][0]) <= manga.WRAP for c in texts)
    boxes = [i for i, c in enumerate(cmds) if c["code"] == 101]
    for i in boxes:                                      # every message box has 1-4 lines
        n = 0
        while i + 1 + n < len(cmds) and cmds[i + 1 + n]["code"] == 401:
            n += 1
        assert 1 <= n <= manga.BOX_LINES, n
    assert any(c["code"] == 101 and c["parameters"][4] == "Black Knight" for c in cmds)
    b = next(i for i, c in enumerate(cmds) if c["code"] == 301)
    seq = [(c["code"], c["indent"]) for c in cmds[b:b + 10]]
    assert seq[:9] == [(301, 0), (601, 0), (119, 1), (0, 1), (603, 0), (314, 1), (119, 1), (0, 1), (604, 0)], seq
    assert cmds[b + 2]["parameters"] == ["s03"] and cmds[b + 6]["parameters"] == ["s02_lose"]
    lose = next(i for i, c in enumerate(cmds) if c["code"] == 118 and c["parameters"] == ["s02_lose"])
    after = [c for c in cmds[lose:] if c["code"] == 119]
    assert after[0]["parameters"] == ["s02"]                                             # retry the battle
    assert cmds[-1]["code"] == 0 and any(c["code"] == 354 for c in cmds)
    hud_on = [c for c in cmds if c["code"] == 121]
    assert hud_on[0]["parameters"] == [manga.HUD_SWITCH, manga.HUD_SWITCH, 0]          # s01 shows the HP bar
    en = json.loads((files / "data" / "Enemies.json").read_text())
    assert en[1]["name"] == "Black Knight" and en[1]["params"][0] == 150 and en[1]["battlerName"] == "manga_enemy_001"
    assert (files / "img" / "enemies" / "manga_enemy_001.png").exists()
    tr = json.loads((files / "data" / "Troops.json").read_text())
    assert tr[1]["members"][0]["enemyId"] == 1
    sysj = json.loads((files / "data" / "System.json").read_text())
    assert sysj["partyMembers"] == [1] and sysj["startMapId"] == 1 and sysj["switches"][manga.HUD_SWITCH]
    assert json.loads((files / "data" / "Actors.json").read_text())[1]["name"] == "Lilith"
    pl = (files / "js" / "plugins.js").read_text()
    assert '"Existing"' in pl and '"MangaHUD"' in pl and (files / "js" / "plugins" / "MangaHUD.js").exists()
    assert (projects.pdir("m") / "game" / "data" / "Map001.json").read_text().count("Manga story") == 0   # original kept
    import subprocess
    if subprocess.run(["node", "--version"], capture_output=True).returncode == 0:
        r = subprocess.run(["node", "--check", str(files / "js" / "plugins" / "MangaHUD.js")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    # a trimmed blank project: no hero sprite, no animation sounds -> nothing the engine can't load
    acts = json.loads((files / "data" / "Actors.json").read_text())
    assert all(not (a or {}).get("characterName") for a in acts[1:]), acts
    anims = json.loads((files / "data" / "Animations.json").read_text())
    assert all(not t["se"]["name"] for a in anims if a for t in a.get("soundTimings") or [])
    bb = next(c for c in cmds if c["code"] == 283)["parameters"]
    assert (files / "img" / "battlebacks1" / f"{bb[0]}.png").exists() and (files / "img" / "battlebacks2" / f"{bb[1]}.png").exists()
    assert mp["specifyBattleback"] and set(mp["data"]) <= {0}
    print("  build OK (labels/jumps match, battle branches nested right, text fits the box, enemies/troops/HUD, "
          "originals untouched)")


def test_qwen_tools():
    def run(reply):
        out = None
        for ev in artpipe.run("m", reply, None, generate=lambda *a: None):
            if ev[0] == "result":
                out = ev[1][0]
        return out
    assert "3 pages, 6 panels, 3 read" in run("<<<MANGASTATUS>>>")
    assert "refused" in run('<<<MANGASCENE {"scene": {"id": "s09", "panels": ["p0001_1"]}}>>>')     # already used
    assert "refused" in run('<<<MANGASCENE {"scene": {"id": "s09", "panels": ["p7777_1"]}}>>>')
    assert "saved" in run('<<<MANGASCENE {"extra": {"id": "s03_win", "lines": [{"speaker": "", "en": "Freedom."}], "then": "s03"}}>>>')
    assert "removed" in run('<<<MANGASCENE {"remove": "s03_win"}>>>')
    assert "updated" in run('<<<MANGALINE {"panel": "p0001_1", "index": 0, "en": "Where... am I?"}>>>')
    assert "Lilith: Where... am I?" in (manga.mdir("m") / "script.md").read_text()
    out = run('<<<MANGABUILD {"images": false}>>>')
    assert "1 battles" in out, out
    print("  Qwen tools OK (status, scene edits validated, line fixes, rebuild)")


def test_server():
    from studio import server
    threading.Thread(target=server.main, daemon=True).start()
    time.sleep(1.5)
    rq = urllib.request.Request("http://127.0.0.1:17868/api/manga/status?project=m", headers={"X-Key": "testkey"})
    d = json.loads(urllib.request.urlopen(rq).read())
    assert d["mz_project"] and d["pages"] == 3 and d["design"]["battles"] == 1 and d["scenes"][1]["battle"] == "Black Knight"
    print("  server OK")


if __name__ == "__main__":
    test_import()
    test_read()
    test_design()
    test_design_recovers()
    test_build()
    test_qwen_tools()
    test_server()
    print("ALL MANGA TESTS PASSED")
