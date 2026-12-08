"""Find the game's characters and which images show them, from the game's own files.

- RPG Maker MV/MZ: data/Actors.json lists each actor's face (sheet + index), walking sprite and battler. Face
  sheets hold 8 faces (4x2), so the actor's face is cut out with a crop ("path#crop=x,y,w,h").
  Pictures (busts/CGs) whose file names contain the actor's name or face sheet name are added too.
- Ren'Py: `define x = Character("Name", image="tag")` and `image tag ... = "file"` statements, plus the automatic
  images/ folder naming ("lumi happy.png" -> tag lumi).
- GameMaker (and anything else): Qwen matches sprite/image names to character names using the game's short text
  strings and the glossary, then looks at contact sheets of the images to sort the rest by character (names it
  can't work out become "Unknown A (look)" for you to rename).
Names are given translated where the glossary or the translations know them.
"""
import io
import json
import re
from pathlib import Path

from . import projects

FACE_W = FACE_H = 144


def _translated(name, original):
    """Original name -> translated name, from the glossary or the translated strings."""
    if not original:
        return original
    s = projects.settings(name)
    g = s.get("glossary") or {}
    if original in g:
        return g[original]
    for r in projects.load_strings(name):
        if r.get("text") == original and r.get("out"):
            return r["out"].strip()
    return original


def _img_files(folder: Path, stem):
    out = []
    for ext in (".png", ".rpgmvp", ".png_", ".webp", ".jpg"):
        f = folder / f"{stem}{ext}"
        if f.exists():
            out.append(f)
    return out


def rpgmaker(name):
    from .adapters.rpgmaker import find_data_dir
    p = projects.pdir(name)
    game = p / "game"
    d = find_data_dir(game)
    if not d:
        return []
    root = d.parent
    actors = json.loads((d / "Actors.json").read_text(encoding="utf-8-sig"))
    pics = [f for f in (root / "img" / "pictures").glob("*") if f.is_file()] if (root / "img" / "pictures").exists() else []
    chars = []
    for a in actors:
        if not a or not a.get("name"):
            continue
        orig = a["name"]
        imgs = []
        face = a.get("faceName")
        if face:
            for f in _img_files(root / "img" / "faces", face):
                i = int(a.get("faceIndex", 0))
                box = (i % 4 * FACE_W, i // 4 * FACE_H, FACE_W, FACE_H)
                imgs.append(f"{f.relative_to(p)}#crop={','.join(map(str, box))}")
        for folder, key in (("sv_actors", "battlerName"), ("characters", "characterName")):
            if a.get(key):
                imgs += [str(f.relative_to(p)) for f in _img_files(root / "img" / folder, a[key])]
        keys = {orig.lower(), (face or "").lower(), _translated(name, orig).lower()} - {""}
        imgs += [str(f.relative_to(p)) for f in pics if any(k and k in f.stem.lower() for k in keys)]
        chars.append({"name": _translated(name, orig), "original": orig, "images": imgs, "source": "RPG Maker actors"})
    return chars


CHAR_RX = re.compile(r'^\s*define\s+(\w+)\s*=\s*Character\((.*)\)\s*$', re.M)
NAME_RX = re.compile(r'^\s*(?:_\()?\s*["\']([^"\']+)["\']')
IMG_KW_RX = re.compile(r'image\s*=\s*["\']([\w ]+)["\']')
IMAGE_RX = re.compile(r'^\s*image\s+([\w ]+?)\s*=\s*["\']([^"\']+\.(?:png|jpg|jpeg|webp))["\']', re.M)


def renpy(name):
    from .adapters.renpy import game_dir
    p = projects.pdir(name)
    g = game_dir(p / "game")
    if not g:
        return []
    text = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in g.rglob("*.rpy")
                     if "/tl/" not in str(f).replace("\\", "/"))
    images = {}
    for tag, path in IMAGE_RX.findall(text):
        f = g / path
        if f.exists():
            images.setdefault(tag.split()[0].lower(), []).append(str(f.relative_to(p)))
    for f in (g / "images").rglob("*") if (g / "images").exists() else []:
        if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            images.setdefault(f.stem.split()[0].lower().split("_")[0], []).append(str(f.relative_to(p)))
    chars = []
    for var, args in CHAR_RX.findall(text):
        nm = NAME_RX.match(args)
        if not nm:
            continue
        disp = nm.group(1)
        im = IMG_KW_RX.search(args)
        shown = _translated(name, disp)
        keys = {(im.group(1) if im else var).split()[0].lower(), disp.lower(), shown.lower()}
        imgs = sorted({x for k in keys for x in images.get(k, [])})
        chars.append({"name": shown, "original": disp, "images": imgs, "source": "Ren'Py Character()"})
    return chars


MATCH_PROMPT = """Below are image/sprite names from a game and short text strings from it (likely character names, with
translations where known). Work out the game's named characters and which images show each one. Use only image
names from the list; a pattern with * is fine for families like "spr_lumi_*". Prefer the translated name. Ignore UI,
items, effects, backgrounds and tiles. If the names don't reveal any characters, reply {"characters": []}.
Reply with JSON only: {"characters": [{"name": "Lumi", "original": "ルミ", "images": ["spr_lumi_idle", "spr_lumi_*"]}]}"""

LOOK_PROMPT = """You are sorting a game's images by character. The contact sheets show numbered game images (the
number is in the top-left corner of each cell; grey = transparent). {refs}
For every numbered image that shows a character (a person or creature with a face: portraits, busts, CGs, battle
or walking sprites), say who it is. Use a known name when it's the same character (same hair, eyes, outfit, colours),
otherwise make a new label "Unknown A", "Unknown B", ... and reuse it for every image of that same character. An image
with several characters lists them all. If a name from the game's text is written on the image, you may use it.
Skip UI, items, effects, text boxes, backgrounds and tiles.
Reply with JSON only: {{"images": {{"12": ["Lumi"], "13": ["Lumi", "Unknown A"]}},
"new": {{"Unknown A": "short look, e.g. silver-haired girl in a white dress"}}}}"""

CELL, GRID = 256, 4                 # contact sheet: 4x4 cells of 256px = 1024px square
SHEETS_PER_CALL = 6                 # + 1 reference sheet = 7 images (vLLM is started with up to 8 per prompt)
MAX_LOOK = int(__import__("os").environ.get("MODSTUDIO_CHAR_LOOK_MAX", "480"))


def _candidates(name, p, log):
    """Every game image worth matching: exported GameMaker sprites (frame 0) and image files in the game folder,
    biggest first. Tiny things (< 48 px) are skipped as UI/effects."""
    from . import sprites
    from PIL import Image
    out = []
    for n, meta in sprites.game_sprites(p).items():
        f = p / "work" / "sprites" / n / "0.png"
        w, h = int(meta.get("width") or 0), int(meta.get("height") or 0)
        if f.exists() and min(w, h) >= 48:
            out.append({"key": n, "rel": f"work/sprites/{n}/0.png", "w": w, "h": h})
    game = p / "game"
    if game.exists():
        for f in list(game.rglob("*"))[:20000]:
            suf = f.suffix.lower()
            if suf not in (".png", ".jpg", ".jpeg", ".webp") + ENCRYPTED or not f.is_file():
                continue
            try:
                if suf in ENCRYPTED:                       # RPG Maker encrypted picture: decrypt to read its size
                    from . import art
                    with Image.open(io.BytesIO(art.read_game_image(name, str(f.relative_to(p))))) as im:
                        w, h = im.size
                else:
                    with Image.open(f) as im:
                        w, h = im.size
            except Exception:  # noqa: BLE001
                continue
            if min(w, h) >= 48:
                out.append({"key": f.stem, "rel": str(f.relative_to(p)), "w": w, "h": h})
    out.sort(key=lambda c: -c["w"] * c["h"])
    return out


def _name_strings(name):
    names = []
    for r in projects.load_strings(name):
        t = r.get("text", "").strip()
        if 1 <= len(t) <= 14 and "\n" not in t and not re.search(r"[.!?。！？、]", t):
            names.append(f"{t} => {r['out']}" if r.get("out") else t)
    for k, v in (projects.settings(name).get("glossary") or {}).items():
        names.append(f"{k} => {v}")
    return list(dict.fromkeys(names))[:600]


def _add(chars, cname, original, rel, source):
    cname = " ".join(re.sub(r"[,\"]", " ", cname).split())     # commas separate characters in training labels
    if not cname:
        return None
    c = chars.setdefault(cname.lower(), {"name": cname, "original": original or "", "images": [], "source": source})
    if original and not c["original"]:
        c["original"] = original
    if rel not in c["images"]:
        c["images"].append(rel)
    return c


def _by_names(name, cands, names, chars, log):
    """Pass 1: Qwen reads the image names (fast; works when sprites are named like spr_lumi_idle)."""
    from fnmatch import fnmatch
    from . import llm
    keys = {}
    for c in cands:
        keys.setdefault(c["key"].lower(), []).append(c["rel"])
    allk = list(dict.fromkeys(c["key"] for c in cands))
    for i in range(0, len(allk), 300):
        chunk = allk[i:i + 300]
        try:
            reply = llm.chat([{"role": "system", "content": MATCH_PROMPT},
                              {"role": "user", "content": "IMAGE NAMES:\n" + "\n".join(chunk) +
                               "\n\nSHORT TEXT STRINGS:\n" + "\n".join(names)}],
                             temperature=0.2, max_tokens=4000, think=False)
            data = llm.extract_json(reply).get("characters", [])
        except Exception as e:  # noqa: BLE001
            log(f"  name matching failed on part {i // 300 + 1}: {e}")
            continue
        for c in data if isinstance(data, list) else []:
            if not isinstance(c, dict) or not c.get("name"):
                continue
            for pat in c.get("images") or []:
                pat = str(pat).lower()
                hits = [k for k in keys if fnmatch(k, pat)] if "*" in pat else ([pat] if pat in keys else [])
                for k in hits:
                    for rel in keys[k]:
                        _add(chars, str(c["name"]).strip(), c.get("original", ""), rel, "Qwen (image names)")


def _sheet(tiles, labels):
    """Contact sheet PNG (data URL) of up to 16 images, each cell labelled."""
    import base64
    import io
    from PIL import Image, ImageDraw, ImageFont
    from . import art
    sheet = Image.new("RGB", (CELL * GRID, CELL * GRID), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:
        font = ImageFont.load_default()
    for i, (t, lab) in enumerate(zip(tiles, labels)):
        x, y = (i % GRID) * CELL, (i // GRID) * CELL
        try:
            im = Image.open(io.BytesIO(art.read_game_image(t["project"], t["rel"]))).convert("RGBA")
        except Exception:  # noqa: BLE001
            continue
        w, h = im.size
        k = (CELL - 8) / max(w, h)
        im = im.resize((max(1, int(w * k)), max(1, int(h * k))),
                       Image.NEAREST if max(w, h) < CELL else Image.LANCZOS)
        cell = Image.new("RGBA", (CELL - 4, CELL - 4), (150, 150, 150, 255))
        cell.alpha_composite(im, ((CELL - 4 - im.width) // 2, (CELL - 4 - im.height) // 2))
        sheet.paste(cell.convert("RGB"), (x + 2, y + 2))
        tb = draw.textbbox((x + 4, y + 4), lab, font=font)
        draw.rectangle((tb[0] - 3, tb[1] - 3, tb[2] + 3, tb[3] + 3), fill=(0, 0, 0))
        draw.text((x + 4, y + 4), lab, fill=(255, 255, 0), font=font)
    buf = io.BytesIO()
    sheet.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _by_looks(name, cands, names, chars, log, progress=None):
    """Pass 2: Qwen looks at contact sheets of the images and groups them by character, using the characters
    already known as a labelled reference sheet so the same person keeps the same name across batches."""
    from . import llm
    done = {rel for c in chars.values() for rel in c["images"]}
    todo = [dict(c, project=name) for c in cands if c["rel"] not in done and min(c["w"], c["h"]) >= 64][:MAX_LOOK]
    if not todo:
        return
    per_call = GRID * GRID * SHEETS_PER_CALL
    calls = (len(todo) + per_call - 1) // per_call
    log(f"Qwen is looking at {len(todo)} image(s) ({calls} batch(es)) ...")
    looks = {}
    for b in range(calls):
        batch = todo[b * per_call:(b + 1) * per_call]
        content = []
        known = [c for c in chars.values() if c["images"]][:GRID * GRID]
        if known:
            content.append({"type": "image_url", "image_url": {"url": _sheet(
                [{"project": name, "rel": c["images"][0]} for c in known], [c["name"] for c in known])}})
        for s in range(0, len(batch), GRID * GRID):
            tiles = batch[s:s + GRID * GRID]
            content.append({"type": "image_url", "image_url": {"url": _sheet(
                tiles, [str(b * per_call + s + j + 1) for j in range(len(tiles))])}})
        refs = ("The FIRST image is a reference sheet of the known characters, labelled with their names: "
                + ", ".join(c["name"] + (f" ({looks[c['name']]})" if c["name"] in looks else "") for c in known)
                + ".") if known else "No characters are known yet."
        text = (LOOK_PROMPT.format(refs=refs) +
                (("\n\nShort text strings from the game (names may be among them):\n" + "\n".join(names[:200]))
                 if names else ""))
        content.insert(0, {"type": "text", "text": text})
        try:
            reply = llm.chat([{"role": "user", "content": content}], temperature=0.2, max_tokens=6000, think=False)
            data = llm.extract_json(reply)
        except Exception as e:  # noqa: BLE001
            log(f"  batch {b + 1}: Qwen couldn't look at the images ({e})")
            continue
        looks.update({str(k): str(v) for k, v in (data.get("new") or {}).items()})
        n = 0
        for num, who in (data.get("images") or {}).items():
            try:
                t = todo[int(num) - 1]
            except (ValueError, IndexError):
                continue
            for cname in (who if isinstance(who, list) else [who]):
                cname = str(cname).strip()
                if cname:
                    _add(chars, cname, "", t["rel"], "Qwen (looked at the images)")
                    n += 1
        log(f"  batch {b + 1}/{calls}: matched {n} image(s)")
        if progress:
            progress(b + 1, calls)
    for c in chars.values():                       # "Unknown A" -> "Unknown A (silver-haired girl)"
        if c["name"] in looks and c["name"].lower().startswith("unknown"):
            look = re.sub(r"[,\"'()]", " ", looks[c["name"]])[:40].strip()
            c["name"] = f"{c['name']} ({' '.join(look.split())})" if look else c["name"]


def via_qwen(name, log=print, progress=None):
    """GameMaker (or any engine without a character table): Qwen matches image names to the game's character
    names, then looks at the images themselves to sort the rest by character."""
    p = projects.pdir(name)
    cands = _candidates(name, p, log)
    if not cands:
        if projects.settings(name).get("engine") == "gamemaker":
            log("No sprites have been exported from this game yet: click Prepare on the Project tab, then try again.")
        else:
            log("No images (48 px or bigger) were found in the game files.")
        return []
    names = _name_strings(name)
    log(f"Matching {len(cands)} game image(s) with {len(names)} possible name(s) ...")
    chars = {}
    _by_names(name, cands, names, chars, log)
    if chars:
        log("  from image names: " + ", ".join(f"{c['name']} ({len(c['images'])})" for c in chars.values()))
    _by_looks(name, cands, names, chars, log, progress)
    return list(chars.values())


ENCRYPTED = (".rpgmvp", ".png_")


def stills_by_looks(name, chars, log=print, progress=None):
    """RPG Maker: the actor table gives faces and sprites, but CGs/stills in img/pictures rarely carry the actor's
    name. Qwen looks at the unmatched stills next to the actors' art and sorts them (new people become Unknown A...)."""
    p = projects.pdir(name)
    known = {c["name"].lower(): dict(c, images=list(c["images"])) for c in chars}
    done = {rel for c in chars for rel in c["images"]}
    cands = [c for c in _candidates(name, p, log)
             if "/img/pictures/" in "/" + c["rel"].replace("\\", "/") and c["rel"] not in done]
    if not cands:
        return chars
    log(f"Sorting {len(cands)} still(s) from img/pictures by who's in them ...")
    before = {k: len(c["images"]) for k, c in known.items()}
    _by_looks(name, cands, _name_strings(name), known, log, progress)
    added = {c["name"]: len(c["images"]) - before.get(k, 0) for k, c in known.items()
             if len(c["images"]) > before.get(k, 0)}
    if added:
        log("  stills matched: " + ", ".join(f"{n} +{k}" for n, k in added.items()))
    return list(known.values())


def find(name, log=print, progress=None):
    eng = projects.settings(name).get("engine")
    chars = []
    if eng == "rpgmaker":
        chars = rpgmaker(name)
        if any(c["images"] for c in chars):
            chars = stills_by_looks(name, chars, log, progress)
    elif eng == "renpy":
        chars = renpy(name)
    if not any(c["images"] for c in chars):
        chars = via_qwen(name, log, progress) or chars
    chars = [c for c in chars if c["images"]]
    out = projects.pdir(name) / "work" / "characters.json"
    out.write_text(json.dumps(chars, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Found {len(chars)} character(s): " + ", ".join(f"{c['name']} ({len(c['images'])})" for c in chars))
    if any(c["name"].lower().startswith("unknown") for c in chars):
        log("Click ✎ next to an Unknown character to give it its real name.")
    return chars


def rename(name, old, new):
    """Rename a character in the map and in the training labels (merging if the new name already exists)."""
    from . import style
    new = (new or "").strip()
    if not new or new == old:
        return False
    chars = load(name)
    target = next((c for c in chars if c["name"].lower() == new.lower()), None)
    for c in list(chars):
        if c["name"] == old:
            if target and target is not c:
                target["images"] += [i for i in c["images"] if i not in target["images"]]
                chars.remove(c)
            else:
                c["name"] = new
    (projects.pdir(name) / "work" / "characters.json").write_text(
        json.dumps(chars, ensure_ascii=False, indent=1), encoding="utf-8")
    cfg = style.config_for(name)
    for t in cfg.get("train", []):
        parts = style.split_chars(t.get("character", ""))
        if old in parts:
            t["character"] = ", ".join(dict.fromkeys(new if x == old else x for x in parts))
    style.save_config(name, cfg)
    return True


def load(name):
    f = projects.pdir(name) / "work" / "characters.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def apply(name, per_character=12, only=None):
    """Label the training set from the character map: every matched image gets its character's name, and up to
    `per_character` images per character are added (largest first, so CGs/portraits beat tiny sprites)."""
    from . import style
    from PIL import Image
    import io
    from . import art
    cfg = style.config_for(name)
    train = {t["path"]: t for t in cfg.get("train", [])}
    added = 0
    for c in load(name):
        if only and c["name"] not in only:
            continue
        sized = []
        for rel in c["images"]:
            try:
                im = Image.open(io.BytesIO(art.read_game_image(name, rel)))
                w, h = im.size
            except Exception:  # noqa: BLE001
                continue
            if w >= 64 and h >= 64 and not art.is_blank(im):
                sized.append((w * h, rel))
        for _, rel in sorted(sized, reverse=True)[:per_character]:
            if rel in train:
                names = style.split_chars(train[rel].get("character", ""))
                if c["name"] not in names:
                    train[rel]["character"] = ", ".join(names + [c["name"]])
            else:
                train[rel] = {"path": rel, "character": c["name"]}
                added += 1
    style.save_config(name, {"train": list(train.values())})
    return added
