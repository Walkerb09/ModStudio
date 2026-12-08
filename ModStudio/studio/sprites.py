"""GameMaker sprites: game sprites are exported to work/sprites/<name>/<frame>.png by Prepare. New or replaced
sprites live in mod/sprites/<name>/<frame>.png (+ optional sprite.json: {"origin": [x, y], "keep_size": false}).
On export they're packed (one atlas per sprite) and imported into data.win by tools/ms_import_sprites.csx."""
import base64
import json
from pathlib import Path


def game_sprites(project: Path):
    f = project / "work" / "sprites" / "sprites.json"
    return {s["name"]: s for s in json.loads(f.read_text(encoding="utf-8"))} if f.exists() else {}


def mod_sprites(project: Path):
    d = project / "mod" / "sprites"
    return sorted(p for p in d.iterdir() if p.is_dir() and any(p.glob("*.png"))) if d.exists() else []


def _frames(folder: Path):
    files = sorted(folder.glob("*.png"), key=lambda p: (int(p.stem) if p.stem.isdigit() else 10**6, p.stem))
    return files


def build_plan(project: Path, log=print):
    from PIL import Image
    known = game_sprites(project)
    plan = {}
    out = project / "work" / "sprite_import"
    out.mkdir(parents=True, exist_ok=True)
    for folder in mod_sprites(project):
        name = folder.name
        meta = {}
        if (folder / "sprite.json").exists():
            meta = json.loads((folder / "sprite.json").read_text(encoding="utf-8"))
        imgs = [Image.open(f).convert("RGBA") for f in _frames(folder)]
        orig = known.get(name)
        if orig and not meta.get("keep_size"):
            w, h = int(orig["width"]), int(orig["height"])       # replacing: keep the game's size (positions/collisions)
        else:
            w, h = imgs[0].size
        pixelish = w <= 128 and h <= 128
        imgs = [im if im.size == (w, h) else im.resize((w, h), Image.NEAREST if pixelish else Image.LANCZOS)
                for im in imgs]
        # pack frames in a grid on one power-of-two page
        cols = max(1, min(len(imgs), 2048 // max(1, w + 2)))
        rows = (len(imgs) + cols - 1) // cols
        pw, ph = 1, 1
        while pw < cols * (w + 2):
            pw *= 2
        while ph < rows * (h + 2):
            ph *= 2
        if pw > 4096 or ph > 4096:
            log(f"Sprites: {name} is too large for one texture page ({len(imgs)} frames of {w}x{h}); skipped")
            continue
        page = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        frames = []
        union = Image.new("L", (w, h), 0)
        for i, im in enumerate(imgs):
            x, y = (i % cols) * (w + 2), (i // cols) * (h + 2)
            page.paste(im, (x, y))
            frames.append({"x": x, "y": y})
            union = Image.eval(Image.merge("RGB", (union, im.getchannel("A"), im.getchannel("A"))).convert("L"),
                               lambda v: 255 if v > 0 else 0)
        bb = union.getbbox() or (0, 0, 1, 1)
        margins = [bb[0], bb[2] - 1, bb[1], bb[3] - 1]
        png = out / f"{name}.png"
        page.save(png)
        mask = bytes(1 if v else 0 for v in union.getdata())
        origin = meta.get("origin")
        if origin is None and not orig:
            origin = [w // 2, h - 1] if h > 16 else [w // 2, h // 2]   # new sprites: bottom-centre (standing sprites)
        plan[name] = {"png": str(png), "width": w, "height": h, "frames": frames, "margins": margins,
                      "origin": origin, "mask": base64.b64encode(mask).decode()}
        log(f"Sprites: {'replace' if orig else 'add'} {name} ({len(frames)} frame(s), {w}x{h})")
    return plan
