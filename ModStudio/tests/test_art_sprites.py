"""Sprites + ART tool tests (no GPU: the image generator is replaced by a stand-in). Run: python3 tests/test_art_sprites.py"""
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw  # noqa: E402

from studio import art, coder, projects, sprites  # noqa: E402


def blob(w, h, color, box):
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle(box, fill=color)
    return im


def setup_project():
    projects.create("gm")
    p = projects.pdir("gm")
    ws = p / "work" / "sprites"
    (ws / "spr_potion").mkdir(parents=True)
    blob(16, 16, (200, 30, 30, 255), (4, 2, 11, 15)).save(ws / "spr_potion" / "0.png")
    (ws / "sprites.json").write_text(json.dumps([{"name": "spr_potion", "width": 16, "height": 16, "origin_x": 8,
                                                  "origin_y": 15, "frames": 1, "margins": [4, 11, 2, 15]}]))
    projects.save_settings("gm", {"engine": "gamemaker"})
    return p


def test_plan(p):
    # replace an existing sprite with a bigger image: resized back to the game's 16x16
    d = p / "mod" / "sprites" / "spr_potion"
    d.mkdir(parents=True)
    blob(64, 64, (30, 30, 220, 255), (16, 8, 47, 63)).save(d / "0.png")
    # add a new 2-frame sprite with an explicit origin
    n = p / "mod" / "sprites" / "spr_new_item"
    n.mkdir(parents=True)
    blob(24, 20, (0, 255, 0, 255), (2, 3, 10, 19)).save(n / "0.png")
    blob(24, 20, (0, 255, 0, 255), (12, 3, 21, 19)).save(n / "1.png")
    (n / "sprite.json").write_text(json.dumps({"origin": [12, 19]}))
    plan = sprites.build_plan(p, print)
    rp, nw = plan["spr_potion"], plan["spr_new_item"]
    assert (rp["width"], rp["height"]) == (16, 16) and rp["origin"] is None, rp      # keeps game size and origin
    assert rp["margins"] == [4, 11, 2, 15], rp["margins"]
    assert (nw["width"], nw["height"]) == (24, 20) and len(nw["frames"]) == 2 and nw["origin"] == [12, 19]
    assert nw["margins"] == [2, 21, 3, 19], nw["margins"]                             # union of both frames
    mask = base64.b64decode(nw["mask"])
    assert len(mask) == 24 * 20 and mask[5 * 24 + 5] == 1 and mask[5 * 24 + 11] == 0 and mask[0] == 0
    page = Image.open(nw["png"])
    assert page.size[0] & (page.size[0] - 1) == 0 and page.size[1] & (page.size[1] - 1) == 0
    f1 = nw["frames"][1]
    assert page.getpixel((f1["x"] + 15, f1["y"] + 10))[3] == 255 and page.getpixel((f1["x"] + 5, f1["y"] + 10))[3] == 0
    print(f"  plan OK: replace spr_potion 16x16, add spr_new_item 2 frames, atlas {page.size}")


def test_place_and_make(p):
    # stand-in generator: writes images to art/ like the real one
    calls = []

    def fake_generate(name, prompt, **kw):
        calls.append(kw)
        files = []
        for i in range(kw.get("count", 1)):
            fn = f"fake-{len(calls)}-{i}.png"
            Image.new("RGBA", (kw["out_w"], kw["out_h"]), (255, 200, 0, 255)).save(projects.pdir(name) / "art" / fn)
            files.append(fn)
        return files
    art.generate = fake_generate
    art.status = lambda: {"available": True}
    made = art.make_for("gm", {"target": "sprite:spr_potion", "prompt": "blue potion", "style": "pixel",
                               "reference": "work/sprites/spr_potion/0.png"})
    kw = calls[-1]
    assert (kw["out_w"], kw["out_h"]) == (16, 16) and kw["init_image"] and kw["colors"] == 32 and kw["remove_bg"], kw
    assert kw["width"] % 64 == 0 and kw["width"] >= 512, kw
    assert made[0]["placed"] == "mod/sprites/spr_potion/0.png"
    made = art.make_for("gm", {"target": "sprite:spr_boss", "prompt": "boss", "width": 48, "height": 64, "frames": 3,
                               "origin": [24, 63], "style": "painted"})
    assert [m["placed"] for m in made] == [f"mod/sprites/spr_boss/{i}.png" for i in range(3)], made
    assert json.loads((p / "mod/sprites/spr_boss/sprite.json").read_text())["origin"] == [24, 63]
    assert calls[-1]["colors"] == 0 and calls[-1]["remove_bg"] is False
    print("  art make_for OK (sprite size from game, reference restyle, new 3-frame sprite with origin)")


def test_chat_tools(p):
    reply = ('Making it.\n<<<ART\n{"target": "sprite:spr_gem", "prompt": "red gem", "width": 16, "height": 16}\n>>>END\n'
             '<<<READ work/sprites/spr_potion/0.png>>>')
    made, note, imgs = coder.run_art("gm", reply)
    assert made[0]["placed"] == "mod/sprites/spr_gem/0.png" and "made 1 image" in note and imgs, (made, note)
    blob_txt, calls, imgs2 = coder.run_tools("gm", reply)
    assert "image attached (work/sprites/spr_potion/0.png: 16x16 pixels)" in blob_txt and imgs2[0].startswith("data:image/png;base64,")
    im = Image.open(__import__("io").BytesIO(base64.b64decode(imgs2[0].split(",", 1)[1])))
    assert im.size == (128, 128), im.size                    # tiny pixel art scaled up for the model
    # art unavailable -> the model is told, nothing crashes
    art.status = lambda: {"available": False, "error": "no GPU"}
    made, note, _ = coder.run_art("gm", reply)
    assert "error" in made[0] and "failed" in note and "no GPU" in note
    # images are stripped from saved history
    coder.save_chat("gm", [{"role": "user", "content": [{"type": "text", "text": "hi"},
                                                        {"type": "image_url", "image_url": {"url": imgs2[0]}}]}])
    saved = coder.load_chat("gm")[0]["content"]
    assert isinstance(saved, str) and "1 image(s) shown earlier" in saved and "base64" not in saved
    print("  chat ART + image READ OK")


def test_models(p):
    import importlib
    from studio import art as art_mod
    a = importlib.reload(art_mod)        # undo the stand-ins from the earlier test
    assert a.model_id("gm") == "sdxl"
    projects.save_settings("gm", {"art_model": "animagine"})
    assert a.model_id("gm") == "animagine"
    pr = a.build_prompt("1girl, silver hair, white dress", "rpg_portrait", "animagine")
    assert pr == "1girl, silver hair, white dress, portrait, upper body, looking at viewer, simple background, " \
                 "masterpiece, high score, great score, absurdres", pr
    assert a.build_prompt("a red potion", "icon", "sdxl").startswith("a red potion, game item icon")
    m = a.MODELS["animagine"]
    assert (m["steps"], m["cfg"], m["sampler"]) == (28, 5.0, "euler_a") and "worst quality" in m["negative"]
    # not downloaded -> a clear error before touching the GPU
    os.environ["HF_HOME"] = str(TMP / "hf")
    try:
        a.generate("gm", "x")
        raise AssertionError("expected not-downloaded error")
    except RuntimeError as e:
        assert "Animagine XL 4.0" in str(e) and "Download" in str(e)
    snap = TMP / "hf" / "hub" / "models--cagliostrolab--animagine-xl-4.0" / "snapshots" / "abc" / "unet"
    snap.mkdir(parents=True)
    (snap / "diffusion_pytorch_model.safetensors").write_bytes(b"x")
    assert a.downloaded("animagine") and not a.downloaded("sdxl")
    sysmsg = coder.system_prompt("gm")
    assert "Animagine XL 4.0" in sysmsg and "Danbooru tags" in sysmsg
    print("  image models OK (Animagine settings, tag prompts, download check, Qwen told)")


if __name__ == "__main__":
    p = setup_project()
    print("plan"); test_plan(p)
    print("art"); test_place_and_make(p)
    print("chat"); test_chat_tools(p)
    print("models"); test_models(p)
    print("ALL ART/SPRITE TESTS PASSED")


def test_noobai_model():
    from studio import art as a
    m = a.MODELS["noobai"]
    assert m["repo"] == "Laxhar/noobai-XL-1.1" and m["sampler"] == "euler_a" and not m["pixel_lora"]
    assert not any(p.endswith(".safetensors") and "/" not in p for p in m["allow"])   # skip the single-file copy
    pr = a.build_prompt("1girl, silver hair", "rpg_portrait", "noobai")
    assert pr.startswith("1girl, silver hair, portrait") and pr.endswith("absurdres, highres")
    print("noobai model ok")


if __name__ == "__main__" and "noobai" not in globals().get("_ran", ""):
    test_noobai_model()
