"""Sound effects with Stable Audio Open 1.0 (text -> stereo 44.1 kHz audio, up to 47 s): footsteps, hits, doors,
magic, UI clicks, ambience loops. Clips are trimmed, faded and normalised, and can be made seamless loops.

The model is gated on Hugging Face: accept its license once at https://huggingface.co/stabilityai/stable-audio-open-1.0
with the account whose token the studio uses, then download it from the Sound tab.

Placing sounds into games:
- RPG Maker: audio/se/<Name>.ogg (encrypted games get .rpgmvo / .ogg_; MV games with .m4a files get an .m4a too)
- Ren'Py and other loose-file engines: any path, e.g. game/audio/door.ogg
- GameMaker: "sound:<snd_name>" replaces that embedded sound in data.win on export, or adds a new one
"""
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, projects

REPO = "stabilityai/stable-audio-open-1.0"
ALLOW = ["model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "transformer/*", "vae/*",
         "projection_model/*"]
LICENSE_URL = "https://huggingface.co/stabilityai/stable-audio-open-1.0"
AUDIO_EXT = (".ogg", ".wav", ".mp3", ".m4a", ".flac", ".rpgmvo", ".ogg_", ".m4a_")
MAX_SECONDS = 47.0
_pipe = {}
_lock = threading.Lock()

HINT = ("Describe the sound plainly: what makes it, how, and where, e.g. 'heavy wooden door creaking open slowly, "
        "indoor', 'sword slash whoosh then metal impact', 'magic healing chime, sparkly, bright', 'soft footsteps on "
        "grass', 'UI button click, short, clean', 'rain on a tent, steady ambience'. No music words unless you want music.")


def _hub_dir():
    import os
    hub = Path(os.environ.get("HF_HUB_CACHE") or Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface")) / "hub")
    return hub / ("models--" + REPO.replace("/", "--")) / "snapshots"


def downloaded():
    snap = _hub_dir()
    return snap.exists() and any((s / "transformer").exists() and (s / "vae").exists() for s in snap.iterdir())


def download(log=print):
    from huggingface_hub import snapshot_download
    log(f"Downloading {REPO} (~5 GB) ...")
    try:
        snapshot_download(REPO, allow_patterns=ALLOW, token=config.HF_TOKEN or None)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if any(k in msg for k in ("gated", "401", "403", "restricted", "GatedRepo", "access")):
            raise RuntimeError("Stable Audio Open is gated: open " + LICENSE_URL + " while logged in to Hugging Face "
                               "with the account of your HF_TOKEN, accept the license, then click Download again.")
        raise
    log("Sound model ready.")


def status():
    try:
        import diffusers  # noqa: F401
        ok = hasattr(__import__("diffusers"), "StableAudioPipeline")
    except Exception as e:  # noqa: BLE001
        return {"available": False, "downloaded": downloaded(), "error": str(e), "license": LICENSE_URL}
    return {"available": ok, "downloaded": downloaded(), "error": "" if ok else "diffusers has no StableAudioPipeline",
            "license": LICENSE_URL, "hint": HINT}


def _load(say=lambda *_: None):
    with _lock:
        if "pipe" in _pipe:
            return _pipe["pipe"]
        import torch
        from diffusers import StableAudioPipeline
        from . import art, style
        if style.gpu_free_mb() < 7000 and art._pipes:     # make room: drop the image model (it reloads when needed)
            say("freeing the image model to make room for the sound model")
            art._pipes.clear()
            torch.cuda.empty_cache()
        say("loading the sound model (first time takes a minute)")
        pipe = StableAudioPipeline.from_pretrained(REPO, torch_dtype=torch.float16).to("cuda")
        _pipe["pipe"] = pipe
        return pipe


def unload():
    with _lock:
        if _pipe.pop("pipe", None) is not None:
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass


# --- clean-up ------------------------------------------------------------------------------------------------------
def tidy(audio, sr, loop=False, trim=True, peak_db=-1.0):
    """audio: float array (samples, channels). Trim silence, short fades, normalise; or make a seamless loop."""
    import numpy as np
    a = np.asarray(audio, dtype=np.float32)
    if a.ndim == 1:
        a = a[:, None]
    if trim and not loop:
        level = np.abs(a).max(axis=1)
        thr = max(level.max() * 10 ** (-45 / 20), 1e-5)
        idx = np.where(level > thr)[0]
        if len(idx):
            start = max(0, idx[0] - int(sr * 0.005))
            end = min(len(a), idx[-1] + int(sr * 0.08))
            a = a[start:end]
    if loop:
        xf = min(int(sr * 0.5), len(a) // 4)
        if xf > 16:                                   # crossfade the end into the start
            ramp = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
            head = a[:xf].copy()
            tail = a[-xf:]
            a = a[:-xf].copy()
            a[:xf] = head * ramp + tail * (1 - ramp)
    else:
        fi, fo = min(int(sr * 0.004), len(a) // 4), min(int(sr * 0.03), len(a) // 4)
        if fi > 1:
            a[:fi] *= np.linspace(0, 1, fi, dtype=np.float32)[:, None]
        if fo > 1:
            a[-fo:] *= np.linspace(1, 0, fo, dtype=np.float32)[:, None]
    pk = float(np.abs(a).max()) if a.size else 0.0
    if pk > 1e-6:
        a = a * (10 ** (peak_db / 20) / pk)
    return a


def write(path, audio, sr):
    """Save as OGG Vorbis (or WAV by extension). OGG falls back to ffmpeg, then to WAV."""
    import soundfile as sf
    path = Path(path)
    if path.suffix.lower() == ".wav":
        sf.write(str(path), audio, sr, subtype="PCM_16")
        return path
    try:
        sf.write(str(path), audio, sr, format="OGG", subtype="VORBIS")
        return path
    except Exception:  # noqa: BLE001
        wav = path.with_suffix(".wav")
        sf.write(str(wav), audio, sr, subtype="PCM_16")
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "libvorbis", "-q:a", "5",
                            str(path)], stdin=subprocess.DEVNULL, check=False)
            if path.exists():
                wav.unlink()
                return path
        return wav


def generate(name, prompt, seconds=3.0, count=1, steps=100, guidance=7.0, negative="", loop=False, seed=-1,
             progress=None):
    """-> list of file names in the project's sound/ folder."""
    say = progress or (lambda *_: None)
    if not downloaded():
        raise RuntimeError("The sound model isn't downloaded yet (Sound tab > Download). It's gated: accept the "
                           "license first at " + LICENSE_URL)
    import torch
    pipe = _load(say)
    seconds = max(0.5, min(MAX_SECONDS, float(seconds)))
    seed = int(seed) if int(seed) >= 0 else int(time.time()) % 2**31
    neg = ", ".join(x for x in (negative, "low quality, distorted, clipping, noise, music" if "music" not in
                                prompt.lower() else "low quality, distorted, clipping") if x)
    d = projects.pdir(name) / "sound"
    d.mkdir(exist_ok=True)
    sr = int(getattr(pipe.vae, "sampling_rate", 44100))
    # generate a little longer than asked so trimming leaves the full sound
    gen_len = min(MAX_SECONDS, seconds + (0 if loop else 0.6))
    files = []
    for i in range(int(count)):
        g = torch.Generator("cuda").manual_seed(seed + i)

        def cb(p, step, t, kw, _i=i):
            if step % 20 == 0:
                say(f"sound {_i + 1}/{int(count)}: step {step}/{int(steps)}")
            return kw
        kw = dict(prompt=prompt, negative_prompt=neg, num_inference_steps=int(steps), audio_end_in_s=gen_len,
                  guidance_scale=float(guidance), num_waveforms_per_prompt=1, generator=g)
        try:
            out = pipe(callback_on_step_end=cb, **kw).audios
        except TypeError:                              # older diffusers: no step callback here
            out = pipe(**kw).audios
        a = out[0].T.float().cpu().numpy()             # (samples, channels)
        a = tidy(a, sr, loop=loop)
        if not loop and len(a) > int(sr * seconds * 1.05):
            fo = min(int(sr * 0.15), len(a) // 4)
            a = a[:int(sr * seconds)]
            import numpy as np
            a[-fo:] *= np.linspace(1, 0, fo, dtype=np.float32)[:, None]
        slug = re.sub(r"[^a-z0-9]+", "_", prompt.lower()).strip("_")[:32] or "sound"
        stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"
        fn, k = f"{stem}.ogg", 1
        while (d / fn).exists():
            k += 1
            fn = f"{stem}-{k}.ogg"
        p = write(d / fn, a, sr)
        meta = {"prompt": prompt, "seconds": round(len(a) / sr, 2), "loop": bool(loop), "seed": seed + i,
                "steps": int(steps)}
        (d / (p.name + ".json")).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        files.append(p.name)
        say(f"sound {i + 1}/{int(count)}: {p.name} ({meta['seconds']} s)")
    return files


def listing(name):
    d = projects.pdir(name) / "sound"
    out = []
    if d.exists():
        for f in sorted(d.iterdir(), key=lambda x: -x.stat().st_mtime):
            if f.suffix.lower() in (".ogg", ".wav"):
                meta = {}
                m = d / (f.name + ".json")
                if m.exists():
                    try:
                        meta = json.loads(m.read_text(encoding="utf-8"))
                    except ValueError:
                        pass
                out.append(dict(meta, file=f.name))
    return out


def game_sounds(name):
    """Sounds already in the game: loose audio files, plus GameMaker's embedded sounds (from Prepare)."""
    p = projects.pdir(name)
    out = []
    game = p / "game"
    if game.exists():
        for f in game.rglob("*"):
            if f.is_file() and f.suffix.lower() in AUDIO_EXT:
                out.append({"name": f.stem, "path": str(f.relative_to(game)), "kind": "file"})
    sj = p / "work" / "sounds" / "sounds.json"
    if sj.exists():
        for s in json.loads(sj.read_text(encoding="utf-8")):
            out.append({"name": s["name"], "path": "sound:" + s["name"], "kind": "gamemaker",
                        "embedded": s.get("embedded"), "group": s.get("group", 0), "format": s.get("format")})
    return sorted(out, key=lambda x: x["path"].lower())[:3000]


def _to_m4a(src, dst):
    if not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-c:a", "aac", "-b:a", "128k", str(dst)],
                       stdin=subprocess.DEVNULL, check=False)
    return r.returncode == 0 and dst.exists()


def place(name, sound_file, target):
    """Put a generated sound into the game (see module docstring). -> list of mod paths written."""
    from . import art
    p = projects.pdir(name)
    src = p / "sound" / Path(sound_file).name
    if not src.exists():
        raise FileNotFoundError(f"sound/{sound_file} doesn't exist")
    target = target.strip()
    if projects.settings(name).get("engine") == "gamemaker" and not target.startswith("sound:"):
        # GameMaker keeps every sound inside data.win: a loose file next to the game is never played. Route it
        # into the game's sounds, named after the file (audio/bgm/defeat_sad.ogg -> the sound asset defeat_sad).
        target = "sound:" + Path(target.split(":")[-1]).stem
    if target.startswith("sound:"):
        sname = projects.safe_name(target[6:].strip())
        dst = projects.resolve(name, f"mod/sounds/{sname}{src.suffix}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        for old in dst.parent.glob(sname + ".*"):
            old.unlink()
        shutil.copy2(src, dst)
        return [f"mod/sounds/{dst.name}"]
    rel = target.lstrip("/")
    if rel.startswith("game/") and not (p / "game" / "game").is_dir():   # "game/" = the game root (not Ren'Py's game/)
        rel = rel[5:]
    ext = Path(rel).suffix.lower()
    written = []
    if ext in (".rpgmvo", ".ogg_", ".m4a_"):                 # encrypted RPG Maker audio
        key = art.rpgm_key(p / "game")
        if not key:
            raise RuntimeError("the target is encrypted but no key was found in System.json")
        dst = projects.resolve(name, "mod/files/" + rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(art.rpgm_encrypt(src.read_bytes(), key))
        written.append("mod/files/" + rel)
    else:
        if not ext:
            rel += src.suffix
        dst = projects.resolve(name, "mod/files/" + rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        written.append("mod/files/" + rel)
    # RPG Maker MV ships .m4a twins for some browsers: make one when the game has them
    base = Path(rel)
    if base.suffix.lower() in (".ogg", ".rpgmvo", ".ogg_"):
        folder = p / "game" / base.parent
        if folder.is_dir() and (any(folder.glob("*.m4a")) or any(folder.glob("*.m4a_"))):
            m4a = projects.resolve(name, "mod/files/" + str(base.with_suffix(".m4a")))
            if _to_m4a(src, m4a):
                if base.suffix.lower() in (".rpgmvo", ".ogg_"):
                    enc = m4a.with_suffix(".m4a_")
                    enc.write_bytes(art.rpgm_encrypt(m4a.read_bytes(), art.rpgm_key(p / "game")))
                    m4a.unlink()
                    written.append("mod/files/" + str(base.with_suffix(".m4a_")))
                else:
                    written.append("mod/files/" + str(base.with_suffix(".m4a")))
    return written


def gm_import_plan(project, log=print):
    """GameMaker: convert mod/sounds/* to the format of the sound they replace (WAV or OGG). -> plan path or None."""
    d = project / "mod" / "sounds"
    if not d.is_dir():
        return None
    files = [f for f in d.iterdir() if f.suffix.lower() in (".ogg", ".wav")]
    if not files:
        return None
    known = {}
    sj = project / "work" / "sounds" / "sounds.json"
    if sj.exists():
        known = {s["name"]: s for s in json.loads(sj.read_text(encoding="utf-8"))}
    out = project / "work" / "sound_import"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    plan = {}
    import soundfile as sf
    for f in files:
        nm = f.stem
        k = known.get(nm)
        if k and not k.get("embedded"):
            log(f"  {nm} lives in audiogroup{k.get('group')}.dat (not data.win); replacing those isn't supported yet")
            continue
        fmt = (k or {}).get("format") or "wav"         # new sounds are added as WAV (plays everywhere)
        dst = out / f"{nm}.{fmt}"
        if f.suffix.lower() == f".{fmt}":
            shutil.copy2(f, dst)
        else:
            a, sr = sf.read(str(f), always_2d=True, dtype="float32")
            write(dst, a, sr)
            if dst.suffix.lower() != f".{fmt}":
                log(f"  {nm}: couldn't convert to {fmt}; skipped")
                continue
        plan[nm] = {"file": str(dst), "format": fmt, "new": k is None}
    if not plan:
        return None
    pf = out / "plan.json"
    pf.write_text(json.dumps(plan), encoding="utf-8")
    return pf
