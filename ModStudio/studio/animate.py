"""Animate tab: short picture-to-picture animations with Wan 2.2 Image-to-Video (A14B, first + last frame).

You give it a START picture and an END picture (or the start again, for a seamless loop) and say what moves; Wan 2.2
makes the in-between frames. Your character LoRAs are NoobAI-XL (still-image) LoRAs, which a video model can't load,
so they work through the two pictures: make both with the LoRA in the Art tab and the character stays on-model at
both ends, with the motion filled in between.

Out of one animation (all kept in the project's anim/ folder):
- a looping video (.webm, VP9) for RPG Maker's Play Movie and cut-scenes,
- a sprite sheet (one row, or a grid) plus the single frames, at the size you ask (optionally background removed,
  palette reduced, pixel snapped); the sheet is also copied to the Art gallery so it can be Placed like any art,
- an animated GIF and WebP.

Speed: by default the Lightning LoRA (lightx2v, 4 steps) is used: about a minute for a 2 s animation on a 96 GB card.
"Best" runs the full 40 steps without it (slower, sometimes cleaner motion).

GPU: Wan 2.2 A14B is two 14B models (~57 GB in bf16). Qwen is paused while an animation runs and comes back after
(the same way style training does); the video model is unloaded at the end of each job.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, projects

BASE_REPO = "Wan-AI/Wan2.2-I2V-A14B-Diffusers"            # text encoder, VAE, scheduler, tokenizer (the official repo)
BASE_ALLOW = ["model_index.json", "scheduler/*", "tokenizer/*", "text_encoder/*", "vae/*"]
BF16_REPO = "ai-toolkit/Wan2.2-I2V-A14B-Diffusers-bf16"    # the two 14B experts in bf16 (57 GB instead of 115 GB fp32)
BF16_ALLOW = ["transformer/*", "transformer_2/*"]
LIGHTNING_REPO = "lightx2v/Wan2.2-Lightning"
LIGHTNING_DIR = "Wan2.2-I2V-A14B-4steps-lora-rank64-Seko-V1"
LIGHTNING_FILES = [f"{LIGHTNING_DIR}/high_noise_model.safetensors", f"{LIGHTNING_DIR}/low_noise_model.safetensors"]
FPS = 16                                                   # Wan 2.2 A14B makes 16 frames a second
SPRITE_FPS = 8                                             # sprite frames a second when the count is left on auto
MIN_FRAMES, MAX_FRAMES = 17, 81                            # 1 s .. 5 s; Wan wants 4k+1 frames
SIZES = {"small": 480 * 832, "hd": 720 * 1280}            # pixel area of the generated video
QUALITY = {"fast": {"steps": 4, "guidance": 1.0, "lightning": True},
           "best": {"steps": 40, "guidance": 3.5, "lightning": False}}
NEGATIVE = ("static picture, frozen, blurry, flicker, morphing face, deformed hands, extra fingers, extra limbs, "
            "melting, jpeg artifacts, text, watermark, subtitles, worst quality, low quality")
FORMATS = ("webm", "sheet", "gif", "webp")
NEED_GPU_MB = 34000                                        # one 14B expert on the GPU at a time (+ activations)
DISK_GB = 75

HINT = ("Say what MOVES between the two pictures, plainly: 'she blinks and her hair sways in the wind', 'he raises "
        "the sword over his head', 'the flame flickers, gentle idle breathing'. Keep it small: the two pictures "
        "already set how it starts and ends.")

_pipe = {}
_lock = threading.Lock()
_run_lock = threading.Lock()


# --- download ------------------------------------------------------------------------------------------------------
def _snap(repo):
    hub = Path(os.environ.get("HF_HUB_CACHE") or Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface"))
               / "hub")
    d = hub / ("models--" + repo.replace("/", "--")) / "snapshots"
    return sorted(d.iterdir(), key=lambda p: p.stat().st_mtime) if d.exists() else []


def _have(repo, *parts):
    return any(all((s / p).exists() for p in parts) for s in _snap(repo))


def downloaded():
    return (_have(BASE_REPO, "model_index.json", "vae", "text_encoder", "tokenizer", "scheduler")
            and _have(BF16_REPO, "transformer", "transformer_2"))


def lightning_downloaded():
    return _have(LIGHTNING_REPO, *LIGHTNING_FILES)


def _disk_free_gb():
    hub = Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface"))
    while not hub.exists() and hub != hub.parent:
        hub = hub.parent
    return shutil.disk_usage(hub).free / 1e9


def download(log=print):
    from huggingface_hub import hf_hub_download, snapshot_download
    if not downloaded() and _disk_free_gb() < DISK_GB:
        raise RuntimeError(f"The animation model needs about {DISK_GB} GB of disk and there's {_disk_free_gb():.0f} GB "
                           "free. Rent the instance with more disk (300 GB fits Qwen, the art model and this).")
    log(f"Downloading Wan 2.2 Image-to-Video: text encoder + VAE from {BASE_REPO} ...")
    snapshot_download(BASE_REPO, allow_patterns=BASE_ALLOW, token=config.HF_TOKEN or None)
    log(f"Downloading the two 14B video models (bf16, ~57 GB) from {BF16_REPO} ...")
    snapshot_download(BF16_REPO, allow_patterns=BF16_ALLOW, token=config.HF_TOKEN or None)
    log("Downloading the Lightning LoRA (4-step, ~2.5 GB) ...")
    for f in LIGHTNING_FILES:
        hf_hub_download(LIGHTNING_REPO, f, token=config.HF_TOKEN or None)
    log("Animation model ready.")


def status():
    try:
        import diffusers
        ok = hasattr(diffusers, "WanImageToVideoPipeline")
        err = "" if ok else f"diffusers {diffusers.__version__} has no WanImageToVideoPipeline (update diffusers)"
        if ok:
            import inspect
            if "last_image" not in inspect.signature(diffusers.WanImageToVideoPipeline.__call__).parameters:
                ok, err = False, f"diffusers {diffusers.__version__} can't animate to a last picture (update diffusers)"
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e)
    return {"available": ok, "downloaded": downloaded(), "lightning": lightning_downloaded(), "error": err,
            "hint": HINT, "disk_gb": DISK_GB, "sizes": list(SIZES), "quality": list(QUALITY),
            "fps": FPS, "min_s": round((MIN_FRAMES - 1) / FPS, 2), "max_s": round((MAX_FRAMES - 1) / FPS, 2)}


# --- loading -------------------------------------------------------------------------------------------------------
def _free_others(say):
    from . import art
    try:
        from . import sound
        sound.unload()
    except Exception:  # noqa: BLE001
        pass
    if art._pipes:
        say("freeing the image model while the video model works (it reloads when needed)")
        art._pipes.clear()
    art.free_gpu()


def _load(say=lambda *_: None):
    with _lock:
        if "pipe" in _pipe:
            return _pipe["pipe"]
        import torch
        from diffusers import AutoencoderKLWan, WanImageToVideoPipeline, WanTransformer3DModel
        from . import style
        base, bf16 = _snap(BASE_REPO)[-1], _snap(BF16_REPO)[-1]
        say("loading the video model (two 14B experts; first time takes a few minutes)")
        t1 = WanTransformer3DModel.from_pretrained(str(bf16), subfolder="transformer", torch_dtype=torch.bfloat16)
        t2 = WanTransformer3DModel.from_pretrained(str(bf16), subfolder="transformer_2", torch_dtype=torch.bfloat16)
        vae = AutoencoderKLWan.from_pretrained(str(base), subfolder="vae", torch_dtype=torch.float32)  # fp32: cleaner decode
        pipe = WanImageToVideoPipeline.from_pretrained(str(base), transformer=t1, transformer_2=t2, vae=vae,
                                                       torch_dtype=torch.bfloat16)
        pipe._ms_lightning = False
        if lightning_downloaded():
            try:
                pipe.load_lora_weights(LIGHTNING_REPO, weight_name=LIGHTNING_FILES[0], adapter_name="fast_high")
                pipe.load_lora_weights(LIGHTNING_REPO, weight_name=LIGHTNING_FILES[1], adapter_name="fast_low",
                                       load_into_transformer_2=True)
                pipe._ms_lightning = True
            except Exception as e:  # noqa: BLE001
                say(f"⚠ the Lightning LoRA didn't load ({e}); using the full 40 steps")
        free = style.gpu_free_mb()
        if free >= 80000:                       # the whole model fits: fastest
            pipe.to("cuda")
            say(f"video model on the GPU ({free // 1024} GB free)")
        else:                                   # one part on the GPU at a time, the rest waits in system RAM
            pipe.enable_model_cpu_offload()
            say(f"memory-saving mode: parts move onto the GPU as they run ({free // 1024} GB free)")
        _pipe["pipe"] = pipe
        return pipe


def unload():
    with _lock:
        if _pipe.pop("pipe", None) is not None:
            import gc
            gc.collect()
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass


def _set_speed(pipe, fast):
    if not getattr(pipe, "_ms_lightning", False):
        return False
    if fast:
        pipe.set_adapters(["fast_high", "fast_low"], adapter_weights=[1.0, 1.0])
        pipe.enable_lora()
    else:
        pipe.disable_lora()
    return fast


# --- pictures ------------------------------------------------------------------------------------------------------
def frames_for(seconds, loop=False):
    """Frame count for a length in seconds: Wan wants 4k+1 frames (a loop drops its last, repeated frame)."""
    n = int(round(float(seconds) * FPS)) + (1 if loop else 1)
    n = max(MIN_FRAMES, min(MAX_FRAMES, n))
    return (n - 1) // 4 * 4 + 1


def video_size(w, h, area):
    """Width/height for the video: the picture's shape, about `area` pixels, multiples of 16 (Wan's patch grid)."""
    import math
    ar = h / w
    hh = int(round(math.sqrt(area * ar))) // 16 * 16
    ww = int(round(math.sqrt(area / ar))) // 16 * 16
    return max(16, ww), max(16, hh)


def flatten(img, bg=(127, 127, 127)):
    """A transparent sprite on a flat grey (the video model takes RGB). Returns (rgb, had_alpha)."""
    from PIL import Image
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        if rgba.getchannel("A").getextrema()[0] < 250:
            flat = Image.new("RGB", rgba.size, bg)
            flat.paste(rgba, mask=rgba.getchannel("A"))
            return flat, True
    return img.convert("RGB"), False


def cover(img, w, h):
    """Scale to cover w x h and centre-crop (the end picture must match the start's size)."""
    from PIL import Image
    s = max(w / img.width, h / img.height)
    r = img.resize((max(w, round(img.width * s)), max(h, round(img.height * s))), Image.LANCZOS)
    x, y = (r.width - w) // 2, (r.height - h) // 2
    return r.crop((x, y, x + w, y + h))


def pick(n_have, n_want, loop):
    """Indices of n_want frames spread evenly over n_have (a loop never repeats the start at the end)."""
    n_want = max(1, min(int(n_want), n_have))
    if n_want == 1:
        return [0]
    if loop:
        return [int(i * n_have / n_want) for i in range(n_want)]
    return [round(i * (n_have - 1) / (n_want - 1)) for i in range(n_want)]


def fit(img, w, h):
    """Fit inside w x h keeping the shape, centred on a transparent canvas of exactly w x h."""
    from PIL import Image
    img = img.convert("RGBA")
    s = min(w / img.width, h / img.height)
    r = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
    c = Image.new("RGBA", (int(w), int(h)), (0, 0, 0, 0))
    c.paste(r, ((int(w) - r.width) // 2, (int(h) - r.height) // 2), r)
    return c


def sheet(frames, cols=0):
    """One sprite sheet: frames left to right, `cols` per row (0 = one row)."""
    from PIL import Image
    cols = len(frames) if not cols or cols <= 0 else min(int(cols), len(frames))
    rows = (len(frames) + cols - 1) // cols
    w, h = frames[0].size
    s = Image.new("RGBA", (w * cols, h * rows), (0, 0, 0, 0))
    for i, f in enumerate(frames):
        s.paste(f, ((i % cols) * w, (i // cols) * h))
    return s


def write_webm(frames, path, fps, alpha=False):
    """VP9 WebM (what RPG Maker MV/MZ movies use); alpha=True keeps transparency (yuva420p)."""
    tmp = Path(str(path) + ".frames")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for i, f in enumerate(frames):
        (f if alpha else f.convert("RGB")).save(tmp / f"{i:04d}.png")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(tmp / "%04d.png"),
           "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30", "-row-mt", "1",
           "-pix_fmt", "yuva420p" if alpha else "yuv420p", "-an", str(path)]
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if r.returncode != 0 or not Path(path).exists():
            raise RuntimeError("ffmpeg couldn't write the WebM: " + (r.stderr or "")[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return path


def write_anim(frames, path, fps):
    """Animated GIF or WebP (by extension), looping forever."""
    ms = max(20, int(round(1000 / max(1, fps))))
    fr = [f.convert("RGBA") for f in frames]
    if str(path).lower().endswith(".gif"):
        fr[0].save(path, save_all=True, append_images=fr[1:], duration=ms, loop=0, disposal=2, optimize=False)
    else:
        fr[0].save(path, save_all=True, append_images=fr[1:], duration=ms, loop=0, lossless=False, quality=90,
                   method=4)
    return path


# --- the job -------------------------------------------------------------------------------------------------------
def ref_path(name, ref):
    """Where a picture reference points, or None. 'art:<file>' / 'art/<file>' (the Art gallery), 'anim:<file>',
    a game path such as 'img/pictures/Hero.png' (the mod's placed copy first, then the game's own, encrypted RPG
    Maker images too), or 'game/...'."""
    p = projects.pdir(name)
    ref = (ref or "").strip()
    if ref.startswith(("art:", "art/")):
        f = p / "art" / Path(ref[4:]).name
        return f if f.is_file() else None
    if ref.startswith("anim:"):
        f = p / "anim" / Path(ref[5:]).name
        return f if f.is_file() else None
    rel = ref.lstrip("/")
    for pre in ("mod/files/", "game/"):
        if rel.startswith(pre):
            rel = rel[len(pre):]
    for base in ("mod/files", "mod/files/www", "game", "game/www"):
        for cand in (rel, rel[:-4] + ".rpgmvp" if rel.lower().endswith(".png") else None,
                     rel[:-4] + ".png_" if rel.lower().endswith(".png") else None):
            if cand and (p / base / cand).is_file() and ".." not in Path(cand).parts:
                return p / base / cand
    return None


def _open(name, ref):
    import io
    from PIL import Image
    from . import art
    f = ref_path(name, ref)
    if f is None:
        raise RuntimeError(f"picture not found: {ref} (use art/<file> from the Art gallery or a game image path)")
    data = f.read_bytes()
    if f.suffix.lower() in (".rpgmvp", ".png_"):
        key = art.rpgm_key(projects.pdir(name) / "game")
        if not key:
            raise RuntimeError("Encrypted RPG Maker image but no key in System.json")
        data = art.rpgm_decrypt(data, key)
    return Image.open(io.BytesIO(data))


def _stem(prompt):
    slug = re.sub(r"[^a-z0-9]+", "_", (prompt or "anim").lower()).strip("_")[:28] or "anim"
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"


class session:
    """GPU time for animations: frees the other models, pauses Qwen once, loads the video model once; on the way out
    (also after an error or Stop) unloads it and starts Qwen again. Several animations can share one session."""
    def __init__(self, say=None):
        self.say = say or (lambda *_: None)
        self.paused = False
        self.pipe = None

    def __enter__(self):
        if not downloaded():
            raise RuntimeError("The animation model isn't downloaded yet (Animate tab > Download, ~75 GB).")
        if not _run_lock.acquire(blocking=False):
            raise RuntimeError("an animation is already being made; wait for it to finish")
        try:
            from . import style
            _free_others(self.say)
            self.paused = style.pause_model(self.say, need_mb=NEED_GPU_MB)
            self.pipe = _load(self.say)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        from . import style
        try:
            unload()
        finally:
            if self.paused:
                style.resume_model()
                self.say("Qwen is starting again")
                self.paused = False
            if _run_lock.locked():
                _run_lock.release()
        return False


def make(name, start, end=None, prompt="", seconds=2.0, loop=False, size="small", quality="fast", seed=-1,
         formats=("webm", "sheet", "gif"), sprite_frames=0, sprite_w=0, sprite_h=0, sheet_cols=0, remove_bg=None,
         colors=0, pixel=False, out_fps=0, progress=None, say=None, cancel=None, sess=None):
    """One animation from `start` to `end` (or back to `start` when loop). Returns a dict of the files made.
    progress(done, total) is called per step; say(text) for log lines. sess: an open session to reuse."""
    say = say or (lambda *_: None)
    prog = progress or (lambda *_: None)
    if not downloaded():
        raise RuntimeError("The animation model isn't downloaded yet (Animate tab > Download, ~75 GB).")
    formats = [f for f in (formats or FORMATS) if f in FORMATS] or ["webm"]
    loop = bool(loop) or not end or end == start
    first, alpha1 = flatten(_open(name, start))
    if loop:
        last, alpha2 = first, alpha1
    else:
        last, alpha2 = flatten(_open(name, end))
    had_alpha = alpha1 or alpha2
    remove_bg = had_alpha if remove_bg is None else bool(remove_bg)
    w, h = video_size(first.width, first.height, SIZES.get(size, SIZES["small"]))
    first_v, last_v = cover(first, w, h), cover(last, w, h)
    n = frames_for(seconds, loop)
    q = QUALITY.get(quality, QUALITY["fast"])
    seed = int(seed) if seed is not None and int(seed) >= 0 else int(time.time()) % 2**31
    text = (prompt or "").strip() or "subtle natural motion, gentle idle movement"
    if loop:
        text += ". The animation loops seamlessly: it ends exactly where it started."
    (projects.pdir(name) / "anim").mkdir(exist_ok=True)
    own = sess is None
    if own:
        sess = session(say).__enter__()
    try:
        import torch
        pipe = sess.pipe
        fast = _set_speed(pipe, q["lightning"])
        steps = q["steps"] if fast or not q["lightning"] else QUALITY["best"]["steps"]
        guidance = q["guidance"] if fast or not q["lightning"] else QUALITY["best"]["guidance"]
        say(f"animating {w}x{h}, {n} frames ({(n - 1) / FPS:.1f} s), {steps} steps"
            f"{' (Lightning)' if fast else ''}, seed {seed}{', loop' if loop else ''}")
        prog(0, steps)

        def cb(p, step, t, kw):
            prog(step + 1, steps)
            if cancel is not None and cancel.is_set():
                p._interrupt = True
            return kw
        g = torch.Generator("cpu").manual_seed(seed)
        out = pipe(image=first_v, last_image=last_v, prompt=text, negative_prompt=NEGATIVE, height=h, width=w,
                   num_frames=n, num_inference_steps=steps, guidance_scale=guidance, generator=g,
                   output_type="pil", callback_on_step_end=cb).frames[0]
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
    finally:
        if own:
            sess.__exit__(None, None, None)
    from PIL import Image
    frames = [f if isinstance(f, Image.Image) else Image.fromarray(f) for f in out]
    if loop and len(frames) > 2:
        frames = frames[:-1]                        # the last frame is the start again: drop it so the loop is seamless
    return finish(name, frames, dict(start=start, end=None if loop else end, prompt=prompt, seconds=seconds,
                                     loop=loop, size=size, quality=quality, seed=seed, model="wan2.2-i2v-a14b"),
                  formats=formats, sprite_frames=sprite_frames, sprite_w=sprite_w, sprite_h=sprite_h,
                  sheet_cols=sheet_cols, remove_bg=remove_bg, colors=colors, pixel=pixel, out_fps=out_fps, say=say)


def finish(name, frames, meta, formats=("webm", "sheet", "gif"), sprite_frames=0, sprite_w=0, sprite_h=0,
           sheet_cols=0, remove_bg=False, colors=0, pixel=False, out_fps=0, say=None):
    """Turn the video frames into the files asked for. Kept apart from the model so it can be redone/tested."""
    from . import art
    say = say or (lambda *_: None)
    d = projects.pdir(name) / "anim"
    d.mkdir(exist_ok=True)
    stem = _stem(meta.get("prompt"))
    while any(d.glob(stem + ".*")):
        stem += "x"
    loop = bool(meta.get("loop"))
    full_fps = FPS
    made = {"stem": stem, "frames_made": len(frames)}
    sw, sh = int(sprite_w or 0), int(sprite_h or 0)
    want_small = any(f in formats for f in ("sheet", "gif", "webp"))
    if want_small:
        span = (len(frames) if loop else len(frames) - 1) / full_fps
        want = int(sprite_frames or 0) or max(2, round(span * SPRITE_FPS) + (0 if loop else 1))   # 0 = auto
        idx = pick(len(frames), want, loop)
        say(f"sprite frames: {len(idx)} of {len(frames)}"
            + (", removing the background" if remove_bg else "") + (f", {sw}x{sh}" if sw and sh else ""))
        small = []
        for k, i in enumerate(idx):
            f = art.post(frames[i], None, None, remove_bg=remove_bg, colors=0, pixel=False)
            if sw and sh:
                f = fit(f, sw, sh)
                if pixel or colors:
                    f = art.post(f, sw, sh, remove_bg=False, colors=int(colors or 0), pixel=bool(pixel))
            elif colors:
                f = art.post(f, None, None, remove_bg=False, colors=int(colors))
            small.append(f)
        # the small frames play over the same time as the video
        sfps = out_fps or max(1.0, round(max(1, len(small) - (0 if loop else 1)) / max(span, 1e-3), 2))
        made["sprite_fps"] = sfps
        fdir = d / (stem + "_frames")
        fdir.mkdir()
        for k, f in enumerate(small):
            f.save(fdir / f"{k:03d}.png")
        made["frames"] = [f"{fdir.name}/{k:03d}.png" for k in range(len(small))]
        if "sheet" in formats:
            sh_img = sheet(small, sheet_cols)
            sh_img.save(d / f"{stem}_sheet.png")
            made["sheet"] = f"{stem}_sheet.png"
            made["sheet_grid"] = [sh_img.width // small[0].width, sh_img.height // small[0].height]
            ad = projects.pdir(name) / "art"
            ad.mkdir(exist_ok=True)
            shutil.copy2(d / made["sheet"], ad / made["sheet"])     # so it can be Placed from the Art tab too
        if "gif" in formats:
            made["gif"] = write_anim(small, d / f"{stem}.gif", sfps).name
        if "webp" in formats:
            made["webp"] = write_anim(small, d / f"{stem}.webp", sfps).name
    if "webm" in formats:
        vid = frames
        if remove_bg:
            say("removing the background from every video frame (transparent WebM)")
            vid = [art.post(f, None, None, remove_bg=True) for f in frames]
        made["webm"] = write_webm(vid, d / f"{stem}.webm", full_fps, alpha=bool(remove_bg)).name
    meta = dict(meta, created=time.strftime("%F %T"), files=made, video_fps=full_fps,
                size=[frames[0].width, frames[0].height])
    (d / f"{stem}.json").write_text(json.dumps(meta, indent=1))
    say("made: " + ", ".join(v for k, v in made.items() if k in ("webm", "sheet", "gif", "webp")))
    return made


# --- listing and placing -------------------------------------------------------------------------------------------
def listing(name):
    d = projects.pdir(name) / "anim"
    out = []
    for m in sorted(d.glob("*.json"), reverse=True) if d.exists() else []:
        try:
            meta = json.loads(m.read_text())
        except Exception:  # noqa: BLE001
            continue
        meta["stem"] = m.stem
        out.append(meta)
    return out


def delete(name, stem):
    d = projects.pdir(name) / "anim"
    stem = Path(stem).name
    for f in list(d.glob(stem + ".*")) + list(d.glob(stem + "_sheet.png")):
        f.unlink()
    shutil.rmtree(d / (stem + "_frames"), ignore_errors=True)


def file_path(name, rel):
    d = (projects.pdir(name) / "anim").resolve()
    f = (d / rel).resolve()
    if d not in f.parents:
        raise ValueError("bad path")
    return f


def place(name, stem, target, what=None):
    """Put an animation into the game.
    - "sprite:<name>": GameMaker sprite, every frame (mod/sprites/<name>/0.png, 1.png, ...)
    - a .webm/.mp4 path (e.g. movies/Intro.webm): the video
    - a .gif/.webp path: that animation
    - any other path (e.g. img/pictures/Blink.png, img/animations/Slash.png): the sprite sheet (encrypted for
      encrypted RPG Maker games, like any placed art)."""
    from PIL import Image
    from . import art
    meta = json.loads(file_path(name, Path(stem).name + ".json").read_text())
    files = meta["files"]
    t = target.strip()
    if t.startswith("sprite:"):
        if not files.get("frames"):
            raise RuntimeError("this animation has no sprite frames (make it with the sprite sheet/frames output)")
        sname = projects.safe_name(t[7:].split("#")[0].strip())
        dd = projects.resolve(name, f"mod/sprites/{sname}")
        dd.mkdir(parents=True, exist_ok=True)
        for old in dd.glob("*.png"):
            old.unlink()
        for k, rel in enumerate(files["frames"]):
            Image.open(file_path(name, rel)).convert("RGBA").save(dd / f"{k}.png")
        return f"mod/sprites/{sname} ({len(files['frames'])} frames)"
    ext = Path(t).suffix.lower()
    kind = what or {".webm": "webm", ".mp4": "webm", ".gif": "gif", ".webp": "webp"}.get(ext, "sheet")
    if kind == "sheet":
        if not files.get("sheet"):
            raise RuntimeError("this animation has no sprite sheet")
        return art.place(name, files["sheet"], t)
    if not files.get(kind):
        raise RuntimeError(f"this animation has no {kind} file")
    src = file_path(name, files[kind])
    p = projects.pdir(name)
    rel = t.lstrip("/")
    if rel.startswith("game/"):
        rel = rel[5:]
    if not (p / "game" / rel).parent.exists() and (p / "game" / "www" / rel).parent.exists():
        rel = "www/" + rel                          # RPG Maker MV keeps its files under www/
    if Path(rel).suffix.lower() != src.suffix.lower():
        rel = str(Path(rel).with_suffix(src.suffix))
    dst = projects.resolve(name, "mod/files/" + rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return "mod/files/" + rel


# --- the queue: animations Qwen asks for, made after its reply ends --------------------------------------------------
# Qwen can't wait for an animation inside its own reply (it is paused while the video model runs), so an ANIMATE
# request is queued; once Qwen is idle (no reply, plan build or other Qwen job running) one session makes everything
# queued, places it, and starts Qwen again. Qwen is told the results at the start of its next turn.
IDLE_SECONDS = int(os.environ.get("MODSTUDIO_ANIM_IDLE", "20"))
NOT_QWEN_JOBS = {"art", "art_download", "sound", "sound_download", "anim_download", "animate", "animate_queue",
                 "upload", "import", "export", "backup", "hf_push", "hf_pull", "effects"}
_qlock = threading.RLock()
_worker = {"thread": None, "force": threading.Event(), "waiting": ""}


def _qfile(name):
    return projects.pdir(name) / "anim" / "queue.json"


def queue(name):
    try:
        return json.loads(_qfile(name).read_text())
    except Exception:  # noqa: BLE001
        return []


def _save_queue(name, q):
    f = _qfile(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, indent=1))
    tmp.replace(f)


SPEC_KEYS = ("start", "end", "prompt", "seconds", "loop", "size", "quality", "seed", "formats", "sprite_frames",
             "sprite_w", "sprite_h", "sheet_cols", "remove_bg", "colors", "pixel", "out_fps")


def normalise(spec):
    """Qwen's ANIMATE request -> make() arguments + where to place each output."""
    s = dict(spec or {})
    kw = {k: s[k] for k in SPEC_KEYS if s.get(k) not in (None, "")}
    if "width" in s and "sprite_w" not in kw:
        kw["sprite_w"] = s["width"]
    if "height" in s and "sprite_h" not in kw:
        kw["sprite_h"] = s["height"]
    if "frames" in s and "sprite_frames" not in kw:
        kw["sprite_frames"] = s["frames"]
    if "transparent" in s and "remove_bg" not in kw:
        kw["remove_bg"] = bool(s["transparent"])
    for k in ("seconds", "out_fps"):
        if k in kw:
            kw[k] = float(kw[k])
    for k in ("seed", "sprite_frames", "sprite_w", "sprite_h", "sheet_cols", "colors"):
        if k in kw:
            kw[k] = int(kw[k])
    place_to = s.get("place") or {}
    if isinstance(place_to, str):
        place_to = {"auto": place_to}
    tg = s.get("target")
    if isinstance(tg, list):
        for t in tg:
            place_to.setdefault(_kind_for(t), t)
    elif isinstance(tg, str) and tg.strip() and tg.strip() not in ("anim", "art", "library"):
        place_to.setdefault(_kind_for(tg), tg)
    place_to = {(_kind_for(v) if k == "auto" else k): v for k, v in place_to.items() if v}
    fm = list(kw.get("formats") or [])
    for k in place_to:                               # make what is to be placed
        need = "sheet" if k == "sprite" else k
        if need not in fm:
            fm.append(need)
    kw["formats"] = [f for f in (fm or ["webm", "sheet", "gif"]) if f in FORMATS] or ["webm"]
    return kw, place_to


def _kind_for(target):
    t = str(target).strip()
    if t.startswith("sprite:"):
        return "sprite"
    return {".webm": "webm", ".mp4": "webm", ".gif": "gif", ".webp": "webp"}.get(Path(t).suffix.lower(), "sheet")


def enqueue(name, spec, by="qwen"):
    """Queue one animation. Checks what can be checked now (pictures exist, model downloaded). -> the queue item."""
    if not downloaded():
        raise RuntimeError("the animation model isn't downloaded on this machine (Animate tab > Download)")
    kw, place_to = normalise(spec)
    if not kw.get("start"):
        raise RuntimeError('no "start" picture')
    for k in ("start", "end"):
        if kw.get(k) and ref_path(name, kw[k]) is None:
            raise RuntimeError(f'{k} picture not found: {kw[k]} (art/<file> from the Art gallery, or a game image '
                               "path; pictures your ART requests made in this reply count)")
    with _qlock:
        q = queue(name)
        item = {"id": f"a{int(time.time() * 1000) % 10**9}{len(q)}", "by": by, "kw": kw, "place": place_to,
                "status": "queued", "queued": time.strftime("%F %T"), "reported": False}
        q.append(item)
        _save_queue(name, q)
    return item


def remove(name, qid):
    with _qlock:
        q = queue(name)
        q = [x for x in q if not (x["id"] == qid and x["status"] in ("queued", "failed", "done"))]
        _save_queue(name, q)


def take_reports(name):
    """Results Qwen hasn't been told yet (marked as told). -> text for its next turn, or ''."""
    with _qlock:
        q = queue(name)
        lines = []
        for x in q:
            if x["status"] in ("done", "failed") and not x.get("reported"):
                if x.get("by") == "qwen":
                    lines.append(x.get("note") or f"{x['id']}: {x['status']}")
                x["reported"] = True
        pend = [x for x in q if x["status"] in ("queued", "running")]
        old = [x for x in q if x["status"] in ("done", "failed")]
        _save_queue(name, pend + old[-20:])                # keep the queue file small
    out = ""
    if lines:
        out = ("ANIMATIONS made since your last reply (ANIMATE requests run after your reply ends):\n- "
               + "\n- ".join(lines))
    if pend:
        out += ("\n" if out else "") + (f"{len(pend)} earlier ANIMATE request(s) are still waiting to be made; "
                                        "they run after this reply.")
    return out


def _all_queued():
    root = config.PROJECTS
    out = []
    for d in sorted(root.iterdir()) if root.exists() else []:
        f = d / "anim" / "queue.json"
        if f.is_file():
            for x in queue(d.name):
                if x["status"] in ("queued", "running"):
                    out.append((d.name, x))
    return out


def qwen_busy():
    """'' when Qwen is idle, else why it isn't (a reply in progress or a Qwen job running)."""
    from . import llm
    if llm.ACTIVE[0] > 0:
        return "Qwen is answering"
    try:
        from . import coder
        if coder.TURNS[0] > 0:
            return "Qwen is in the middle of a reply"
    except Exception:  # noqa: BLE001
        pass
    for j in list(projects.JOBS.values()):
        if not j.done and j.kind not in NOT_QWEN_JOBS:
            return "waiting for: " + projects.JOB_LABELS.get(j.kind, j.kind)
    idle = time.time() - llm.LAST[0]
    if idle < IDLE_SECONDS:
        return f"Qwen was busy {int(idle)} s ago"
    return ""


def kick():
    """Start the queue worker if anything is queued (cheap; safe to call often)."""
    with _qlock:
        t = _worker["thread"]
        if t is not None and t.is_alive():
            return
        if not _all_queued():
            return
        t = threading.Thread(target=_work, daemon=True)
        _worker["thread"] = t
        t.start()


def start_now():
    _worker["force"].set()
    kick()


def queue_state():
    return {"waiting": _worker["waiting"], "running": bool(_worker["thread"] and _worker["thread"].is_alive())}


def _set(name, qid, **kw):
    with _qlock:
        q = queue(name)
        for x in q:
            if x["id"] == qid:
                x.update(kw)
        _save_queue(name, q)


def _work(sleep=time.sleep):
    while True:
        why = "" if _worker["force"].is_set() else qwen_busy()
        if not _all_queued():
            _worker["waiting"] = ""
            return
        if why:
            _worker["waiting"] = why
            sleep(5)
            continue
        _worker["waiting"] = ""
        _worker["force"].clear()
        items = _all_queued()
        jid = projects.start_job("animate_queue", items[0][0], lambda j, items=items: run_queue(items, j))
        while not projects.JOBS[jid].done:
            sleep(2)
        if not _all_queued() or projects.JOBS[jid].error:
            if projects.JOBS[jid].error:
                for nm, x in _all_queued():          # the session itself failed (model, memory): don't loop on it
                    _set(nm, x["id"], status="failed", note=f"{_label(x)}: NOT made: {projects.JOBS[jid].error}")
            _worker["waiting"] = ""
            return


def _label(x):
    kw = x["kw"]
    return f"ANIMATE {kw.get('start')} -> {kw.get('end') or '(loop)'} \"{(kw.get('prompt') or '')[:60]}\""


def run_queue(items, j):
    """One GPU session for everything queued."""
    total = len(items)
    with session(j.log) as sess:
        for k, (nm, x) in enumerate(items):
            if j.cancel.is_set():
                break
            _set(nm, x["id"], status="running")
            j.log(f"animation {k + 1}/{total} ({nm}): {_label(x)}")

            def prog(done, steps, _k=k):
                j.progress = [_k * 100 + int(100 * done / max(1, steps)), total * 100]
            try:
                made = make(nm, progress=prog, say=j.log, cancel=j.cancel, sess=sess, **x["kw"])
                placed = []
                for kind, tgt in (x.get("place") or {}).items():
                    try:
                        placed.append(place(nm, made["stem"], tgt, None if kind == "sprite" else kind))
                    except Exception as e:  # noqa: BLE001
                        placed.append(f"{tgt} FAILED ({e})")
                files = ", ".join(f"anim/{made[k]}" for k in ("webm", "sheet", "gif", "webp") if made.get(k))
                note = (f"{_label(x)}: made {files}" + (f"; {len(made.get('frames') or [])} sprite frames"
                                                         f" at {made.get('sprite_fps')} fps" if made.get("frames") else "")
                        + (f"; placed: {', '.join(placed)}" if placed else "; not placed (no target)"))
                _set(nm, x["id"], status="done", made=made, placed=placed, note=note, ended=time.strftime("%F %T"))
            except Exception as e:  # noqa: BLE001
                _set(nm, x["id"], status="failed", note=f"{_label(x)}: NOT made: {e}", ended=time.strftime("%F %T"))
                j.log(f"animation {k + 1} failed: {e}")
                if "cancelled" in str(e):
                    break
    for nm, x in items:                                 # stopped: put what didn't start back in the queue
        st = next((y for y in queue(nm) if y["id"] == x["id"]), None)
        if st and st["status"] == "running":
            _set(nm, x["id"], status="queued")
    if j.cancel.is_set():
        for nm, x in _all_queued():
            _set(nm, x["id"], status="failed", note=f"{_label(x)}: NOT made: stopped by the user")
    return {"made": sum(1 for nm, x in items for y in queue(nm) if y["id"] == x["id"] and y["status"] == "done")}


def watch(every=60, sleep=time.sleep):
    """Server start: animations left 'running' by a restart go back in the queue; then the queue is checked every
    minute (so nothing queued waits for the next reply to start)."""
    try:
        for d in config.PROJECTS.iterdir() if config.PROJECTS.exists() else []:
            if (d / "anim" / "queue.json").is_file():
                with _qlock:
                    q = queue(d.name)
                    for x in q:
                        if x["status"] == "running":
                            x["status"] = "queued"
                    _save_queue(d.name, q)
    except Exception:  # noqa: BLE001
        pass
    while True:
        try:
            kick()
        except Exception:  # noqa: BLE001
            pass
        sleep(every)
