"""Layout reference tests (no GPU: torch, the pipelines and the detectors are stand-ins).
Run: python3 tests/test_layout.py"""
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
from PIL import Image, ImageDraw  # noqa: E402

torch = types.ModuleType("torch")


class Gen:
    def __init__(self, *_):
        self.seed = None

    def manual_seed(self, s):
        self.seed = s


torch.Generator = Gen
sys.modules["torch"] = torch
from studio import art, coder, layout, projects, style  # noqa: E402


class Pipe:
    def __init__(self, label):
        self.label, self.calls = label, []

    def __call__(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(images=[Image.new("RGB", (64, 64), (120, 100, 100))])


def figure(path, w=200, h=400):
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((70, 20, 130, 80), fill=(250, 200, 180, 255), outline=(20, 20, 20, 255), width=3)
    d.rectangle((75, 80, 125, 260), fill=(60, 70, 160, 255), outline=(20, 20, 20, 255), width=3)
    d.line((75, 100, 20, 200), fill=(20, 20, 20, 255), width=6)        # one arm out to the left
    im.save(path)


def setup():
    projects.create("L")
    projects.save_settings("L", {"art_model": "noobai", "art_hires": "off"})
    p = projects.pdir("L")
    (p / "game").mkdir(exist_ok=True)
    figure(p / "game" / "fate.png")
    figure(p / "game" / "magic.png")
    style.save_config("L", {"train": [{"path": "game/fate.png", "character": "Goddess of Fate"},
                                      {"path": "game/magic.png", "character": "Goddess of Magic"}]})
    return p


def test_canvas_and_lines(p):
    img = Image.open(p / "game" / "fate.png")
    c = layout.place_on_canvas(img, (768, 1024))
    assert c.size == (768, 1024) and c.getpixel((5, 5)) == (255, 255, 255)        # transparent -> white
    f = layout.place_on_canvas(img, (768, 1024), flip=True)
    # the arm sticks out left; flipped, the dark pixels move right of the centre line
    import numpy as np
    def dark_x(im):
        a = np.asarray(im.convert("L")) < 60
        return np.nonzero(a)[1].mean()
    assert dark_x(f) > dark_x(c)
    small = layout.place_on_canvas(img, (768, 1024), scale=0.5, pos=[250, 500])
    assert dark_x(small) < 768 / 2
    ln = layout._lines_fallback(c)
    a = np.asarray(ln.convert("L"))
    assert ln.size == c.size and 0.002 < (a > 128).mean() < 0.2                     # thin lines, black background
    print("  canvas + lines OK (kept in proportion on white, flip, scale/position, built-in line finder)")


def test_control_fallbacks(p):
    img = layout.place_on_canvas(Image.open(p / "game" / "fate.png"), (512, 512))
    logs = []
    ctl, mode = layout.control_image(img, "pose", logs.append)      # no controlnet_aux here
    assert mode == "lines-loose" and ctl.size == (512, 512) and any("line art instead" in x for x in logs)
    out = layout.prepare("L", {"layout": "game/fate.png", "layout_mode": "pose", "layout_strength": 0.7},
                         (512, 512), lambda *_: None)
    assert out["mode"] == "lines" and out["scale"] == 0.4                          # looser when pose failed
    # a detector that finds a body keeps pose mode and its strength
    class Det:
        def __call__(self, im, **kw):
            o = Image.new("RGB", im.size, (0, 0, 0))
            ImageDraw.Draw(o).line((10, 10, 400, 400), fill=(255, 0, 0), width=12)
            return o
    layout._detectors["pose"] = Det()
    out = layout.prepare("L", {"layout": "game/fate.png"}, (512, 512), lambda *_: None)
    assert out["mode"] == "pose" and out["scale"] == 0.5 and out["end"] == 0.7
    assert (projects.pdir("L") / "work" / "layout" / "last_control.png").exists()
    layout._detectors.clear()
    print("  control images OK (pose -> lines fallback at a looser strength, pose kept when a body is found)")


def test_generate_with_layout(p):
    art.downloaded = lambda mid: True
    base, cn_txt = Pipe("base"), Pipe("cn")
    art._load = lambda kind, mid="sdxl": base
    art._set_ip_adapter = lambda *a, **k: None
    art._set_loras = lambda *a, **k: None
    asked = []
    art._controlnet_pipe = lambda b, mode, img2img=False, say=None: (asked.append((mode, img2img)), cn_txt)[1]
    files = art.generate("L", "1girl, waving", style="none", width=512, height=512, count=1, check=False,
                         layout_spec={"layout": "game/magic.png", "layout_mode": "lines", "layout_strength": 0.6})
    assert asked == [("lines", False)] and not base.calls and len(cn_txt.calls) == 1
    kw = cn_txt.calls[0]
    assert kw["controlnet_conditioning_scale"] == 0.6 and kw["control_guidance_end"] == 0.7
    assert kw["image"].size == (512, 512) and kw["width"] == 512
    meta = json.loads((p / "art" / (files[0] + ".json")).read_text())
    assert meta["layout"] == {"ref": "game/magic.png", "mode": "lines", "strength": 0.6}
    # no layout: the normal pipeline, untouched
    art.generate("L", "1girl", style="none", width=512, height=512, count=1, check=False, layout_spec={"layout": ""})
    assert len(base.calls) == 1 and "controlnet_conditioning_scale" not in base.calls[0]
    # make_for passes the ART spec's layout through
    seen = {}
    real = art.generate
    art.generate = lambda name, prompt, **kw: (seen.update(kw), ["x.png"])[1]
    art.status = lambda: {"available": True}
    try:
        art.make_for("L", {"prompt": "1girl", "layout": "game/fate.png", "layout_flip": True, "width": 64,
                           "height": 64, "style": "none"}, log=lambda *_: None)
    finally:
        art.generate = real
    assert seen["layout_spec"]["layout"] == "game/fate.png" and seen["layout_spec"]["layout_flip"] is True
    print("  generate OK (ControlNet pipeline with strength + end, metadata, plain path untouched, ART spec)")


def test_library(p):
    d = p / "work" / "style" / "dataset"
    d.mkdir(parents=True, exist_ok=True)
    (d / "metadata.jsonl").write_text(
        json.dumps({"file_name": "000.png", "text": "gs_style, fate_x1, 1girl, standing, arms crossed, looking at viewer"}) + "\n" +
        json.dumps({"file_name": "001.png", "text": "gs_style, magic_x2, 1girl, sitting, from side, holding staff"}) + "\n")
    lib = layout.library("L")                         # LoRA trained before the library existed: rebuilt
    assert [e["path"] for e in lib] == ["game/fate.png", "game/magic.png"]
    assert lib[0]["characters"] == ["Goddess of Fate"]
    assert layout.pose_summary(lib[0]["tags"]) == "standing, arms crossed, looking at viewer"
    blk = layout.prompt_block("L")
    assert "LAYOUT LIBRARY" in blk and "game/magic.png [Goddess of Magic]: sitting, from side, holding staff" in blk
    assert "LAYOUT LIBRARY" in coder.system_prompt("L")
    layout.save_library("L", [{"path": "game/x.png", "characters": [], "tags": "lying, from above"}])
    assert layout.library("L")[0]["path"] == "game/x.png"
    print("  library OK (from training captions, pose words, in Qwen's instructions)")


if __name__ == "__main__":
    p = setup()
    print("canvas"); test_canvas_and_lines(p)
    print("control"); test_control_fallbacks(p)
    print("generate"); test_generate_with_layout(p)
    print("library"); test_library(p)
    print("ALL LAYOUT TESTS PASSED")
