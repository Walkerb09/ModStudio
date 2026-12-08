"""Manga effects tests (no GPU: Qwen and the image model are stand-ins). Run: python3 tests/test_effects.py"""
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

from studio import art, coder, effects, llm, projects  # noqa: E402

W, H = 800, 600


def scene():
    im = Image.new("RGBA", (W, H), (235, 225, 210, 255))
    d = ImageDraw.Draw(im)
    d.ellipse((300, 60, 500, 300), fill=(250, 220, 200, 255))       # one head, top centre
    return im


def setup():
    projects.create("fx")
    p = projects.pdir("fx")
    (p / "art").mkdir(exist_ok=True)
    scene().save(p / "art" / "base.png")
    (p / "game" / "img" / "pictures").mkdir(parents=True, exist_ok=True)
    scene().save(p / "game" / "img" / "pictures" / "cg01.png")


def heads_reply(*_, **__):
    # Qwen answers in 0..1000 coordinates
    return json.dumps({"heads": [{"who": "Lumi", "head": [375, 100, 625, 500], "eyes": [[450, 330], [550, 330]],
                                  "mouth": [500, 430], "facing": "left"}]})


def test_render_all():
    hd = effects.default_head(W, H)
    for k in effects.KINDS:
        out, fx = effects.render(scene(), [{"type": k, "text": "Hello there!"}], [hd], log=lambda *_: None)
        assert out.size == (W, H) and fx.mode == "RGBA"
        if k != "shock":                       # shock is painted-only; everything else draws something
            assert fx.getbbox() is not None, k
    out, fx = effects.render(scene(), [{"type": "bubble", "text": "これは私のケーキです！ 絶対にあげません。", "kind": "shout"}], [hd])
    assert fx.getbbox() is not None
    print(f"  render OK (all {len(effects.KINDS)} effects draw; CJK bubble text wraps)")


def test_locate_and_place():
    llm.chat = heads_reply
    heads = effects.locate(scene(), ["Lumi"])
    h = heads[0]
    assert h["who"] == "Lumi" and abs(h["head"][0] - 0.375) < 1e-6 and h["facing"] == "left"
    # facing left -> pop-up symbol goes on the right of the head
    x, y, s = effects.symbol_spot(h, W, H, "exclaim")
    assert x > h["head"][2] * W and y < h["head"][1] * H + s
    # broken reply -> fallback guess, no crash
    llm.chat = lambda *a, **k: "no idea"
    assert effects.locate(scene())[0].get("guess")

    def down(*a, **k):
        raise RuntimeError("connection refused")
    llm.chat = down
    assert effects.locate(scene())[0].get("guess")
    print("  locate OK (Qwen's 0-1000 coordinates -> fractions; symbols placed away from where the character faces)")


def test_apply_overlay():
    llm.chat = heads_reply
    logs = []
    fn = effects.apply("fx", "art/base.png", [{"type": "exclaim", "who": "Lumi"}, {"type": "blush"},
                                              {"type": "bubble", "text": "Eh?!", "kind": "shout"}, {"type": "bogus"}],
                       log=logs.append)
    d = projects.pdir("fx") / "art"
    assert (d / fn).exists() and (d / fn.replace(".png", "-layer.png")).exists()
    meta = json.loads((d / (fn + ".json")).read_text())
    assert meta["source"] == "art/base.png" and [e["type"] for e in meta["effects"]] == ["exclaim", "blush", "bubble"]
    base = Image.open(d / "base.png").convert("RGBA")
    out = Image.open(d / fn).convert("RGBA")
    assert out.size == base.size and out.tobytes() != base.tobytes()
    layer = Image.open(d / fn.replace(".png", "-layer.png"))
    assert layer.getpixel((5, H - 5))[3] == 0                     # transparent away from the effects
    # a game image works as the source too
    fn2 = effects.apply("fx", "img/pictures/cg01.png", ["sweat"], log=lambda *_: None)
    assert (d / fn2).exists()
    try:
        effects.apply("fx", "art/base.png", [{"type": "nope"}])
        raise AssertionError("expected an error")
    except ValueError:
        pass
    print("  apply OK (overlay saved as a new gallery image + effects-only layer; game images work as sources)")


def test_painted():
    import types
    torch = types.ModuleType("torch")

    class G:
        def manual_seed(self, s):
            return self
    torch.Generator = lambda *a: G()
    sys.modules["torch"] = torch

    class Inpaint:
        def __init__(self):
            self.calls = []

        def __call__(self, **kw):
            self.calls.append(kw)
            im = kw["image"].copy()
            # "paint" the masked area red so we can see exactly what changed
            red = Image.new("RGB", im.size, (220, 30, 40))
            im.paste(red, (0, 0), kw["mask_image"].point(lambda v: 255 if v > 128 else 0))
            return types.SimpleNamespace(images=[im])
    pipe = Inpaint()
    saved = (art.status, art.downloaded, art._load, art._set_ip_adapter, art._set_loras)
    art.status = lambda: {"available": True}
    art.downloaded = lambda mid: True
    art._load = lambda kind, mid="sdxl": pipe
    art._set_ip_adapter = lambda *a, **k: None
    art._set_loras = lambda *a, **k: None
    verdicts = iter([{"score": 3, "ok": False, "problem": "no vein visible"}, {"score": 8, "ok": True},
                     {"score": 9, "ok": True}])

    def chat(msgs, **kw):
        c = msgs[0]["content"]
        if "BEFORE an edit" in c[0]["text"]:
            assert [x["type"] for x in c] == ["text", "image_url", "image_url"]
            return json.dumps(next(verdicts))
        return heads_reply()
    llm.chat = chat
    logs = []
    try:
        fn = effects.apply("fx", "art/base.png", [{"type": "anger", "who": "Lumi"}, {"type": "blush"},
                                                  {"type": "bubble", "text": "Hey!"}], log=logs.append)
        d = projects.pdir("fx") / "art"
        meta = json.loads((d / (fn + ".json")).read_text())
        assert meta["effect_mode"] == "painted" and meta["scores"] == {"anger": 8.0, "blush": 9.0}, meta
        assert len(pipe.calls) == 3                                   # anger retried once after a failed check
        assert "anger vein" in pipe.calls[0]["prompt"] and pipe.calls[0]["strength"] == 0.85
        assert "blush" in pipe.calls[2]["prompt"] and pipe.calls[2]["strength"] == 0.5
        assert pipe.calls[0]["width"] == 1024 and pipe.calls[0]["image"].size == (1024, 1024)
        base = Image.open(d / "base.png").convert("RGB")
        out = Image.open(d / fn).convert("RGB")
        assert out.getpixel((10, H - 10)) == base.getpixel((10, H - 10))     # far from the head: untouched
        assert any("no vein visible" in m for m in logs)
        # a sprite on a transparent background: floating symbols become overlays, face effects are still painted
        spr = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        spr.paste(scene().crop((300, 60, 500, 600)), (300, 60))
        spr.save(d / "sprite.png")
        pipe.calls.clear()
        verdicts = iter([{"score": 9, "ok": True}] * 4)
        fn = effects.apply("fx", "art/sprite.png", ["exclaim", "tears"], log=lambda *_: None)
        assert len(pipe.calls) == 1 and "tears" in pipe.calls[0]["prompt"]
        # overlay mode still works on request
        pipe.calls.clear()
        effects.apply("fx", "art/base.png", ["heart"], mode="overlay", log=lambda *_: None)
        assert not pipe.calls
    finally:
        art.status, art.downloaded, art._load, art._set_ip_adapter, art._set_loras = saved
    print("  painted OK (each effect inpainted in a small masked area, checked by Qwen and retried; rest untouched)")


def test_build_tools():
    llm.chat = heads_reply
    made = art.make_for("fx", {"source": "art/base.png", "effects": [{"type": "heart"}], "target": "art"},
                        log=lambda *_: None)
    assert len(made) == 1 and (projects.pdir("fx") / "art" / made[0]["file"]).exists()
    sysmsg = coder.system_prompt("fx")
    assert "effects:" in sysmsg and "<<<SOUND" in sysmsg
    print("  build tools OK (ART effects on an existing image; Qwen told about effects and SOUND)")


if __name__ == "__main__":
    setup()
    print("render"); test_render_all()
    print("locate"); test_locate_and_place()
    print("apply"); test_apply_overlay()
    print("painted"); test_painted()
    print("build"); test_build_tools()
    print("ALL EFFECTS TESTS PASSED")
