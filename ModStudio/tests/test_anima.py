"""Anima image models (stand-in pipeline, no GPU). Run: python3 tests/test_anima.py"""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
torch = types.ModuleType("torch")


class Gen:
    def __init__(self, *_):
        self.seed = None

    def manual_seed(self, s):
        self.seed = s
        return self


torch.Generator = Gen
torch.bfloat16 = "bf16"
torch.cuda = types.SimpleNamespace(empty_cache=lambda: None, is_available=lambda: True)
sys.modules["torch"] = torch
from studio import art, artpipe, charlora, projects, style  # noqa: E402


class ModularOut:                       # a modular pipeline's state: images as a key, not an attribute
    def __init__(self, img):
        self.values = {"images": [img]}

    def __getitem__(self, k):
        return self.values[k]


class FakeAnima:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return ModularOut(Image.new("RGB", (kw["width"], kw["height"]), (200, 120, 160)))


pipe = FakeAnima()
loads = []
art._load_anima = lambda m: (loads.append(m["repo"]), pipe)[1]
real_downloaded = art.downloaded
art.downloaded = lambda mid: True

# the list, labels, repos and download check
assert art.MODELS["anima"]["repo"] == "circlestone-labs/Anima-Base-v1.0-Diffusers"
assert art.MODELS["anima_aesthetic"]["repo"] == "CalamitousFelicitousness/Anima-1.0-Aesthetic-Diffusers"
assert art.is_anima("anima_aesthetic") and not art.is_anima("noobai")
assert [m["id"] for m in art.status()["models"] if art.is_anima(m["id"])] == ["anima", "anima_aesthetic"]
hub = Path(tempfile.mkdtemp())
os.environ["HF_HOME"] = str(hub)
snap = hub / "hub" / "models--circlestone-labs--Anima-Base-v1.0-Diffusers" / "snapshots" / "abc"
(snap / "transformer").mkdir(parents=True)
assert not real_downloaded("anima")
(snap / "transformer" / "diffusion_pytorch_model.safetensors").write_bytes(b"x")
assert real_downloaded("anima")

name = projects.create("ani")
projects.save_settings(name, {"art_model": "anima_aesthetic"})
said = []
files = art.generate(name, "1girl, silver hair, white dress", style="rpg_portrait", width=1000, height=1400,
                     count=2, seed=5, progress=said.append)
assert len(files) == 2 and loads == [art.MODELS["anima_aesthetic"]["repo"]], (files, loads)
kw = pipe.calls[0]
assert kw["width"] == 992 and kw["height"] == 1392 and kw["num_inference_steps"] == 30 and kw["guidance_scale"] == 4.5
assert "1girl, silver hair" in kw["prompt"] and "masterpiece, best quality" in kw["prompt"], kw["prompt"]
assert "worst quality" in kw["negative_prompt"] and kw["generator"].seed == 5 and pipe.calls[1]["generator"].seed == 6
meta = json.loads((projects.pdir(name) / "art" / (files[0] + ".json")).read_text())
assert meta["model"] == "anima_aesthetic" and Image.open(projects.pdir(name) / "art" / files[0]).size == (992, 1392)

# SDXL-only features get a clear message, not a crash deep in diffusers
for call, what in ((lambda: art.generate(name, "x", init_image=b"png"), "img2img"),
                   (lambda: art._load("inpaint", "anima_aesthetic"), "inpainting"),
                   (lambda: style.train(name), "game-style training")):
    try:
        call()
        raise AssertionError(what + " wasn't refused")
    except RuntimeError as e:
        assert what in str(e) and "NoobAI" in str(e), str(e)
charlora.for_characters = lambda n, c, arch=None: [{"name": "Kaguya", "weight": 0.8}] if arch == "sdxl" else []
try:
    art.generate(name, "kaguya", characters=["Kaguya"])
    raise AssertionError("SDXL character LoRA on Anima wasn't refused")
except RuntimeError as e:
    assert "SDXL character LoRAs (Kaguya)" in str(e) and "NoobAI" in str(e), str(e)

# Qwen's LoRA search names the family it searched (the SDXL LoRA flow itself is unchanged)
import studio.web as web  # noqa: E402
web.enabled = lambda: True
artpipe.search_civitai = lambda q, get=None, bases=None: [{"n": 1, "name": "Kaguya", "version": "v1", "base": "Illustrious",
                                               "downloads": 10, "file_mb": 200, "triggers": ["kaguya"]}]
out = artpipe.t_lorasearch(name, "kaguya shinomiya", {"images": [], "get": None})
assert out.startswith("LORASEARCH") and "Anima candidates" in out and "Kaguya" in out, out
projects.save_settings(name, {"art_model": "noobai"})
out = artpipe.t_lorasearch(name, "kaguya shinomiya", {"images": [], "get": None})
assert "SDXL-family candidates" in out and "Kaguya" in out
print("ALL ANIMA TESTS PASSED")
