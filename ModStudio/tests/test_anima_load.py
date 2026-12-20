"""Loading Anima: Base from the official modular pipeline, Aesthetic on Base's pipeline with its transformer
swapped in, downloads and clear errors. Stand-in diffusers, no GPU. Run: python3 tests/test_anima_load.py"""
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
torch = types.ModuleType("torch")
torch.bfloat16 = "bf16"
torch.cuda = types.SimpleNamespace(empty_cache=lambda: None)
sys.modules["torch"] = torch
log = []


class Pipe:
    def __init__(self, repo):
        self.repo, self.components = repo, {"transformer": "base-transformer"}

    def load_components(self, torch_dtype=None):
        log.append(("components", self.repo, torch_dtype))

    def update_components(self, **kw):
        self.components.update(kw)

    def to(self, dev):
        self.dev = dev
        return self


def modular_from_pretrained(repo, **kw):
    log.append(("pipeline", repo))
    if "CalamitousFelicitousness" in repo:     # what the real error was: an SD.Next-only pipeline class
        raise AttributeError("module diffusers has no attribute AnimaTextToImagePipeline")
    return Pipe(repo)


def transformer_from_pretrained(repo, subfolder=None, torch_dtype=None):
    log.append(("transformer", repo, subfolder, torch_dtype))
    return f"transformer-from-{repo}"


diffusers = types.ModuleType("diffusers")
diffusers.__version__ = "0.39.0"
diffusers.ModularPipeline = types.SimpleNamespace(from_pretrained=modular_from_pretrained)
diffusers.AnimaModularPipeline = object
diffusers.CosmosTransformer3DModel = types.SimpleNamespace(from_pretrained=transformer_from_pretrained)
sys.modules["diffusers"] = diffusers
from studio import art  # noqa: E402

BASE, AES = art.MODELS["anima"]["repo"], art.MODELS["anima_aesthetic"]["repo"]

# Base: the official pipeline, nothing swapped
p = art._load_anima(art.MODELS["anima"])
assert p.repo == BASE and p.components["transformer"] == "base-transformer" and p.dev == "cuda"
assert ("pipeline", AES) not in log

# Aesthetic: Base's pipeline (never the SD.Next one) + Aesthetic's transformer folder
log.clear()
p = art._load_anima(art.MODELS["anima_aesthetic"])
assert log[0] == ("pipeline", BASE) and ("transformer", AES, "transformer", "bf16") in log, log
assert p.components["transformer"] == f"transformer-from-{AES}" and p.repo == BASE

# downloads: Aesthetic fetches Base first, then only its own transformer folder
hub = Path(tempfile.mkdtemp())
os.environ["HF_HOME"] = str(hub)
fetched = []


def fake_snapshot(repo, allow_patterns=None, token=None, ignore_patterns=None):
    fetched.append((repo, allow_patterns))
    d = hub / "hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / "x" / "transformer"
    d.mkdir(parents=True, exist_ok=True)
    (d / "diffusion_pytorch_model.safetensors").write_bytes(b"x")


sys.modules["huggingface_hub"] = types.SimpleNamespace(snapshot_download=fake_snapshot)
assert not art.downloaded("anima_aesthetic")
art.download("anima_aesthetic", log=lambda *_: None)
assert fetched == [(BASE, None), (AES, ["transformer/*"])], fetched
assert art.downloaded("anima") and art.downloaded("anima_aesthetic")
fetched.clear()
art.download("anima_aesthetic", log=lambda *_: None)          # Base already there: not fetched again
assert fetched == [(AES, ["transformer/*"])]

# errors: old diffusers says to upgrade; a bad Aesthetic transformer says Base still works
del diffusers.AnimaModularPipeline
diffusers.ModularPipeline = types.SimpleNamespace(from_pretrained=lambda r, **k: (_ for _ in ()).throw(
    ValueError("unknown pipeline")))
try:
    art._load_anima(art.MODELS["anima"])
    raise AssertionError("no error")
except RuntimeError as e:
    assert "diffusers 0.39.0" in str(e) and "pip install -U diffusers" in str(e), str(e)
diffusers.AnimaModularPipeline = object
diffusers.ModularPipeline = types.SimpleNamespace(from_pretrained=modular_from_pretrained)
diffusers.CosmosTransformer3DModel = types.SimpleNamespace(from_pretrained=lambda *a, **k: (_ for _ in ()).throw(
    OSError("no transformer folder")))
try:
    art._load_anima(art.MODELS["anima_aesthetic"])
    raise AssertionError("no error")
except RuntimeError as e:
    assert "Anima 1.0 Base still works" in str(e) and "pip install" not in str(e), str(e)
print("ALL ANIMA LOADING TESTS PASSED")
