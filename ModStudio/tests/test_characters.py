"""Character finding tests. Run: python3 tests/test_characters.py"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402

from studio import art, characters, llm, projects, style  # noqa: E402


def pic(w, h, c=(250, 180, 200, 255)):
    """A test 'character' image: a coloured figure on a darker body, so it isn't blank or one colour."""
    from PIL import ImageDraw
    im = Image.new("RGBA", (w, h), c)
    d = ImageDraw.Draw(im)
    d.ellipse((w // 4, h // 10, w * 3 // 4, h // 2), fill=(255, 225, 205, 255))
    d.rectangle((w // 3, h // 2, w * 2 // 3, h - 2), fill=(60, 70, 140, 255))
    return im

COLORS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 0, 255), (0, 255, 255), (90, 90, 90), (200, 120, 0)]


def test_rpgmaker():
    projects.create("rpg")
    p = projects.pdir("rpg")
    d = p / "game" / "data"
    d.mkdir(parents=True)
    (d / "System.json").write_text("{}")
    (d / "Actors.json").write_text(json.dumps([None,
        {"name": "ルミ", "faceName": "Actor1", "faceIndex": 1, "battlerName": "Actor1_1", "characterName": "Actor1"},
        {"name": "アリア", "faceName": "Actor1", "faceIndex": 5, "battlerName": "", "characterName": ""}], ensure_ascii=False))
    img = p / "game" / "img"
    for sub in ("faces", "sv_actors", "characters", "pictures"):
        (img / sub).mkdir(parents=True)
    sheet = Image.new("RGB", (576, 288))
    for i, c in enumerate(COLORS):
        sheet.paste(pic(144, 144, c + (255,) if len(c) == 3 else c).convert("RGB"), (i % 4 * 144, i // 4 * 144))
    sheet.save(img / "faces" / "Actor1.png")
    pic(576, 384, (1, 2, 3, 255)).save(img / "sv_actors" / "Actor1_1.png")
    pic(576, 384, (1, 2, 3, 255)).save(img / "characters" / "Actor1.png")
    pic(600, 900).save(img / "pictures" / "lumi_bust.png")
    pic(600, 900, (10, 10, 10, 255)).save(img / "pictures" / "title.png")
    projects.save_settings("rpg", {"engine": "rpgmaker", "glossary": {"ルミ": "Lumi"}})
    projects.save_strings("rpg", [{"id": "x", "text": "アリア", "out": "Aria"}])
    llm.chat = lambda msgs, **k: json.dumps({"images": {}})          # look pass: title.png shows nobody
    cs = {c["name"]: c for c in characters.find("rpg", lambda *_: None)}
    assert set(cs) == {"Lumi", "Aria"}, cs                              # names translated (glossary / strings)
    lumi = cs["Lumi"]["images"]
    assert "game/img/faces/Actor1.png#crop=144,0,144,144" in lumi and "game/img/pictures/lumi_bust.png" in lumi, lumi
    assert "game/img/pictures/title.png" not in lumi
    assert cs["Aria"]["images"] == ["game/img/faces/Actor1.png#crop=144,144,144,144"], cs["Aria"]
    face = Image.open(io.BytesIO(art.read_game_image("rpg", lumi[0])))
    assert face.size == (144, 144) and face.convert("RGB").getpixel((3, 3)) == COLORS[1]
    aria = Image.open(io.BytesIO(art.read_game_image("rpg", cs["Aria"]["images"][0]))).convert("RGB")
    assert aria.getpixel((3, 3)) == COLORS[5]
    added = characters.apply("rpg", per_character=12)
    train = {t["path"]: t["character"] for t in style.config_for("rpg")["train"]}
    assert train["game/img/pictures/lumi_bust.png"] == "Lumi" and train["game/img/faces/Actor1.png#crop=144,144,144,144"] == "Aria"
    assert added == len(train) >= 4
    cand = {c["path"]: c for c in style.candidates("rpg")}
    assert cand["game/img/faces/Actor1.png#crop=144,0,144,144"]["suggest"] == "Lumi"
    print(f"  RPG Maker OK (2 actors, names translated, faces cut from the sheet, {added} images labelled)")


def test_rpgmaker_stills():
    """CG stills whose names don't carry the actor's name (and encrypted ones) are sorted by Qwen looking at them."""
    from studio import rpgm_crypto
    p = projects.pdir("rpg")
    key = "d41d8cd98f00b204e9800998ecf8427e"
    (p / "game" / "data" / "System.json").write_text(json.dumps({"hasEncryptedImages": True, "encryptionKey": key}))
    pics = p / "game" / "img" / "pictures"
    pic(800, 600, (200, 30, 30, 255)).save(pics / "cg_001.png")
    buf = io.BytesIO(); pic(800, 600, (30, 30, 200, 255)).save(buf, "PNG")
    (pics / "cg_002.rpgmvp").write_bytes(rpgm_crypto.encrypt(buf.getvalue(), bytes.fromhex(key)))
    seen = {}

    def fake_chat(msgs, **k):
        content = msgs[0]["content"]
        seen["text"] = content[0]["text"]
        seen["n"] = len(content)
        order = [c["rel"] for c in characters._candidates("rpg", p, print)
                 if "/pictures/" in c["rel"] and "lumi_bust" not in c["rel"]]
        seen["order"] = order
        nums = {r.rsplit("/", 1)[1]: str(i + 1) for i, r in enumerate(order)}
        return json.dumps({"images": {nums["cg_001.png"]: ["Lumi"], nums["cg_002.rpgmvp"]: ["Unknown A"]},
                           "new": {"Unknown A": "blue-haired mage"}})
    llm.chat = fake_chat
    logs = []
    cs = {c["name"]: c for c in characters.find("rpg", logs.append)}
    assert "reference sheet" in seen["text"] and "Lumi" in seen["text"] and "Aria" in seen["text"]
    assert seen["n"] == 3                                              # text + reference sheet + one sheet of stills
    assert "game/img/pictures/cg_002.rpgmvp" in seen["order"]          # encrypted still was read and offered
    assert "game/img/pictures/cg_001.png" in cs["Lumi"]["images"] and "game/img/pictures/lumi_bust.png" in cs["Lumi"]["images"]
    assert "game/img/faces/Actor1.png#crop=144,0,144,144" in cs["Lumi"]["images"]   # actor art kept
    unk = [n for n in cs if n.startswith("Unknown A")]
    assert unk and cs[unk[0]]["images"] == ["game/img/pictures/cg_002.rpgmvp"], cs.keys()
    assert any("stills matched" in l and "Lumi +1" in l for l in logs), logs
    cand = {c["path"]: c for c in style.candidates("rpg")}
    assert cand["game/img/pictures/cg_001.png"]["suggest"] == "Lumi"
    print("  RPG Maker stills OK (CGs sorted by looks next to the actors' art, encrypted still included)")


def test_renpy():
    projects.create("vn")
    p = projects.pdir("vn")
    g = p / "game" / "game"
    (g / "images").mkdir(parents=True)
    (g / "script.rpy").write_text('define l = Character("ルミ", image="lumi", color="#f9c")\n'
                                  'define a = Character(_("Aria"))\n'
                                  'image lumi happy = "images/lumi_happy.png"\n'
                                  'label start:\n    l "hi"\n')
    for n in ("lumi_happy", "lumi sad", "aria smile", "bg room"):
        pic(400, 600).save(g / "images" / f"{n}.png")
    projects.save_settings("vn", {"engine": "renpy", "glossary": {"ルミ": "Lumi"}})
    cs = {c["name"]: c for c in characters.find("vn", lambda *_: None)}
    assert set(cs) == {"Lumi", "Aria"}, cs
    assert {Path(x).name for x in cs["Lumi"]["images"]} == {"lumi_happy.png", "lumi sad.png"}, cs["Lumi"]
    assert {Path(x).name for x in cs["Aria"]["images"]} == {"aria smile.png"}
    print("  Ren'Py OK (Character() definitions + image statements + images/ folder names)")


def test_gamemaker():
    projects.create("gm")
    p = projects.pdir("gm")
    logs = []
    projects.save_settings("gm", {"engine": "gamemaker"})
    assert characters.find("gm", logs.append) == []                 # Prepare not run yet: say so
    assert any("click Prepare" in m for m in logs)
    ws = p / "work" / "sprites"
    names = ("spr_lumi_idle", "spr_face_lumi", "spr_aria_walk", "spr_button", "spr_chr03", "spr_chr04", "spr_dot")
    for s in names:
        (ws / s).mkdir(parents=True)
        sz = 16 if s == "spr_dot" else 96
        pic(sz, sz, (200, 100, 100, 255)).save(ws / s / "0.png")
    (ws / "sprites.json").write_text(json.dumps([{"name": s, "width": 16 if s == "spr_dot" else 96,
                                                  "height": 16 if s == "spr_dot" else 96} for s in names]))
    projects.save_strings("gm", [{"id": "1", "text": "ルミ", "out": "Lumi"}, {"id": "2", "text": "アリア", "out": "Aria"},
                                 {"id": "3", "text": "長い文章です。とても長い。", "out": "A long sentence."}])
    seen = {}

    def fake_chat(msgs, **kw):
        if msgs[0]["role"] == "system":                                # pass 1: image names
            seen["user"] = msgs[1]["content"]
            return json.dumps({"characters": [
                {"name": "Lumi", "original": "ルミ", "images": ["spr_lumi_*", "spr_face_lumi"]},
                {"name": "Aria", "original": "アリア", "images": ["spr_aria_walk", "spr_made_up"]}]})
        content = msgs[0]["content"]                                   # pass 2: contact sheets
        seen["look"] = content
        text = content[0]["text"]
        # reference sheet first (Lumi + Aria known), then one sheet of the 3 unmatched sprites, numbered 1..3
        assert "reference sheet" in text and "Lumi" in text and "Aria" in text
        assert [c["type"] for c in content] == ["text", "image_url", "image_url"]
        return "```json\n" + json.dumps({"images": {"1": ["Lumi"], "2": ["Unknown A", "Aria"], "9": ["Ghost"]},
                                           "new": {"Unknown A": "tall knight, red armour"}}) + "\n```"
    llm.chat = fake_chat
    logs.clear()
    cs = {c["name"]: c for c in characters.find("gm", logs.append)}
    assert "ルミ => Lumi" in seen["user"] and "spr_button" in seen["user"] and "長い文章" not in seen["user"]
    assert "spr_dot" not in seen["user"]                               # tiny sprites skipped
    assert {"work/sprites/spr_face_lumi/0.png", "work/sprites/spr_lumi_idle/0.png"} <= set(cs["Lumi"]["images"])
    look_order = [c["rel"] for c in characters._candidates("gm", p, print)
                  if c["key"] in ("spr_button", "spr_chr03", "spr_chr04")]
    assert f"{look_order[0]}" in cs["Lumi"]["images"]                  # #1 from the sheet -> Lumi
    unk = [n for n in cs if n.startswith("Unknown A")]
    assert unk == ["Unknown A (tall knight red armour)"], cs.keys()
    assert look_order[1] in cs[unk[0]]["images"] and look_order[1] in cs["Aria"]["images"]
    assert "Ghost" not in cs                                           # number out of range ignored
    assert "spr_made_up" not in json.dumps(cs)
    # rename the unknown to its real name: map and training labels follow
    characters.apply("gm")
    characters.rename("gm", unk[0], "Garron")
    cs2 = {c["name"]: c for c in characters.load("gm")}
    assert "Garron" in cs2 and unk[0] not in cs2
    labels = [t["character"] for t in style.config_for("gm")["train"]]
    assert any("Garron" in lab for lab in labels) and not any("Unknown" in lab for lab in labels)
    characters.rename("gm", "Garron", "lumi")                         # rename onto an existing one merges
    assert "Garron" not in {c["name"] for c in characters.load("gm")}
    print("  GameMaker OK (name matching with patterns, then contact-sheet look pass, Unknown labels, rename)")


if __name__ == "__main__":
    print("rpgmaker"); test_rpgmaker()
    print("rpgmaker stills"); test_rpgmaker_stills()
    print("renpy"); test_renpy()
    print("gamemaker"); test_gamemaker()
    print("ALL CHARACTER TESTS PASSED")
