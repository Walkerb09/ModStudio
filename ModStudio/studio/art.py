"""Art tab: sprites, portraits, icons, textures with SDXL (+ optional pixel-art LoRA), img2img restyle of
existing game art, background removal, pixel snapping, palette reduction, and RPG Maker MV/MZ image
encryption so new art drops straight into encrypted games."""
import io
import os
import json
import re
import threading
import time
from pathlib import Path

from . import config, projects

_pipes = {}          # {"model": id, "txt": pipeline, "img": pipeline}
_lock = threading.Lock()

# Image models. Each brings the settings its makers recommend; prompts are adjusted to match.
MODELS = {
    "sdxl": {
        "label": "SDXL base (general, pixel-art LoRA)",
        "repo": config.ART_MODEL,
        "variant": "fp16",
        "allow": ["model_index.json", "*/*.json", "*/*fp16.safetensors", "tokenizer*/*"],
        "steps": 30, "cfg": 6.0, "sampler": None, "pixel_lora": True,
        "quality": "", "negative": "blurry, jpeg artifacts, watermark, text, signature, extra limbs, deformed, "
                                   "lowres, cropped",
        "prompt_hint": "Write prompts as plain descriptive English.",
    },
    "noobai": {
        "label": "NoobAI-XL 1.1 Epsilon (anime)",
        "repo": "Laxhar/noobai-XL-1.1",          # epsilon-prediction (the V-pred builds are separate repos)
        "variant": None,
        # the diffusers folders only, not the duplicate single-file checkpoint
        "allow": ["model_index.json", "unet/*", "vae/*", "text_encoder/*", "text_encoder_2/*", "tokenizer/*",
                  "tokenizer_2/*", "scheduler/*"],
        # settings and tags from the NoobAI-XL model card (Euler a, 25-30 steps, CFG 5-6, ~1024x1024 area)
        "steps": 28, "cfg": 5.5, "sampler": "euler_a", "pixel_lora": False,
        "quality": "masterpiece, best quality, newest, absurdres, highres",
        "negative": "worst quality, old, early, low quality, lowres, signature, username, logo, bad hands, "
                    "mutated hands, mammal, anthro, furry, ambiguous form, feral, semi-anthro, watermark, text",
        "prompt_hint": "This is an anime model trained on Danbooru and e621 tags: write prompts as comma-separated "
                       "tags in this order: count (1girl/1boy/2girls), character, series, then appearance, "
                       "clothing, pose, expression, framing and background (e.g. '1girl, silver hair, long hair, "
                       "white dress, smile, upper body, looking at viewer, simple background').",
    },
    "animagine": {
        "label": "Animagine XL 4.0 (anime)",
        "repo": "cagliostrolab/animagine-xl-4.0",
        "variant": None,
        "allow": ["model_index.json", "unet/*", "vae/*", "text_encoder/*", "text_encoder_2/*", "tokenizer/*",
                  "tokenizer_2/*", "scheduler/*"],
        # settings and tags from the Animagine XL 4.0 model card
        "steps": 28, "cfg": 5.0, "sampler": "euler_a", "pixel_lora": False,
        "quality": "masterpiece, high score, great score, absurdres",
        "negative": "lowres, bad anatomy, bad hands, text, error, missing finger, extra digits, fewer digits, cropped, "
                    "worst quality, low quality, low score, bad score, average score, signature, watermark, "
                    "username, blurry",
        "prompt_hint": "This is an anime model trained on Danbooru tags: write prompts as comma-separated tags, "
                       "subject first (e.g. '1girl, silver hair, long hair, white dress, smile, upper body, "
                       "looking at viewer, simple background').",
    },
    "realvis": {
        "label": "RealVisXL 5.0 (semi-realistic / 3D render)",
        "repo": "SG161222/RealVisXL_V5.0",
        "variant": None,
        # the diffusers folders only: the repo also holds 7 GB + 14 GB single-file copies of the same model
        "allow": ["model_index.json", "unet/*", "vae/*", "text_encoder/*", "text_encoder_2/*", "tokenizer/*",
                  "tokenizer_2/*", "scheduler/*"],
        "steps": 30, "cfg": 5.0, "sampler": "dpmpp_2m_karras", "pixel_lora": False,
        "quality": "high quality, detailed, sharp focus",
        "negative": "face asymmetry, eyes asymmetry, deformed eyes, deformed, bad anatomy, bad hands, extra limbs, "
                    "blurry, lowres, jpeg artifacts, watermark, text, signature, cartoon, anime, sketch",
        "prompt_hint": "Semi-realistic model: describe the image in plain English (who, outfit, pose, place, lighting). "
                       "For a 3D-game CG look add '3d render, cg, glossy skin, dramatic lighting'.",
    },
}
# Anima (CircleStone Labs + Comfy Org): a 2B Cosmos-Predict2 model with a Qwen3 text encoder, not SDXL. Text-to-image
# only here, with Anima LoRAs (anima_lora.py): SDXL LoRAs, IP-Adapter style references, ControlNet layouts, img2img and inpainting don't fit it.
# CircleStone Labs Non-Commercial License (the weights; generated images may be used for anything).
_ANIMA_COMMON = {
    "family": "anima", "variant": None, "allow": None, "weights": "transformer/*.safetensors",
    "steps": 30, "cfg": 4.5, "sampler": None, "pixel_lora": False,
    "quality": "masterpiece, best quality",
    "negative": "worst quality, low quality, blurry, jpeg artifacts, watermark, signature, text, bad anatomy, "
                "bad hands",
    "prompt_hint": "Anima (anime / illustration): write lowercase Danbooru-style tags with spaces instead of "
                   "underscores (e.g. '1girl, silver hair, long hair, white dress, smile, upper body, looking at "
                   "viewer'), plain English sentences, or both. Artist tags need an @ prefix. It takes Anima LoRAs "
                   "(Civitai base model 'Anima'; LORASEARCH finds them on an Anima project), not SDXL ones, and draws "
                   "new images from a prompt only: no img2img, inpainting or pose/line-art layouts (switch the "
                   "project to NoobAI for those).",
}
MODELS["anima"] = dict(_ANIMA_COMMON, label="Anima 1.0 Base (anime, text-to-image only)",
                       repo="circlestone-labs/Anima-Base-v1.0-Diffusers")
# The Aesthetic diffusers conversion is packaged for SD.Next (its model_index.json names a pipeline diffusers doesn't
# have), so it runs on the official Base pipeline with only its fine-tuned transformer weights swapped in.
MODELS["anima_aesthetic"] = dict(_ANIMA_COMMON, label="Anima 1.0 Aesthetic (anime, text-to-image only)",
                                 repo="CalamitousFelicitousness/Anima-1.0-Aesthetic-Diffusers",
                                 allow=["transformer/*"], base="anima")


def is_anima(mid):
    return MODELS.get(mid, {}).get("family") == "anima"


def anima_only_txt(mid, what):
    """Raise a clear message when an SDXL-only feature meets an Anima project."""
    if is_anima(mid):
        raise RuntimeError(f"{MODELS[mid]['label']} can't do {what}: it only draws new images from a prompt. Switch "
                           "this project to NoobAI-XL (Art tab, or ARTMODEL noobai) for that.")


STYLE = {
    "pixel": "pixel art, clean pixels, limited palette, game sprite, crisp edges",
    "rpg_portrait": "anime style character portrait, bust shot, game dialogue face art, clean lineart",
    "icon": "game item icon, centered, simple background, bold readable silhouette",
    "texture": "seamless tileable game texture, top-down, even lighting",
    "painted": "painterly fantasy game concept art, detailed",
    "none": "",
}
STYLE_TAGS = {      # the same styles as Danbooru-style tags, for anime models
    "pixel": "pixel art, chibi, simple background",
    "rpg_portrait": "portrait, upper body, looking at viewer, simple background",
    "icon": "no humans, still life, simple background, white background, centered",
    "texture": "no humans, scenery, texture",
    "painted": "painterly, detailed background",
    "none": "",
}
NEG = MODELS["sdxl"]["negative"]


def model_id(name=None):
    """The project's chosen image model (falls back to SDXL base)."""
    if name:
        try:
            m = projects.settings(name).get("art_model")
            if m in MODELS:
                return m
        except FileNotFoundError:
            pass
    return "sdxl"


def downloaded(mid):
    import os
    hub = Path(os.environ.get("HF_HOME", "/workspace/.cache/huggingface")) / "hub"
    snap = hub / ("models--" + MODELS[mid]["repo"].replace("/", "--")) / "snapshots"
    have = snap.exists() and any(snap.rglob(MODELS[mid].get("weights", "unet/*.safetensors")))
    return have and (not MODELS[mid].get("base") or downloaded(MODELS[mid]["base"]))


def download(mid, log=print):
    from huggingface_hub import snapshot_download
    m = MODELS[mid]
    if m.get("base") and not downloaded(m["base"]):
        log(f"{m['label']} runs on {MODELS[m['base']]['label']}'s pipeline: downloading that first")
        download(m["base"], log)
    log(f"Downloading {m['label']} ({m['repo']}" + (", its transformer only" if m.get("base") else "") + ") ...")
    snapshot_download(m["repo"], allow_patterns=m["allow"], token=config.HF_TOKEN or None,
                      ignore_patterns=["*.md", "*.png", "*.jpg", "*.json.bak"] if m["allow"] is None else None)
    log("Downloaded.")
    return mid


def _load(kind, mid="sdxl"):
    """kind: 'txt' or 'img'. One model on the GPU at a time; switching unloads the previous one."""
    with _lock:
        if _pipes.get("model") == mid and kind in _pipes:
            return _pipes[kind]
        import torch
        if _pipes.get("model") != mid:
            _pipes.clear()
            torch.cuda.empty_cache()
        m = MODELS[mid]
        if is_anima(mid):
            if kind != "txt":
                anima_only_txt(mid, {"img": "img2img (restyling an existing image)",
                                     "inpaint": "inpainting (repainting part of an image)"}.get(kind, kind))
            _pipes["txt"], _pipes["model"] = _load_anima(m), mid
            return _pipes["txt"]
        from diffusers import AutoPipelineForImage2Image, AutoPipelineForText2Image
        if "txt" not in _pipes:
            kw = dict(torch_dtype=torch.float16, use_safetensors=True)
            if m["variant"]:
                kw["variant"] = m["variant"]
            pipe = AutoPipelineForText2Image.from_pretrained(m["repo"], **kw)
            if m["sampler"] == "euler_a":
                from diffusers import EulerAncestralDiscreteScheduler
                pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(pipe.scheduler.config)
            elif m["sampler"] == "dpmpp_2m_karras":
                from diffusers import DPMSolverMultistepScheduler
                pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True,
                                                                         algorithm_type="dpmsolver++")
            if not _decide_offload():
                pipe.to("cuda")
            try:                                   # decode big images in tiles: the VAE's peak memory stays small
                pipe.enable_vae_tiling()
            except Exception:  # noqa: BLE001
                pass
            pipe._ms_has_pixel = False
            if m["pixel_lora"]:
                try:
                    pipe.load_lora_weights(config.ART_PIXEL_LORA, adapter_name="pixel")
                    pipe.set_adapters(["pixel"], adapter_weights=[0.0])
                    pipe._ms_has_pixel = True
                except Exception:  # noqa: BLE001
                    pass
            _pipes["txt"], _pipes["model"] = pipe, mid
        if kind == "img":
            _pipes["img"] = AutoPipelineForImage2Image.from_pipe(_pipes["txt"])
        if kind == "inpaint":                 # repaint only a masked area (manga effects); shares the model
            from diffusers import AutoPipelineForInpainting
            _pipes["inpaint"] = AutoPipelineForInpainting.from_pipe(_pipes["txt"])
        return _pipes[kind]


def _load_anima(m):
    """Anima through diffusers' modular pipeline (the official Base diffusers release). A model with a "base" (the
    Aesthetic conversion) loads the base's pipeline and swaps in its own fine-tuned transformer. Never runs code from
    a model repo (no trust_remote_code)."""
    import torch
    import diffusers
    ver = getattr(diffusers, "__version__", "?")
    repo = MODELS[m["base"]]["repo"] if m.get("base") else m["repo"]
    try:
        pipe = diffusers.ModularPipeline.from_pretrained(repo)
        pipe.load_components(torch_dtype=torch.bfloat16)
    except Exception as e:  # noqa: BLE001
        old = not hasattr(diffusers, "AnimaModularPipeline")
        raise RuntimeError(f"couldn't load Anima's pipeline from {repo} (diffusers {ver}): {str(e)[:300]}" + (
            ". This diffusers has no Anima support: /workspace/modstudio/venv/bin/python -m pip install -U diffusers, "
            "then supervisorctl restart modstudio" if old else "")) from None
    if m.get("base"):
        try:
            tr = diffusers.CosmosTransformer3DModel.from_pretrained(m["repo"], subfolder="transformer",
                                                                     torch_dtype=torch.bfloat16)
            pipe.update_components(transformer=tr)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"couldn't swap in {m['label']}'s weights from {m['repo']} (diffusers {ver}): "
                               f"{str(e)[:300]}. Anima 1.0 Base still works: pick it on the Art tab.") from None
    pipe.to("cuda")
    pipe._ms_has_pixel = False
    return pipe


def _images(out):
    """The images from a (classic or modular) pipeline's output."""
    for get in (lambda o: o.images, lambda o: o["images"], lambda o: o.get("images"), lambda o: o.values["images"]):
        try:
            v = get(out)
            if v:
                return v
        except Exception:  # noqa: BLE001
            continue
    if isinstance(out, (list, tuple)) and out:
        return list(out)
    raise RuntimeError("the image model returned no images")


def _generate_anima(name, mid, prompt, style, width, height, steps, guidance, seed, count, out_w, out_h, remove_bg,
                    colors, negative, characters, say):
    import torch
    m = MODELS[mid]
    from . import anima_lora, charlora
    chars = charlora.for_characters(name, characters, arch="anima")
    sdxl_only = [m["name"] for m in charlora.for_characters(name, characters, arch="sdxl")
                 if not any(a["name"].lower() == m["name"].lower() for a in chars)]
    if sdxl_only and not chars:
        anima_only_txt(mid, f"SDXL character LoRAs ({', '.join(sdxl_only)}); upload an Anima version of the LoRA, or")
    if sdxl_only:
        say("skipping SDXL LoRAs on Anima: " + ", ".join(sdxl_only))
    use = chars + [m for m in charlora.always_on(name, "anima") if m not in chars]
    from . import style as gstyle
    if gstyle.lora_for(name, mid)[0] or gstyle.ref_images(name)[0]:
        say("Anima: skipping this project's trained style / style reference images (they're made for SDXL models)")
    full = build_prompt(prompt, style, mid)
    trig = [t for m in use for t in charlora.prompt_tags(m, one=len(chars) == 1 and m in chars)]
    if trig:
        full = ", ".join(dict.fromkeys(trig)) + ", " + full
    neg = ", ".join(x for x in (negative, m["negative"]) if x)
    steps, guidance = int(steps or m["steps"]), float(guidance or m["cfg"])
    W, H = (max(512, min(1536, int(v))) // 16 * 16 for v in (width, height))
    if _pipes.get("model") != mid:
        say(f"loading the image model ({m['label']}); the first image takes 1-2 minutes")
    pipe = _load("txt", mid)
    anima_lora.apply(pipe, [(m["file"], m["weight"]) for m in use], say)
    seed = int(seed) if int(seed) >= 0 else int(time.time()) % 2**31
    d = projects.pdir(name) / "art"
    d.mkdir(exist_ok=True)
    files = []
    for i in range(int(count)):
        s_ = seed + i
        gen = torch.Generator("cuda").manual_seed(s_)
        say(f"image {i + 1}/{int(count)}: {steps} steps (Anima)")
        kw = dict(prompt=full, negative_prompt=neg, num_inference_steps=steps, guidance_scale=guidance,
                  width=W, height=H, generator=gen)
        img = _images(_oom_retry(lambda: pipe(**kw), say, None))[0]
        img = post(img, out_w, out_h, remove_bg, int(colors), pixel=(style == "pixel"))
        fn = _unique(d, s_)
        img.save(d / fn)
        (d / (fn + ".json")).write_text(json.dumps({"prompt": prompt, "style": style, "seed": s_, "model": mid,
                                                    "size": [W, H]}, ensure_ascii=False))
        files.append(fn)
    return files


def status():
    import os
    models = [{"id": k, "label": v["label"], "repo": v["repo"], "downloaded": downloaded(k)} for k, v in MODELS.items()]
    if os.environ.get("MODSTUDIO_NO_ART"):
        return {"available": False, "error": "disabled on this GPU size", "models": models}
    try:
        import diffusers  # noqa: F401
        import torch
        return {"available": torch.cuda.is_available(), "loaded": _pipes.get("model"), "models": models,
                "model": config.ART_MODEL}
    except Exception as e:  # noqa: BLE001
        return {"available": False, "error": str(e), "models": models}


IP_REPO, IP_SUB, IP_WEIGHT = "h94/IP-Adapter", "sdxl_models", "ip-adapter_sdxl.bin"


def _set_ip_adapter(base, want, say=lambda *_: None):
    """Load the style-reference adapter when references are in use, unload it when not (the image-to-image
    pipeline shares the model, so it is rebuilt after either change)."""
    have = bool(base.__dict__.get("_ms_ip", False))
    if want and not have:
        say("loading the style-reference adapter (first time downloads ~4 GB)")
        from huggingface_hub import snapshot_download
        snapshot_download(IP_REPO, allow_patterns=[f"{IP_SUB}/{IP_WEIGHT}", f"{IP_SUB}/image_encoder/*"],
                          token=config.HF_TOKEN or None)
        base.load_ip_adapter(IP_REPO, subfolder=IP_SUB, weight_name=IP_WEIGHT)
        base._ms_ip = True
        _pipes.pop("_active", None)
        _pipes.pop("img", None)
        _pipes.pop("inpaint", None)
    elif not want and have:
        base.unload_ip_adapter()
        base._ms_ip = False
        _pipes.pop("_active", None)
        _pipes.pop("img", None)
        _pipes.pop("inpaint", None)


MAX_IMPORTED = 6


STACKED_STYLE_SCALE = 0.6


def _set_loras(base, style, lora_file, lora_scale, say=lambda *_: None, imported=None):
    """Pixel-art add-on (SDXL only), the project's trained game style and imported character LoRAs, each switched on
    or off per image."""
    loaded = base.__dict__.setdefault("_ms_loras", {})      # our bookkeeping, kept off the pipeline's own attributes
    imported = imported or []
    want = {"ic_" + m["slug"]: m for m in imported}
    extra = [k for k in loaded if k.startswith("ic_") and k not in want]
    while extra and len([k for k in loaded if k.startswith("ic_")]) + len(
            [k for k in want if k not in loaded]) > MAX_IMPORTED:
        k = extra.pop(0)
        base.delete_adapters(k)
        loaded.pop(k, None)
    for k, m in want.items():
        sig = f"{m['file']}:{m.get('sha256', '')}"
        if loaded.get(k) != sig:
            if k in loaded:
                base.delete_adapters(k)
            say(f"loading the imported LoRA for {m['name']}")
            base.load_lora_weights(str(Path(m["file"]).parent), weight_name=Path(m["file"]).name, adapter_name=k)
            loaded[k] = sig
            _pipes.pop("_active", None)
    if lora_file and loaded.get("gamestyle") != lora_file:
        if "gamestyle" in loaded:
            base.delete_adapters("gamestyle")
        say("loading the trained game style")
        base.load_lora_weights(str(Path(lora_file).parent), weight_name=Path(lora_file).name, adapter_name="gamestyle")
        loaded["gamestyle"] = lora_file
        _pipes.pop("_active", None)
    names, weights = [], []
    if base.__dict__.get("_ms_has_pixel", False):
        names.append("pixel")
        weights.append(1.0 if style == "pixel" and not lora_file else 0.0)   # the game's own style wins
    if "gamestyle" in loaded:
        names.append("gamestyle")
        weights.append(float(lora_scale) if lora_file else 0.0)
    for k in [k for k in loaded if k.startswith("ic_")]:
        names.append(k)
        weights.append(float(want[k]["weight"]) if k in want else 0.0)
    if names:
        base.set_adapters(names, adapter_weights=weights)
    return dict(zip(names, weights))


# --- long prompts: SDXL's text encoders only read 77 tokens; longer prompts are encoded in 75-token chunks and joined
# (the way ComfyUI / A1111 do it), so quality tags and late details aren't silently cut -------------------------------
CHUNK = 75
MAX_CHUNKS = 8


def _token_ids(tok, text):
    return list(tok(text or "", add_special_tokens=False, truncation=False)["input_ids"])


def _chunk_rows(ids, bos, eos, pad, n):
    """n rows of 77 tokens: [bos] + up to 75 ids + [eos] + padding."""
    rows = []
    for c in range(n):
        row = [bos] + list(ids[c * CHUNK:(c + 1) * CHUNK]) + [eos]
        rows.append(row + [pad] * (CHUNK + 2 - len(row)))
    return rows


def prompt_tokens(pipe, text):
    return len(_token_ids(pipe.tokenizer, text))


def encode_long(pipe, prompt, negative):
    """SDXL prompt embeddings for prompts longer than 77 tokens (both text encoders, penultimate layer like diffusers;
    pooled embedding from the first chunk). -> kwargs for the pipeline call."""
    import math

    import torch
    toks = [pipe.tokenizer, pipe.tokenizer_2]
    encs = [pipe.text_encoder, pipe.text_encoder_2]
    ids_p = [_token_ids(t, prompt) for t in toks]
    ids_n = [_token_ids(t, negative) for t in toks]
    n = min(MAX_CHUNKS, max(1, max(math.ceil(len(x) / CHUNK) for x in ids_p + ids_n)))

    def enc(ids_list):
        embs, pooled = [], None
        for tok, te, ids in zip(toks, encs, ids_list):
            pad = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id
            rows = torch.tensor(_chunk_rows(ids, tok.bos_token_id, tok.eos_token_id, pad, n), device=te.device)
            out = te(rows, output_hidden_states=True)
            h = out.hidden_states[-2]
            embs.append(h.reshape(1, n * h.shape[1], h.shape[-1]))
            if te is pipe.text_encoder_2:
                pooled = out[0][0:1]
        return torch.cat(embs, dim=-1), pooled
    with torch.no_grad():
        pe, pp = enc(ids_p)
        ne, npp = enc(ids_n)
    dt = pipe.text_encoder_2.dtype
    return {"prompt_embeds": pe.to(dt), "pooled_prompt_embeds": pp.to(dt),
            "negative_prompt_embeds": ne.to(dt), "negative_pooled_prompt_embeds": npp.to(dt)}


ANIME = ("noobai", "animagine")
HIRES_SCALE, HIRES_STRENGTH = 1.5, 0.35


def hires_on(name, mid, style, init_image, width, height):
    """A second, upscaled pass (the "hires fix" anime workflows use): sharper eyes, hair and lines."""
    v = str(projects.settings(name).get("art_hires", "auto")).lower()
    if v in ("off", "0", "false", "no") or init_image is not None or style == "pixel":
        return False
    if v in ("on", "1", "true", "yes"):
        return True
    return mid in ANIME and max(int(width), int(height)) <= 1280


def build_prompt(prompt, style, mid):
    m = MODELS[mid]
    style_text = (STYLE_TAGS if mid != "sdxl" else STYLE).get(style, "")
    return ", ".join(x for x in (prompt, style_text, m["quality"]) if x)


def generate(name, prompt, style="pixel", width=1024, height=1024, steps=None, guidance=None, seed=-1, count=1,
             init_image=None, strength=0.55, out_w=None, out_h=None, remove_bg=False, colors=0, negative="",
             model=None, progress=None, characters=None, check=None, check_tries=None, layout_spec=None, plain=False):
    """plain=True: the base model alone (no trained LoRA, no style references, no trigger words), e.g. for a
    character training set that shouldn't carry one game's style."""
    say = progress or (lambda *_: None)
    mid = model if model in MODELS else model_id(name)
    if not downloaded(mid):
        raise RuntimeError(f"{MODELS[mid]['label']} isn't downloaded yet (Art tab > Download)")
    if is_anima(mid):
        if init_image is not None:
            anima_only_txt(mid, "img2img (restyling an existing image)")
        if layout_spec and layout_spec.get("layout"):
            say("Anima: pose / line-art layouts need NoobAI; drawing from the prompt alone")
        return _generate_anima(name, mid, prompt, style, width, height, steps, guidance, seed, count, out_w, out_h,
                               remove_bg, colors, negative, characters, say)
    import torch
    from PIL import Image
    m = MODELS[mid]
    steps = int(steps or m["steps"])
    guidance = float(guidance or m["cfg"])
    from . import style as gstyle
    prompt, dropped = gstyle.drop_conflicts(name, mid, prompt, characters)
    if dropped:
        say("left out of the prompt (they'd override the trained characters): " + ", ".join(dropped))
    full = build_prompt(prompt, style, mid)
    prefix = "" if plain else gstyle.prompt_prefix(name, mid, characters)
    if prefix:
        full = prefix + ", " + full
    lora_file, lora_scale = (None, 0) if plain else gstyle.lora_for(name, mid)
    from . import charlora
    imported = charlora.for_characters(name, characters, arch="sdxl")
    if charlora.for_characters(name, characters, arch="anima"):
        say("skipping Anima LoRAs: this project draws with an SDXL-family model")
    if imported:
        say("imported character LoRA: " + ", ".join(f"{m['name']} ({m['weight']:g})" for m in imported))
        if lora_file and lora_scale > STACKED_STYLE_SCALE:
            # two LoRAs pulling the same face and body at full strength is what makes them morph: the imported one
            # carries the character, the game style only needs to carry the look of the art
            lora_scale = STACKED_STYLE_SCALE
            say(f"game style at {lora_scale:g} with the imported character LoRA (both at full strength distort bodies)")
    refs, ref_strength = ([], 0) if plain else gstyle.ref_images(name)
    if refs and (lora_file or imported) and characters:
        refs = []      # the trained style already covers the look; references would tint the characters' colours
        say("trained style + characters: skipping the style reference images so colours stay the characters' own")
    neg = ", ".join(x for x in (negative, m["negative"]) if x)
    gen = torch.Generator("cuda")
    seed = int(seed) if int(seed) >= 0 else int(time.time()) % 2**31
    files = []
    if _pipes.get("model") != mid:
        say(f"loading the image model ({MODELS[mid]['label']}); the first image takes 1-2 minutes")
    base = _load("txt", mid)
    _set_ip_adapter(base, bool(refs), say)
    _set_loras(base, style, lora_file, lora_scale, say, imported)
    if refs:
        base.set_ip_adapter_scale(gstyle.instantstyle_scale(ref_strength))
        say(f"matching the style of {len(refs)} reference image(s)")
    if init_image is not None:
        pipe = _load("img", mid)
        init = Image.open(io.BytesIO(init_image)).convert("RGB")
        ow, oh = init.size
        out_w, out_h = out_w or ow, out_h or oh
        init = init.resize(_fit(ow, oh), Image.LANCZOS)
    else:
        pipe = base
    ctl = None
    if layout_spec and layout_spec.get("layout"):
        from . import layout as lay
        size = init.size if init_image is not None else (int(width), int(height))
        ctl = lay.prepare(name, layout_spec, size, say)
    if ctl:
        pipe = _controlnet_pipe(base, ctl["mode"], img2img=init_image is not None, say=say)
    pipe = _use(pipe, say)
    from . import artcheck
    checking = artcheck.enabled(name, check)
    tries = artcheck.tries(name, check_tries) if checking else 1
    d = projects.pdir(name) / "art"
    d.mkdir(exist_ok=True)
    for i in range(int(count)):
        add, avoid, attempts = "", "", []
        for a in range(tries):
            s_ = seed + i + 7919 * a
            gen.manual_seed(s_)
            total = int(steps if init_image is None else max(1, steps * float(strength)))
            tag = f"image {i + 1}/{int(count)}" + (f" (try {a + 1}/{tries})" if a else "")

            def on_step(p, step, t, kw_, _tag=tag, _total=total):
                if step % 7 == 0 or step + 1 == _total:
                    say(f"{_tag}: step {step + 1}/{_total}")
                return kw_
            ptext = artcheck.merge_tags(full, add) if add else full
            ntext = artcheck.merge_tags(neg, avoid) if avoid else neg
            kw = dict(prompt=ptext, negative_prompt=ntext,
                      num_inference_steps=int(steps), guidance_scale=float(guidance),
                      generator=gen, callback_on_step_end=on_step)
            try:                                  # longer than 77 tokens: encode it whole instead of cutting it off
                ntok = max(prompt_tokens(base, ptext), prompt_tokens(base, ntext))
                if ntok > CHUNK:
                    emb = encode_long(base, ptext, ntext)
                    kw.pop("prompt")
                    kw.pop("negative_prompt")
                    kw.update(emb)
                    if i == 0 and a == 0:
                        say(f"long prompt ({ntok} tokens): encoded in full instead of cut at 77")
            except Exception as e:  # noqa: BLE001
                kw.update(prompt=ptext, negative_prompt=ntext)
                for k_ in ("prompt_embeds", "pooled_prompt_embeds", "negative_prompt_embeds",
                           "negative_pooled_prompt_embeds"):
                    kw.pop(k_, None)
                say(f"  (long-prompt encoding failed: {str(e)[:120]}; using the normal 77-token prompt)")
            if refs:
                kw["ip_adapter_image"] = [refs]          # one adapter, several style images
            if ctl:
                kw.update(controlnet_conditioning_scale=ctl["scale"], control_guidance_end=ctl["end"])
            def _pass():
                if init_image is not None and ctl:
                    return pipe(image=init, control_image=ctl["image"], strength=float(strength), **kw).images[0]
                if init_image is not None:
                    return pipe(image=init, strength=float(strength), **kw).images[0]
                if ctl:
                    return pipe(image=ctl["image"], width=int(width), height=int(height), **kw).images[0]
                return pipe(width=int(width), height=int(height), **kw).images[0]
            raw = _oom_retry(_pass, say, pipe)
            res = None
            if checking:
                say(f"{tag}: Qwen is checking it against the request")
                try:
                    res = artcheck.check(name, raw, prompt, characters, tags_mode=(mid != "sdxl"))
                except Exception as e:  # noqa: BLE001
                    say(f"  (couldn't check: {e}; keeping images unchecked)")
                    checking, tries = False, 1
            attempts.append({"img": raw, "seed": s_, "check": res, "prompt": ptext, "kw": kw})
            if not res or res["ok"]:
                if res:
                    say(f"{tag}: passed ({res['score']:g}/10)")
                break
            say(f"{tag}: {res['score']:g}/10 - " + "; ".join(res["problems"][:4] or ["not what was asked"]))
            if a + 1 < tries:
                add = artcheck.merge_tags(add, res["add"])
                avoid = artcheck.merge_tags(avoid, res["avoid"])
                say(f"  retrying" + (f" with: {res['add']}" if res["add"] else "") +
                    (f" / avoiding: {res['avoid']}" if res["avoid"] else ""))
        best = max(attempts, key=lambda x: (x["check"] or {}).get("score", 10))
        if best["check"] and not best["check"]["ok"]:
            say(f"image {i + 1}: no try fully passed; keeping the best ({best['check']['score']:g}/10)")
        rej = d / "rejected"
        for x in attempts:
            if x is not best:
                rej.mkdir(exist_ok=True)
                fn = _unique(rej, x["seed"])
                x["img"].save(rej / fn)
                (rej / (fn + ".json")).write_text(json.dumps({"prompt": x["prompt"], "seed": x["seed"],
                                                                "check": x["check"]}, ensure_ascii=False))
        if hires_on(name, mid, style, init_image, width, height) and not (
                out_w and out_h and int(out_w) * int(out_h) <= best["img"].width * best["img"].height):
            try:
                import torch
                bw, bh = best["img"].size
                W, H = int(bw * HIRES_SCALE) // 8 * 8, int(bh * HIRES_SCALE) // 8 * 8
                say(f"image {i + 1}/{int(count)}: second pass at {W}x{H} for detail (hires fix)")
                up = best["img"].resize((W, H), Image.LANCZOS)
                k2 = {k_: v for k_, v in best["kw"].items() if k_ not in (
                    "image", "width", "height", "control_image", "controlnet_conditioning_scale",
                    "control_guidance_end", "strength")}
                gen.manual_seed(best["seed"])
                hp = _use(_load("img", mid), say)
                best["img"] = _oom_retry(lambda: hp(image=up, strength=HIRES_STRENGTH, **k2).images[0], say, hp)
            except Exception as e:  # noqa: BLE001
                try:
                    import torch
                    torch.cuda.empty_cache()
                except Exception:  # noqa: BLE001
                    pass
                say(f"  (second pass skipped: {str(e)[:120]}; keeping the first image)")
        if remove_bg:
            say(f"image {i + 1}/{int(count)}: removing the background")
        img = post(best["img"], out_w, out_h, remove_bg, int(colors), pixel=(style == "pixel"))
        fn = _unique(d, best["seed"])
        img.save(d / fn)
        meta = {"prompt": prompt, "style": style, "seed": best["seed"], "model": mid,
                "size": list(best["img"].size)}
        if ctl:
            meta["layout"] = {"ref": ctl["ref"], "mode": ctl["mode"], "strength": ctl["scale"]}
        if best["check"]:
            meta["check"] = best["check"]
            meta["tries"] = len(attempts)
        (d / (fn + ".json")).write_text(json.dumps(meta, ensure_ascii=False))
        files.append(fn)
    return files


def free_gpu(sound_too=False):
    """Give cached-but-unused GPU memory back (and the sound model, which isn't needed while drawing)."""
    import gc
    if sound_too:
        try:
            from . import sound
            sound.unload()
        except Exception:  # noqa: BLE001
            pass
    gc.collect()
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def _is_oom(e):
    return "out of memory" in str(e).lower() or type(e).__name__ == "OutOfMemoryError"


OFFLOAD_BELOW_MB = int(os.environ.get("MODSTUDIO_ART_OFFLOAD_BELOW_MB", "40000"))
_offload = {"on": None}


def _gpu_free_mb():
    try:
        import torch
        return torch.cuda.mem_get_info()[0] // (1024 * 1024)
    except Exception:  # noqa: BLE001
        return 10 ** 6


def _decide_offload():
    """Memory-saving mode: the image model's parts wait in system RAM and move onto the GPU only while they run
    (a few GB at a time instead of ~10-25 GB). On when Qwen leaves little room; MODSTUDIO_ART_OFFLOAD=on/off forces it."""
    if _offload["on"] is None:
        force = os.environ.get("MODSTUDIO_ART_OFFLOAD", "auto").lower()
        _offload["on"] = force in ("1", "on", "true") or (force not in ("0", "off", "false")
                                                          and _gpu_free_mb() < OFFLOAD_BELOW_MB)
    return _offload["on"]


def _use(p, say=lambda *_: None):
    """Ready a pipeline to run. In memory-saving mode, (re)attach the offload hooks when a different pipeline (they
    share the model's parts) or an adapter change used them last."""
    if not _offload["on"] or _pipes.get("_active") is p:
        return p
    if getattr(p, "controlnet", None) is not None:          # the ControlNet runs every step: keep it on the GPU
        p._exclude_from_cpu_offload = list(set(getattr(p, "_exclude_from_cpu_offload", []) or []) | {"controlnet"})
    if not _pipes.get("_said_offload"):
        say("memory-saving mode: the image model moves onto the GPU only while it draws (Qwen keeps its share)")
        _pipes["_said_offload"] = True
    p.enable_model_cpu_offload()
    _pipes["_active"] = p
    return p


def _oom_retry(fn, say=lambda *_: None, pipe=None):
    """Run a diffusion pass; if the GPU is out of memory, switch to memory-saving mode (or free what isn't
    needed) and try once more."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        if not _is_oom(e):
            raise
        if pipe is not None and not _offload["on"]:
            say("GPU memory was full: switching the image model to memory-saving mode and trying again")
            _offload["on"] = True
            free_gpu(sound_too=True)
            _use(pipe, say)
        else:
            say("GPU memory was full: freeing unused models and trying again")
        free_gpu(sound_too=True)
        try:
            return fn()
        except Exception as e2:  # noqa: BLE001
            if not _is_oom(e2):
                raise
            free_gpu()
            raise RuntimeError("The GPU is out of memory (Qwen uses most of it). Try a smaller size, turn off the "
                               "second pass (hires), or restart the studio (pkill -f studio.server) to clear it") from e2


def _controlnet_pipe(base, mode, img2img=False, say=lambda *_: None):
    """The loaded model + a layout ControlNet (shares everything with the base pipeline; the ControlNet stays
    cached on the GPU next to it)."""
    from . import layout as lay
    key = "cn:" + mode
    if key not in _pipes:
        for k in [k for k in _pipes if k.startswith("cn:")]:     # one ControlNet on the GPU at a time
            if _pipes.get("_active") is _pipes[k]:
                _pipes.pop("_active", None)
            _pipes.pop(k, None)
        free_gpu()
        say(f"loading the {lay.CONTROLNETS[mode]['label']}" +
            ("" if lay.downloaded(mode) else f" (downloading ~{lay.CONTROLNETS[mode]['gb']} GB first)"))
        _pipes[key] = lay.load_controlnet(mode, say).to("cuda")    # small, used every step: stays on the GPU
    pk = key + (":img" if img2img else ":txt")
    if pk not in _pipes:
        from diffusers import StableDiffusionXLControlNetImg2ImgPipeline, StableDiffusionXLControlNetPipeline
        cls = StableDiffusionXLControlNetImg2ImgPipeline if img2img else StableDiffusionXLControlNetPipeline
        _pipes[pk] = cls.from_pipe(base, controlnet=_pipes[key])
    return _pipes[pk]


def _unique(folder, seed):
    """Gallery file name: time-seed.png, with a counter if that name is taken (same seed in the same second)."""
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{seed}"
    fn, k = f"{stem}.png", 1
    while (folder / fn).exists():
        k += 1
        fn = f"{stem}-{k}.png"
    return fn


def _fit(w, h, target=1024):
    s = target / max(w, h)
    return max(64, int(w * s) // 8 * 8), max(64, int(h * s) // 8 * 8)


def post(img, out_w=None, out_h=None, remove_bg=False, colors=0, pixel=False):
    from PIL import Image
    img = img.convert("RGBA")
    if remove_bg:
        img = _remove_bg(img)
    if out_w and out_h:
        if pixel:
            # downscale with box filter, then keep hard edges
            img = img.resize((int(out_w), int(out_h)), Image.BOX)
        else:
            img = img.resize((int(out_w), int(out_h)), Image.LANCZOS)
    if colors and colors > 1:
        alpha = img.getchannel("A")
        q = img.convert("RGB").quantize(colors=colors, method=Image.Quantize.MEDIANCUT).convert("RGB")
        q.putalpha(alpha.point(lambda a: 255 if a > 127 else 0))
        img = q
    return img


def _remove_bg(img):
    try:
        from rembg import remove
        return remove(img)
    except Exception:  # noqa: BLE001 - fall back to keying the corner color
        from PIL import Image
        img = img.convert("RGBA")           # generated images are RGB: give them an alpha channel to key out
        px = img.load()
        w, h = img.size
        key = px[0, 0]
        tol = 40
        out = img.copy()
        op = out.load()
        for y in range(h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if abs(r - key[0]) < tol and abs(g - key[1]) < tol and abs(b - key[2]) < tol:
                    op[x, y] = (r, g, b, 0)
        return out


def _gen_size(w, h, target_px=1024 * 1024):
    """SDXL works best near 1 megapixel: keep the requested aspect ratio, multiples of 64."""
    import math
    w, h = max(1, int(w)), max(1, int(h))
    s = math.sqrt(target_px / (w * h))
    gw, gh = max(512, int(w * s) // 64 * 64), max(512, int(h * s) // 64 * 64)
    return min(gw, 1536), min(gh, 1536)


def make_for(name, spec, log=print):
    """Generate art for the Build chat's ART tool and put it where it belongs. spec keys:
    target ("sprite:<name>", a game path, or "art"), prompt, style, width, height, frames, transparent,
    reference (project path of an image to restyle), strength, colors, origin [x, y],
    layout (an original still for positioning), layout_mode (pose/lines), layout_strength, layout_flip, layout_scale,
    layout_pos.
    Returns a list of {"file": gallery file, "placed": path or None}."""
    from . import effects as fxmod
    target = (spec.get("target") or "art").strip()
    fx = spec.get("effects") or []
    if spec.get("source") and fx and not spec.get("prompt"):          # effects on an existing image only
        f = fxmod.apply(name, spec["source"], fx, spec.get("effect_mode") or "auto", spec.get("characters"), log)
        placed = place(name, f, target) if target != "art" else None
        return [{"file": f, "placed": placed, "check": None}]
    st = status()
    if not st.get("available"):
        raise RuntimeError("the image model isn't available on this machine: " + str(st.get("error", "")))
    from . import sprites
    p = projects.pdir(name)
    w, h = spec.get("width"), spec.get("height")
    if target.startswith("sprite:") and (not w or not h):
        known = sprites.game_sprites(p).get(target[7:].split("#")[0])
        if known:
            w, h = known["width"], known["height"]
    if spec.get("reference") and (not w or not h):
        from PIL import Image
        w, h = Image.open(io.BytesIO(read_game_image(name, spec["reference"]))).size
    w, h = int(w or 512), int(h or 512)
    style = spec.get("style") or "pixel"
    colors = int(spec.get("colors") if spec.get("colors") is not None else (32 if style == "pixel" else 0))
    init = read_game_image(name, spec["reference"]) if spec.get("reference") else None
    gw, gh = _gen_size(w, h)
    frames = max(1, min(8, int(spec.get("frames") or 1)))
    log(f"Art: {frames} image(s) {w}x{h} ({style}) for {target}")
    files = generate(name, spec.get("prompt", ""), style=style, width=gw, height=gh, steps=spec.get("steps"),
                     model=spec.get("model"), check=spec.get("check"),
                     seed=int(spec.get("seed", -1)), count=frames, init_image=init,
                     strength=float(spec.get("strength") or 0.55), out_w=w, out_h=h,
                     remove_bg=bool(spec.get("transparent", style in ("pixel", "icon", "rpg_portrait"))),
                     colors=colors, negative=spec.get("negative", ""), progress=log,
                     characters=spec.get("characters"),
                     layout_spec={k: spec.get(k) for k in ("layout", "layout_mode", "layout_strength", "layout_flip",
                                                           "layout_scale", "layout_pos", "layout_end")})
    if fx:
        files = [fxmod.apply(name, f"art/{f}", fx, spec.get("effect_mode") or "auto", spec.get("characters"), log)
                 for f in files]
    out = []
    for i, f in enumerate(files):
        placed = None
        if target.startswith("sprite:"):
            base = target.split("#")[0]
            placed = place(name, f, f"{base}#{i}")
        elif target != "art":
            rel = target if i == 0 else str(Path(target).with_name(f"{Path(target).stem}_{i}{Path(target).suffix}"))
            placed = place(name, f, rel)
        try:
            chk = json.loads((projects.pdir(name) / "art" / (f + ".json")).read_text(encoding="utf-8")).get("check")
        except (OSError, ValueError):
            chk = None
        out.append({"file": f, "placed": placed, "check": chk})
    if target.startswith("sprite:") and spec.get("origin"):
        sname = projects.safe_name(target[7:].split("#")[0])
        meta = projects.resolve(name, f"mod/sprites/{sname}/sprite.json")
        meta.write_text(json.dumps({"origin": [int(v) for v in spec["origin"]][:2]}))
    return out


# --- RPG Maker MV/MZ encrypted images (.rpgmvp / .png_) ----------------------
HEADER = bytes.fromhex("5250474d56000000000301000000000000")[:16]


def rpgm_encrypted_ext(game: Path):
    """".png_" (MZ) or ".rpgmvp" (MV) when the game's images are encrypted, else None."""
    game = Path(game)
    sysf = next((f for f in (game / "www" / "data" / "System.json", game / "data" / "System.json") if f.exists()), None)
    if not sysf:
        return None
    try:
        sysd = json.loads(sysf.read_text(encoding="utf-8-sig"))
    except ValueError:
        return None
    if not sysd.get("hasEncryptedImages"):
        from . import rpgm_crypto
        if not rpgm_crypto.enc_files(game, rpgm_crypto.IMG_EXT)[:1]:
            return None
    mz = (game / "js" / "rmmz_core.js").exists() or (game / "www" / "js" / "rmmz_core.js").exists()
    return ".png_" if mz else ".rpgmvp"


def rpgm_key(game: Path):
    """The key that really decrypts the game's files: System.json's when it works, else recovered from the encrypted
    images (some games remove the key or ship a fake one)."""
    from . import rpgm_crypto
    game = Path(game)
    return rpgm_crypto.key(game, game.parent if game.name == "game" else None)


def rpgm_decrypt(data: bytes, key: bytes) -> bytes:
    body = bytearray(data[16:])
    for i in range(min(16, len(body))):
        body[i] ^= key[i]
    return bytes(body)


def rpgm_encrypt(png: bytes, key: bytes) -> bytes:
    body = bytearray(png)
    for i in range(min(16, len(body))):
        body[i] ^= key[i]
    return HEADER + bytes(body)


def content_info(img):
    """How much real picture an image has: (visible fraction, colour spread). Blank, all-white, all-black or
    one-colour images (e.g. GameMaker hit-flash sprite copies) score ~0 on the spread."""
    from PIL import Image, ImageStat
    im = img.convert("RGBA")
    im.thumbnail((256, 256))
    alpha = im.getchannel("A")
    vis = sum(alpha.histogram()[32:]) / max(1, im.width * im.height)
    if vis <= 0:
        return 0.0, 0.0
    rgb = Image.new("RGB", im.size, (0, 0, 0))
    rgb.paste(im.convert("RGB"), (0, 0), alpha.point(lambda a: 255 if a >= 32 else 0))
    stat = ImageStat.Stat(rgb.convert("L"), mask=alpha.point(lambda a: 255 if a >= 32 else 0))
    hsv = ImageStat.Stat(im.convert("RGB").convert("HSV"), mask=alpha.point(lambda a: 255 if a >= 32 else 0))
    spread = max(stat.stddev[0], hsv.stddev[0] * 0.5, hsv.stddev[1] * 0.5)
    return vis, spread


def is_blank(img):
    vis, spread = content_info(img)
    return vis < 0.03 or spread < 8


def read_game_image(name, rel):
    """Return PNG bytes for a game image, decrypting RPG Maker files when needed. "path#crop=x,y,w,h" returns just
    that part (e.g. one face from an RPG Maker face sheet)."""
    if "#crop=" in rel:
        rel, _, box = rel.partition("#crop=")
        x, y, w, h = [int(v) for v in box.split(",")]
        from PIL import Image
        im = Image.open(io.BytesIO(read_game_image(name, rel))).crop((x, y, x + w, y + h))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()
    p = projects.pdir(name)
    f = projects.resolve(name, rel)
    data = f.read_bytes()
    if f.suffix.lower() in (".rpgmvp", ".png_"):
        key = rpgm_key(p / "game")
        if not key:
            raise RuntimeError("Encrypted RPG Maker image but no key in System.json")
        data = rpgm_decrypt(data, key)
    return data


def _game_case(game, rel):
    """Windows games ignore letter case ("Window.png" finds window.png). Reuse the game's real spelling of the path
    (also under www/ or Resources/), so a replacement lands on the original file instead of beside it."""
    for pre in ("", "www/", "Resources/"):
        cur, out = game / pre.rstrip("/") if pre else game, []
        parts = [x for x in rel.split("/") if x]
        for i, part in enumerate(parts):
            nxt = cur / part
            if not nxt.exists() and cur.is_dir():
                low = part.lower()
                hit = next((n.name for n in cur.iterdir() if n.name.lower() == low), None)
                if hit:
                    nxt = cur / hit
            if not nxt.exists():
                if i == len(parts) - 1 and out:          # a new file in an existing folder: keep the folder's case
                    out.append(part)
                    return "/".join(out)
                break
            out.append(nxt.name)
            cur = nxt
        else:
            return "/".join(out)
    return rel


def place(name, art_file, target_rel):
    """Copy an art file into the game.
    - "sprite:<name>" or "sprite:<name>#<frame>": a GameMaker sprite (mod/sprites, imported into data.win on export)
    - any other path: mod/files/<path>, encrypted for RPG Maker if the target is an encrypted image."""
    p = projects.pdir(name)
    src = p / "art" / Path(art_file).name
    if target_rel.startswith("sprite:"):
        sname, _, frame = target_rel[7:].partition("#")
        sname = projects.safe_name(sname.strip())
        d = projects.resolve(name, f"mod/sprites/{sname}")
        d.mkdir(parents=True, exist_ok=True)
        dst = d / f"{int(frame or 0)}.png"
        from PIL import Image
        Image.open(src).convert("RGBA").save(dst)
        return f"mod/sprites/{sname}/{dst.name}"
    target_rel = target_rel.lstrip("/")
    if target_rel.startswith("game/"):
        target_rel = target_rel[5:]
    target_rel = _game_case(p / "game", target_rel)
    if not (p / "game" / target_rel).parent.exists() and (p / "game" / "www" / target_rel).parent.exists():
        target_rel = "www/" + target_rel                  # RPG Maker MV keeps its files under www/
    elif not (p / "game" / target_rel).parent.exists() and (p / "game" / "Resources" / target_rel).parent.exists():
        target_rel = "Resources/" + target_rel            # Pixel Game Maker MV keeps its files under Resources/
    enc = rpgm_encrypted_ext(p / "game") if target_rel.lower().endswith(".png") else None
    if enc and re.search(r"(^|/)img/", target_rel):
        # the game's images are encrypted: it only loads the encrypted file, so write that one
        target_rel = target_rel[:-4] + enc
    dst = projects.resolve(name, "mod/files/" + target_rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    if dst.suffix.lower() in (".rpgmvp", ".png_"):
        key = rpgm_key(p / "game")
        if not key:
            raise RuntimeError("Target is encrypted but no key found in System.json")
        data = rpgm_encrypt(data, key)
    dst.write_bytes(data)
    return "mod/files/" + target_rel
