"""Layout references: use an original game still for POSITIONING only (pose skeleton or line art -> ControlNet), and
let the trained LoRA supply the character's look. Loose by default: the original guides, it doesn't lock.

Modes
  pose  - a stick-figure skeleton of the body (OpenPose): keeps where the body and limbs are; outfit, background and
          camera can change. Default for new shots.
  lines - the original's anime line art: keeps silhouette, framing and outfit shapes. For close variations (same
          pose, new expression, small outfit change).
"""
import io
import json
import os
import re
from pathlib import Path

from . import config, projects

CONTROLNETS = {
    "lines": {"label": "NoobAI anime line art ControlNet", "repo": "Eugeoter/noob-sdxl-controlnet-lineart_anime",
              "allow": ["config.json", "diffusion_pytorch_model.fp16.safetensors"], "variant": "fp16", "gb": 2.5},
    "pose": {"label": "NoobAI OpenPose ControlNet", "repo": "Laxhar/noob_openpose", "file": "openpose_pre.safetensors",
             "config": "xinsir/controlnet-openpose-sdxl-1.0", "gb": 2.5},
}
DEFAULT_STRENGTH = {"pose": 0.5, "lines": 0.5}
GUIDANCE_END = 0.7          # the layout steers the first 70% of the steps; the end is free for detail
_detectors = {}


def _hub():
    return Path(os.environ.get("HF_HOME", "/workspace/.cache/huggingface")) / "hub"


def downloaded(mode):
    c = CONTROLNETS[mode]
    snap = _hub() / ("models--" + c["repo"].replace("/", "--")) / "snapshots"
    if not snap.exists():
        return False
    want = c.get("file") or "diffusion_pytorch_model.fp16.safetensors"
    return any(snap.rglob(want))


def download(mode, log=print):
    from huggingface_hub import hf_hub_download, snapshot_download
    c = CONTROLNETS[mode]
    log(f"Downloading the {c['label']} (~{c['gb']} GB, first time only) ...")
    if c.get("file"):
        path = hf_hub_download(c["repo"], c["file"], token=config.HF_TOKEN or None)
        try:
            snapshot_download(c["config"], allow_patterns=["config.json"], token=config.HF_TOKEN or None)
        except Exception:  # noqa: BLE001
            pass
        return path
    return snapshot_download(c["repo"], allow_patterns=c["allow"], token=config.HF_TOKEN or None)


def status():
    out = {}
    for m, c in CONTROLNETS.items():
        out[m] = {"label": c["label"], "downloaded": downloaded(m), "gb": c["gb"]}
    try:
        import controlnet_aux  # noqa: F401
        out["detectors"] = True
    except Exception:  # noqa: BLE001
        out["detectors"] = False
    return out


def load_controlnet(mode, log=print):
    import torch
    from diffusers import ControlNetModel
    c = CONTROLNETS[mode]
    if not downloaded(mode):
        download(mode, log)
    if c.get("file"):
        from huggingface_hub import hf_hub_download
        path = hf_hub_download(c["repo"], c["file"], token=config.HF_TOKEN or None)
        try:
            return ControlNetModel.from_single_file(path, torch_dtype=torch.float16)
        except Exception:  # noqa: BLE001
            return ControlNetModel.from_single_file(path, config=c["config"], torch_dtype=torch.float16)
    return ControlNetModel.from_pretrained(c["repo"], variant=c["variant"], torch_dtype=torch.float16)


# --- control images ---------------------------------------------------------------------------------------------
def place_on_canvas(img, size, flip=False, scale=1.0, pos=None):
    """The layout image on a white canvas of the generation size, kept in proportion (no stretching).
    scale: share of the canvas height the image fills (1 = fit); pos: [x, y] centre in 0-1000."""
    from PIL import Image, ImageOps
    W, H = size
    im = img.convert("RGBA")
    if flip:
        im = ImageOps.mirror(im)
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    im = Image.alpha_composite(bg, im).convert("RGB")
    k = min(W / im.width, H / im.height) * max(0.2, min(2.0, float(scale or 1)))
    im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    cx, cy = (pos or [500, 500])[:2]
    x = int(W * cx / 1000 - im.width / 2)
    y = int(H * cy / 1000 - im.height / 2)
    canvas = Image.new("RGB", (W, H), (255, 255, 255))
    canvas.paste(im, (x, y))
    return canvas


def _lines_fallback(img):
    """Anime line art without the detector model: dark, thin strokes -> white lines on black."""
    from PIL import Image, ImageFilter, ImageOps
    g = ImageOps.grayscale(img)
    blur = g.filter(ImageFilter.GaussianBlur(2))
    import numpy as np
    a, b = np.asarray(g, dtype=np.float32), np.asarray(blur, dtype=np.float32)
    dog = np.clip((b - a) * 4.0, 0, 255)                   # darker than surroundings = an ink line
    edges = np.asarray(g.filter(ImageFilter.FIND_EDGES), dtype=np.float32)
    out = np.clip(np.maximum(dog, edges * 0.6), 0, 255)
    out = np.where(out > 28, 255, 0).astype("uint8")
    return Image.fromarray(out).convert("RGB")


def _detector(kind):
    if kind not in _detectors:
        if kind == "lines":
            from controlnet_aux import LineartAnimeDetector
            _detectors[kind] = LineartAnimeDetector.from_pretrained("lllyasviel/Annotators")
        else:
            from controlnet_aux import OpenposeDetector
            _detectors[kind] = OpenposeDetector.from_pretrained("lllyasviel/Annotators")
    return _detectors[kind]


def _mostly_black(im, thr=0.004):
    import numpy as np
    a = np.asarray(im.convert("L"))
    return (a > 40).mean() < thr


def control_image(canvas, mode, log=print):
    """-> (control image, mode actually used). Pose falls back to lines when no body is found (common with
    chibi / very stylised sprites)."""
    W, H = canvas.size
    if mode == "pose":
        try:
            det = _detector("pose")
            try:
                pose = det(canvas, detect_resolution=768, image_resolution=max(W, H), include_body=True,
                           include_hand=False, include_face=False)
            except TypeError:
                pose = det(canvas, hand_and_face=False)
            pose = pose.resize((W, H))
            if not _mostly_black(pose):
                return pose, "pose"
            log("layout: no body found in the pose reference; using its line art instead, more loosely")
        except Exception as e:  # noqa: BLE001
            log(f"layout: pose detector unavailable ({str(e)[:120]}); using line art instead, more loosely")
        mode = "lines-loose"
    try:
        det = _detector("lines")
        lines = det(canvas, detect_resolution=768, image_resolution=max(W, H)).resize((W, H))
    except Exception as e:  # noqa: BLE001
        log(f"layout: line-art detector unavailable ({str(e)[:80]}); using the built-in line finder")
        lines = _lines_fallback(canvas)
    return lines, mode


def prepare(name, spec, size, log=print):
    """From an ART spec -> {"image": control image, "mode": controlnet to use, "scale": strength} or None."""
    from PIL import Image
    from . import art
    ref = (spec.get("layout") or "").strip()
    if not ref:
        return None
    mode = (spec.get("layout_mode") or "pose").lower()
    mode = mode if mode in CONTROLNETS else "pose"
    img = Image.open(io.BytesIO(art.read_game_image(name, ref)))
    canvas = place_on_canvas(img, size, bool(spec.get("layout_flip")), spec.get("layout_scale") or 1.0,
                             spec.get("layout_pos"))
    ctl, used = control_image(canvas, mode, log)
    strength = float(spec.get("layout_strength") or DEFAULT_STRENGTH[mode])
    if used == "lines-loose":
        used, strength = "lines", min(strength, 0.4)
    strength = max(0.1, min(1.2, strength))
    d = projects.pdir(name) / "work" / "layout"
    d.mkdir(parents=True, exist_ok=True)
    ctl.save(d / "last_control.png")
    log(f"layout: {used} from {ref} at strength {strength:g}" + (" (flipped)" if spec.get("layout_flip") else ""))
    return {"image": ctl, "mode": used, "scale": strength, "end": float(spec.get("layout_end") or GUIDANCE_END),
            "ref": ref}


# --- the pose library: original stills Qwen can pick a layout from --------------------------------------------
POSE_WORDS = re.compile(r"\b(standing|sitting|kneeling|lying|squatting|walking|running|jumping|flying|from (?:side|"
                        r"behind|above|below)|profile|back|full body|upper body|cowboy shot|portrait|close-up|"
                        r"arms? (?:up|crossed|behind back|at sides|outstretched)|hands? (?:on hips|together|up|"
                        r"on chest|behind head)|holding \w+|pointing|waving|looking (?:at viewer|back|away|up|down|"
                        r"to the side)|leaning \w+|crossed legs|spread legs|on one knee|head tilt|turning|"
                        r"facing \w+|bowing|fighting stance|reaching|stretching|dynamic pose|t-pose)\b", re.I)


def _lib_file(name):
    return projects.pdir(name) / "work" / "layout" / "library.json"


def save_library(name, entries):
    f = _lib_file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(entries, ensure_ascii=False, indent=0), encoding="utf-8")


def library(name):
    """[{"path", "characters", "tags"}]: from the LoRA training captions (saved when the dataset is made), or
    rebuilt from the last dataset's captions for a LoRA trained before this existed."""
    f = _lib_file(name)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    from . import style
    cfg = style.config_for(name)
    meta = projects.pdir(name) / "work" / "style" / "dataset" / "metadata.jsonl"
    train = cfg.get("train") or []
    if not meta.exists() or not train:
        return []
    out = []
    for line in meta.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            i = int(Path(r["file_name"]).stem)
        except (ValueError, KeyError):
            continue
        if i < len(train):
            t = train[i]
            out.append({"path": t["path"], "characters": style.split_chars(t.get("character", "")),
                        "tags": r.get("text", "")})
    return out


def pose_summary(tags):
    found = []
    for m in POSE_WORDS.finditer(tags or ""):
        w = m.group(0).lower()
        if w not in found:
            found.append(w)
    return ", ".join(found[:8])


def prompt_block(name, limit=80, chars=9000):
    lib = library(name)
    if not lib:
        return ""
    lines, total = [], 0
    for e in lib[:limit]:
        ps = pose_summary(e.get("tags", "")) or "pose not described"
        ln = f"- {e['path']} [{', '.join(e.get('characters') or ['nobody named'])}]: {ps}"
        if total + len(ln) > chars:
            break
        lines.append(ln)
        total += len(ln)
    return ("LAYOUT LIBRARY: the game's original stills with their poses. For a new image, pick the still whose "
            "pose/framing is closest to the shot you want and pass it as \"layout\" (any character's still works "
            "for a pose: the layout only gives positioning, the characters' look comes from \"characters\"). "
            "\"layout_mode\": \"pose\" (default: body position only, outfit/background/camera free) or \"lines\" "
            "(silhouette + outfit shapes: for a close variation of that same still). \"layout_strength\" 0.3-0.8 "
            "(default 0.5; lower = looser), optional \"layout_flip\": true to mirror it, \"layout_scale\" (1 = fit) "
            "and \"layout_pos\" [x, y] 0-1000 to place it. Skip the layout when nothing is close.\n" + "\n".join(lines))
