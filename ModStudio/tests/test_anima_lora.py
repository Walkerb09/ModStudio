"""Anima LoRAs: spotting them, layer-name mapping (ComfyUI + kohya spellings), the check command, choosing which
LoRAs apply, trigger words, Civitai filtering. Fake .safetensors files, no torch. Run: python3 tests/test_anima_lora.py"""
import json
import os
import struct
import sys
import tempfile
import types
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
torch = types.ModuleType("torch")


class Gen:
    def manual_seed(self, s):
        self.seed = s
        return self


torch.Generator = lambda *_: Gen()
torch.cuda = types.SimpleNamespace(empty_cache=lambda: None, is_available=lambda: True)
sys.modules["torch"] = torch
from studio import anima_lora as al, art, artpipe, charlora, projects  # noqa: E402


def fake_safetensors(path, shapes, meta=None):
    h, off = {}, 0
    for k, shp in shapes.items():
        n = 2
        for d in shp:
            n *= d
        h[k] = {"dtype": "F16", "shape": list(shp), "data_offsets": [off, off + n]}
        off += n
    if meta:
        h["__metadata__"] = meta
    hb = json.dumps(h).encode()
    with open(path, "wb") as f:
        f.write(struct.pack("<Q", len(hb)) + hb + b"\0" * off)
    return path


def comfy_lora(path, blocks=28, r=4):
    sh = {}
    for i in range(blocks):
        for att in ("self_attn", "cross_attn"):
            for p in ("q_proj", "k_proj", "v_proj", "output_proj"):
                b = f"diffusion_model.blocks.{i}.{att}.{p}"
                sh[b + ".lora_A.weight"], sh[b + ".lora_B.weight"] = (r, 2048), (2048, r)
        for p in ("layer1", "layer2"):
            b = f"diffusion_model.blocks.{i}.mlp.{p}"
            sh[b + ".lora_A.weight"], sh[b + ".lora_B.weight"] = (r, 2048), (2048, r)
    sh["diffusion_model.llm_adapter.blocks.0.self_attn.q_proj.lora_A.weight"] = (r, 1024)   # text side: skipped
    sh["diffusion_model.llm_adapter.blocks.0.self_attn.q_proj.lora_B.weight"] = (1024, r)
    return fake_safetensors(path, sh)


def kohya_lora(path, r=8):
    sh = {}
    for i in range(28):
        for p in ("q_proj", "k_proj"):
            b = f"lora_unet_blocks_{i}_self_attn_{p}"
            sh[b + ".lora_down.weight"], sh[b + ".lora_up.weight"], sh[b + ".alpha"] = (r, 2048), (2048, r), ()
    return fake_safetensors(path, sh, {"ss_base_model_version": "anima_base_v1"})


def sdxl_lora(path):
    sh = {}
    for i in range(4):
        b = f"lora_unet_input_blocks_{i}_1_transformer_blocks_0_attn2_to_k"
        sh[b + ".lora_down.weight"], sh[b + ".lora_up.weight"] = (8, 2048), (640, 8)
    sh["lora_te2_text_model_encoder_layers_0_mlp_fc1.lora_down.weight"] = (8, 1280)
    sh["lora_te2_text_model_encoder_layers_0_mlp_fc1.lora_up.weight"] = (5120, 8)
    return fake_safetensors(path, sh)


# mapping rules (diffusers' Cosmos 2.0 renames)
assert al.to_diffusers("blocks.3.self_attn.q_proj") == "transformer_blocks.3.attn1.to_q"
assert al.to_diffusers("blocks.27.cross_attn.output_proj") == "transformer_blocks.27.attn2.to_out.0"
assert al.to_diffusers("blocks.0.mlp.layer1") == "transformer_blocks.0.ff.net.0.proj"
assert al.to_diffusers("blocks.0.adaln_modulation_mlp.2") == "transformer_blocks.0.norm3.linear_2"
model_names = [al.to_diffusers(n) for n in al.expected_layers()]

comfy = comfy_lora(TMP / "style.safetensors")
h, meta = al.header(comfy)
pairs, skipped, unmatched = al.match(list(h), model_names)
assert len(pairs) == 28 * 10 and len(skipped) == 1 and not unmatched, (len(pairs), skipped, unmatched[:3])
assert ("diffusion_model.blocks.5.cross_attn.v_proj", "transformer_blocks.5.attn2.to_v") in [(a, b) for a, b, _ in pairs]
kohya = kohya_lora(TMP / "kaguya.safetensors")
h2, meta2 = al.header(kohya)
p2, s2, u2 = al.match(list(h2), model_names)
assert len(p2) == 56 and not u2 and ("lora_unet_blocks_7_self_attn_k_proj", "transformer_blocks.7.attn1.to_k") in \
    [(a, b) for a, b, _ in p2] and all("alpha" in g for _, _, g in p2)
# a file already in diffusers' own naming maps too
p3, _, u3 = al.match(["transformer.transformer_blocks.2.attn1.to_q.lora_A.weight",
                      "transformer.transformer_blocks.2.attn1.to_q.lora_B.weight"], model_names)
assert [b for _, b, _ in p3] == ["transformer_blocks.2.attn1.to_q"] and not u3

# telling Anima, SDXL apart
assert al.looks_like_anima(list(h)) and al.looks_like_anima(list(h2), meta2)
sdxl = sdxl_lora(TMP / "sdxl.safetensors")
hs, ms = al.header(sdxl)
assert not al.looks_like_anima(list(hs), ms)
assert charlora.inspect(comfy)["arch"] == "anima" and charlora.inspect(kohya)["arch"] == "anima"
assert charlora.inspect(sdxl)["arch"] == "sdxl"
rep = al.check(str(comfy))
assert "maps onto Anima's model: 280" in rep and "text-side (skipped): 1" in rep and "unknown: 0" in rep, rep

# library: upload both kinds, enable them in an Anima project
name = projects.create("ani")
projects.save_settings(name, {"art_model": "anima_aesthetic"})
style = charlora.add("Watercolor", comfy, triggers="wtrclr style", weight=0.7, always=True, log=lambda *_: None)
kag_a = charlora.add("Kaguya", kohya, triggers="shinomiya kaguya", look="black hair, red eyes", weight=0.9,
                     log=lambda *_: None)
kag_x = charlora.add("Kaguya XL", sdxl, triggers="kaguya xl", log=lambda *_: None)
assert charlora.kind(style) == "anima" and charlora.kind(kag_x) == "sdxl" and style["always"]
for m in (style, kag_a, kag_x):
    charlora.set_enabled(name, m["slug"], True)

applied = []
al.apply = lambda pipe, loras, say=None: applied.append(loras) or []


class FakeAnima:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(images=[Image.new("RGB", (kw["width"], kw["height"]), (90, 90, 160))])


pipe = FakeAnima()
art._load_anima = lambda m: pipe
art.downloaded = lambda mid: True
said = []
art.generate(name, "1girl, smile", characters=["Kaguya"], seed=3, progress=said.append)
assert sorted(Path(f).parent.name for f, _ in applied[-1]) == ["kaguya", "watercolor"], applied[-1]
assert dict((Path(f).parent.name, w) for f, w in applied[-1]) == {"kaguya": 0.9, "watercolor": 0.7}
pr = pipe.calls[-1]["prompt"]
assert pr.startswith("shinomiya kaguya") and "black hair" in pr and "wtrclr style" in pr and "1girl, smile" in pr, pr
art.generate(name, "scenery, castle", seed=4, progress=said.append)     # no character: only the always-on style
assert [Path(f).parent.name for f, _ in applied[-1]] == ["watercolor"] and "shinomiya" not in pipe.calls[-1]["prompt"]
# only an SDXL LoRA for that character on Anima: clear message
charlora.set_enabled(name, kag_a["slug"], False)
try:
    art.generate(name, "x", characters=["Kaguya XL"])
    raise AssertionError("SDXL-only character on Anima wasn't refused")
except RuntimeError as e:
    assert "SDXL character LoRAs (Kaguya XL)" in str(e) and "Anima version" in str(e), str(e)
# an SDXL project never picks Anima LoRAs
assert [m["name"] for m in charlora.for_characters(name, ["Kaguya", "Kaguya XL"], arch="sdxl")] == ["Kaguya XL"]
assert charlora.always_on(name, "sdxl") == []

# Civitai search: Anima LoRAs on an Anima project, SDXL family otherwise
items = {"items": [
    {"id": 1, "name": "Kaguya", "stats": {"downloadCount": 9}, "modelVersions": [
        {"id": 11, "name": "anima", "baseModel": "Anima", "trainedWords": ["kaguya"], "images": [],
         "files": [{"name": "k_anima.safetensors", "sizeKB": 80000}]},
        {"id": 12, "name": "xl", "baseModel": "Illustrious", "trainedWords": ["kaguya"], "images": [],
         "files": [{"name": "k_xl.safetensors", "sizeKB": 200000}]}]}]}
get = lambda url, limit=0: json.dumps(items).encode()   # noqa: E731
assert [r["base"] for r in artpipe.search_civitai("kaguya", get=get, bases=artpipe.ANIMA_BASES)] == ["Anima"]
assert [r["base"] for r in artpipe.search_civitai("kaguya", get=get)] == ["Illustrious"]
import studio.web as web  # noqa: E402
web.enabled = lambda: True
out = artpipe.t_lorasearch(name, "kaguya", {"images": [], "get": get})
assert "Anima candidates" in out and "base Anima" in out, out
print("ALL ANIMA LORA TESTS PASSED")
