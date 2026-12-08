"""RPG Maker MV/MZ image sheets from single images: face sets and walking-sprite sheets.

Formats (MV and MZ are the same here):
  img/faces/NAME.png        4 x 2 faces of 144 x 144 (576 x 288); face index 0-7 left to right, top to bottom
  img/characters/NAME.png   walking sprites: 3 frames x 4 directions per character, 48 x 48 each.
                            A normal sheet holds 8 characters (4 x 2 blocks, 576 x 384); a "$NAME.png" sheet holds
                            ONE character (144 x 192). Rows: down, left, right, up; columns: step, stand, step.
  img/sv_actors/NAME.png    side-view battler: 9 x 6 motions of 64 x 64 (576 x 384)
  img/pictures/NAME.png     any size (shown with Show Picture); busts / CGs go here
"""
import time
from pathlib import Path

from . import projects

FACE = 144
FRAME = 48
FACE_ORDER = "normal, happy, angry, sad, surprised, embarrassed, determined, hurt (any 8, left to right, top to bottom)"


def _open(name, f):
    from PIL import Image
    p = projects.pdir(name)
    for cand in (p / "art" / Path(f).name, projects.resolve(name, f)):
        if cand.exists():
            return Image.open(cand).convert("RGBA")
    raise FileNotFoundError(f"no art file {f}")


def _save_art(name, im, label):
    p = projects.pdir(name)
    (p / "art").mkdir(parents=True, exist_ok=True)
    fn = f"{time.strftime('%Y%m%d-%H%M%S')}-{label}.png"
    im.save(p / "art" / fn)
    return fn


def face_crop(im, size=FACE):
    """A square around the face: generated close-ups have the face in the upper middle."""
    from PIL import Image
    w, h = im.size
    side = min(w, h)
    left = (w - side) // 2
    top = 0 if h > w else 0
    if h > w * 1.15:                       # tall image: the head is in the top part
        side = min(w, int(h * 0.55))
        left = (w - side) // 2
    sq = im.crop((left, top, left + side, top + side))
    return sq.resize((size, size), Image.LANCZOS)


def faceset(name, files, target):
    """8 (or fewer) images -> a 576 x 288 face set, placed at target (img/faces/NAME.png)."""
    from PIL import Image
    from . import art
    if not files:
        raise ValueError("give 1-8 art files")
    sheet = Image.new("RGBA", (FACE * 4, FACE * 2), (0, 0, 0, 0))
    for i, f in enumerate(files[:8]):
        sheet.paste(face_crop(_open(name, f)), ((i % 4) * FACE, (i // 4) * FACE))
    fn = _save_art(name, sheet, "faceset")
    return art.place(name, fn, target), len(files[:8])


def _fit_frame(im, size=FRAME):
    """A full-body image -> one 48 x 48 pixel-art frame: background removed, trimmed, scaled to fit, sharp pixels."""
    from PIL import Image
    from . import art
    try:
        if im.getextrema()[3][0] == 255:            # no transparency yet
            im = art._remove_bg(im)
    except Exception:  # noqa: BLE001
        pass
    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
    k = min((size - 2) / im.width, (size - 1) / im.height)
    small = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    # pixel-art look: limit the colours, keep alpha crisp
    alpha = small.getchannel("A").point(lambda a: 255 if a > 110 else 0)
    rgb = small.convert("RGB").quantize(colors=32, method=Image.Quantize.MEDIANCUT).convert("RGB")
    small = rgb.convert("RGBA")
    small.putalpha(alpha)
    frame = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    frame.paste(small, ((size - small.width) // 2, size - small.height), small)   # feet on the bottom edge
    return frame


def charsheet(name, files, target):
    """12 images (rows down, left, right, up; each row step, stand, step) -> one character's walking sheet.
    4 images (one per direction) also work: the standing frame is reused for the steps."""
    from PIL import Image
    from . import art
    if len(files) not in (4, 12):
        raise ValueError("give 12 frames (down, left, right, up x step, stand, step) or 4 (one per direction)")
    frames = [_fit_frame(_open(name, f)) for f in files]
    if len(frames) == 4:
        frames = [f for d in frames for f in (d, d, d)]
    sheet = Image.new("RGBA", (FRAME * 3, FRAME * 4), (0, 0, 0, 0))
    for i, fr in enumerate(frames):
        sheet.paste(fr, ((i % 3) * FRAME, (i // 3) * FRAME))
    tgt = target
    stem = Path(tgt).name
    if not stem.startswith("$") and "characters/" in tgt:
        tgt = str(Path(tgt).parent / ("$" + stem))         # a one-character sheet must start with $
    fn = _save_art(name, sheet, "charsheet")
    return art.place(name, fn, tgt), Path(tgt).stem
