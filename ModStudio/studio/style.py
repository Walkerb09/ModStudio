"""Game style: make new art look exactly like the game's own art, including its characters.

Two tools, both per project (settings key "art_style"), both applied automatically to every generation (Art tab and
Qwen's ART tool):
- Style references: up to 4 game images. IP-Adapter in style-only mode (InstantStyle: only the "up block_0" style
  layer), so the look carries over without copying the content. No training.
- Trained game style: an SDXL/Animagine LoRA trained on 15-60 of the game's images (diffusers'
  train_text_to_image_lora_sdxl.py). Qwen captions each image; every caption starts with the style tag, and images
  labelled with a character also get that character's tag, so ONE LoRA learns the style and every character.
"""
import json
import os
import re
import sys
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, projects

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".rpgmvp", ".png_")
DEFAULT = {"refs": [], "ref_strength": 0.6, "use_refs": True,
           "train": [],                 # [{"path": project-relative, "character": "" or name}]
           "char_refs": {},             # {character: path} - the image the image check compares that character to
           "lora": None,                # {"file", "base", "trigger", "characters": [{"name","tag"}], "trained"}
           "use_lora": True, "lora_scale": 0.9}
PAUSE_FLAG = Path(os.environ.get("MODSTUDIO_HOME", "/workspace/modstudio")) / "pause_vllm"
_train_lock = threading.Lock()


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "x"


def config_for(name):
    cfg = dict(DEFAULT)
    cfg.update(projects.settings(name).get("art_style") or {})
    return cfg


def save_config(name, cfg):
    cur = config_for(name)
    cur.update(cfg)
    cur["refs"] = list(dict.fromkeys(cur.get("refs") or []))[:4]
    projects.save_settings(name, {"art_style": cur})
    return cur


def style_trigger(name):
    return f"{slug(name)}_style"


TAG_STOP = {"the", "of", "a", "an", "and", "de", "von", "van", "no", "la", "le"}


def char_tag(project, character, names=None):
    """A short, distinctive training tag for a character: only the words that set this name apart from the game's
    other characters ("Goddess of Magic" next to "Goddess of Light" -> "magic"), plus a 2-character code so it's a
    rare token the model can't confuse with a normal word or another character. Same name -> same tag."""
    import hashlib
    if names is None:
        try:
            names = characters(config_for(project))
        except FileNotFoundError:
            names = []
    names = list(dict.fromkeys(list(names) + [character]))
    words = [w for w in slug(character).split("_") if w]
    others = [set(slug(n).split("_")) for n in names if n.lower() != character.lower()]
    shared = {w for w in words if any(w in o for o in others)}
    distinct = [w for w in words if w not in shared and w not in TAG_STOP] or \
        [w for w in words if w not in TAG_STOP] or words or ["char"]
    code = hashlib.md5(character.strip().lower().encode("utf-8")).hexdigest()
    letters = "".join(ch for ch in code if ch.isalpha())[:1] or "q"
    return f"{'_'.join(distinct)[:18]}_{letters}{code[-1]}"


def split_chars(value):
    """One image can show several characters: "Lumi, Aria" -> ["Lumi", "Aria"]."""
    return [c.strip() for c in re.split(r"[,;/&+]| and ", value or "") if c.strip()]


def characters(cfg):
    return sorted({c for t in cfg.get("train", []) for c in split_chars(t.get("character", ""))})


# --- finding the game's images ---------------------------------------------------------------
def _guess_character(path):
    stem = Path(path).parent.name if Path(path).stem.isdigit() else Path(path).stem
    stem = re.sub(r"^(spr|bg|cg|img|pic|face|faces|tachie|stand|char|chara|ev|event)[_-]?", "", stem, flags=re.I)
    stem = re.sub(r"[_-]?(\d+|idle|walk|run|talk|happy|sad|angry|normal|smile|a|b|c)$", "", stem, flags=re.I)
    return stem if 2 <= len(stem) <= 24 and not stem.isdigit() else ""


def candidates(name, limit=1500):
    """Images worth using for style/LoRA training: your own images in the project's training/ folder first, then the
    game's CGs, portraits and sprites (first frame), largest first."""
    from PIL import Image
    p = projects.pdir(name)
    out = []
    roots = [p / "training", p / "game", p / "work" / "sprites",     # training/: images you added yourself
             p / "work" / "manga" / "panels"]                         # a manga being turned into a game: its art
    for root in roots:
        if not root.exists():
            continue
        for f in root.rglob("*"):
            if len(out) >= limit * 3:
                break
            if f.suffix.lower() not in IMG_EXT or not f.is_file():
                continue
            if root.name == "sprites" and f.stem != "0":        # one frame per sprite is enough
                continue
            try:
                if f.suffix.lower() in (".rpgmvp", ".png_"):
                    from . import art
                    import io
                    im = Image.open(io.BytesIO(art.read_game_image(name, str(f.relative_to(p)))))
                else:
                    im = Image.open(f)
                w, h = im.size
            except Exception:  # noqa: BLE001
                continue
            if w < 64 or h < 64:
                continue
            rel = str(f.relative_to(p))
            parts = Path(rel).parts
            sug = parts[1] if parts[0] == "training" and len(parts) > 2 else _guess_character(rel)
            out.append({"path": rel, "w": w, "h": h, "suggest": sug})
    # images the character map knows about (incl. single faces cut from face sheets), with the character's name
    from . import characters as chmap
    known = {x["path"]: x for x in out}
    for c in chmap.load(name):
        for rel in c["images"]:
            if rel in known:
                known[rel]["suggest"] = c["name"]
            elif "#crop=" in rel:
                w, h = [int(v) for v in rel.split("#crop=")[1].split(",")[2:]]
                known[rel] = {"path": rel, "w": w, "h": h, "suggest": c["name"]}
                out.append(known[rel])
    out.sort(key=lambda x: (not x["path"].startswith("training/"), -x["w"] * x["h"]))
    return out[:limit]


# --- style application (used by art.generate) ----------------------------------------------------
def prompt_prefix(name, mid, wanted_characters=None):
    """Tags to put in front of the prompt: the trained style's trigger + character tags, and the trigger words of
    imported character LoRAs for the requested characters."""
    from . import charlora
    cfg = config_for(name)
    lora = cfg.get("lora")
    wanted = [str(c) for c in wanted_characters or []]
    imported = charlora.for_characters(name, wanted)
    imp = {m["name"].lower(): m for m in imported}
    tags = []
    if cfg.get("use_lora") and lora and lora.get("base") == mid and Path(lora.get("file", "")).exists():
        tags.append(lora["trigger"])
        known = {c["name"].lower(): c for c in lora.get("characters", [])}
        found = [known[c.lower()] for c in wanted if c.lower() in known]
        tags += [c["tag"] for c in found]
        if len(wanted) == 1 and found and not (imp.get(found[0]["name"].lower()) or {}).get("look"):
            tags += found[0].get("look", [])[:8]   # one character: repeat their usual look (with several, colours mix)
    for m in imported:
        tags += charlora.prompt_tags(m, one=len(wanted) == 1)
    return ", ".join(dict.fromkeys(t for t in tags if t))


def known_looks(name, mid=None):
    """{character lower: look tags} from the trained style (when active for mid) and imported LoRAs (they win)."""
    from . import charlora
    cfg = config_for(name)
    lora = cfg.get("lora") or {}
    out = {}
    if cfg.get("use_lora") and (mid is None or lora.get("base") == mid):
        out = {c["name"].lower(): list(c.get("look", [])) for c in lora.get("characters", [])}
    for m in charlora.enabled(name):
        if m.get("look"):
            out[m["name"].lower()] = list(m["look"])
        else:
            out.setdefault(m["name"].lower(), [])
    return out


COLOUR_RX = re.compile(r"^\s*(?:light |dark |pale |bright |deep )?(?:[a-z]+(?:-| and |/))?"
                       r"(?:aqua|black|blonde|blond|blue|brown|green|grey|gray|orange|pink|purple|red|silver|white|"
                       r"yellow|violet|lavender|platinum blonde|teal|cyan|magenta|gold|golden|crimson|"
                       r"multicolored|two-tone|gradient|streaked|rainbow)\s+(hair|eyes)\s*$", re.I)


# body tags that exclude each other: a character has one chest size and one height
BODY_KINDS = {
    "chest": {"flat chest", "small breasts", "medium breasts", "large breasts", "huge breasts", "gigantic breasts"},
    "height": {"petite", "tall", "very tall", "tall female", "tall male", "short stature"},
    "skin": {"pale skin", "fair skin", "white skin", "tan", "tanned", "tan skin", "dark skin", "dark-skinned female",
             "dark-skinned male", "brown skin", "olive skin", "grey skin", "gray skin", "blue skin", "green skin",
             "red skin", "purple skin", "colored skin"},
    "hair length": {"very short hair", "short hair", "medium hair", "long hair", "very long hair",
                    "absurdly long hair"},
}


def _kind(tag):
    """Which exclusive trait a tag sets: 'hair'/'eyes' (colour), 'chest', 'height', 'skin', 'hair length', or None."""
    t = tag.strip().lower()
    m = COLOUR_RX.match(t)
    if m:
        return m.group(1).lower()
    return next((k for k, v in BODY_KINDS.items() if t in v), None)


def drop_conflicts(name, mid, prompt, wanted_characters):
    """Hair/eye colour, hair length, skin tone, chest size and height tags in a prompt that contradict the trained or
    imported characters' looks are dropped (a wrong tag beats the LoRA). Only colours no requested character has are
    removed, so 'Lumi, Aria' scenes keep both characters' real colours. -> (prompt, [dropped tags])"""
    if not wanted_characters:
        return prompt, []
    known = known_looks(name, mid)
    looks_ = [known.get(str(c).lower()) for c in wanted_characters]
    if any(not lk for lk in looks_):
        return prompt, []                      # someone in the scene has no known look: leave colours alone
    allowed = {t.lower() for lk in looks_ for t in lk}
    per = [{k for t in lk for k in [_kind(t)] if k} for lk in looks_]
    kinds = set.intersection(*per) if per else set()   # only when EVERY character's hair (or eye) colour is known
    if not kinds:
        return prompt, []
    keep, dropped = [], []
    for t in prompt.split(","):
        k = _kind(t)
        if k and k in kinds and t.strip().lower() not in allowed:
            dropped.append(t.strip())
        else:
            keep.append(t)
    return ",".join(keep).strip(" ,"), dropped


def set_look(name, character, look):
    """Edit a trained character's saved look (the tags added for them and checked by the image check)."""
    cfg = config_for(name)
    lora = cfg.get("lora") or {}
    tags = [t.strip() for t in (look if isinstance(look, list) else str(look).split(",")) if t.strip()]
    for c in lora.get("characters", []):
        if c["name"].lower() == character.lower():
            c["look"] = list(dict.fromkeys(tags))
            save_config(name, {"lora": lora})
            return c["look"]
    raise KeyError(f"{character} isn't in the trained style")


def lora_for(name, mid):
    cfg = config_for(name)
    lora = cfg.get("lora")
    if cfg.get("use_lora") and lora and lora.get("base") == mid and Path(lora.get("file", "")).exists():
        return lora["file"], float(cfg.get("lora_scale") or 0.9)
    return None, 0.0


def ref_images(name):
    """Style reference images (RGB, white behind transparency), or [] when off."""
    cfg = config_for(name)
    if not (cfg.get("use_refs") and cfg.get("refs")):
        return [], 0.0
    import io
    from PIL import Image
    from . import art
    ims = []
    for rel in cfg["refs"][:4]:
        try:
            im = Image.open(io.BytesIO(art.read_game_image(name, rel))).convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            ims.append(bg.convert("RGB"))
        except Exception:  # noqa: BLE001
            pass
    return ims, float(cfg.get("ref_strength") or 0.6)


def instantstyle_scale(strength):
    """Style-only IP-Adapter scale (InstantStyle): only the 'up block_0' style layer, everything else 0."""
    return {"up": {"block_0": [0.0, float(strength), 0.0]}}


# --- training ------------------------------------------------------------------------------------
CAPTION_TAGS = ("Describe this game image as Danbooru tags for training an image model. Content only: number of "
                "people (1girl, 1boy, 2girls, multiple girls...), hair, eyes, clothing, accessories, pose, expression, "
                "view, interaction between characters (holding hands, hug, looking at another, facing each other...), "
                "objects, background. No style, artist, quality or rating tags. Reply with the comma-separated tags only.")
CAPTION_TEXT = ("Describe this game image in one plain sentence for training an image model: who/what is shown, "
                "their look and pose, and the background. Don't describe the art style. Reply with the sentence only.")


# Tags that describe how a character always looks. When most of a character's images share one of these, it's
# left OUT of that character's captions, so the character's tag learns it (a trait spelled out in every caption
# stays promptable instead, which is why colours and outfits drift).
LOOK_RX = re.compile(r"\b(hair|eyes?|bangs|ponytail|twintails|braids?|ahoge|sidelocks|bun|dress|shirt|blouse|skirt|"
                     r"jacket|coat|uniform|armou?r|gloves?|boots|shoes|thighhighs|stockings|socks|pantyhose|ribbons?|"
                     r"bows?|hat|headband|hairband|ornament|earrings?|necklace|choker|cape|cloak|robe|kimono|hood|"
                     r"sleeves|collar|belt|shorts|pants|apron|bikini|swimsuit|leotard|bodysuit|wings|horns|tail|"
                     r"ears|glasses|scarf|necktie|tie|mask|crown|tiara|skin|freckles|mole|scar|tattoo|halo|vest|"
                     r"corset|bodice|veil|hairpin|hairclips?|jewelry|jewellery|bracelet|pendant|brooch|gem|jewel|"
                     r"beret|headdress|headpiece|circlet|flower|sash|anklet|armband|wristband|armlet|scrunchie|"
                     r"beads|bell|feather|elf|demon|cat|fox|"
                     # body type: build, height, figure
                     r"breasts|chest|petite|tall|muscular|curvy|plump|chubby|slim|slender|skinny|stocky|toned|abs|"
                     r"thighs|hips|waist|build|figure|height)\b", re.I)


# ...but never expressions, eye/mouth states, gaze or poses, even though they mention eyes, hands or hips
NOT_LOOK_RX = re.compile(r"\b(closed|open|half-closed|half closed|one|narrowed|wide|crossed|rolling|heart-shaped|"
                         r"glowing)[ -](eyes?|mouth)\b|\bwide-eyed\b|\bwink|\blooking\b|\beyes visible\b|"
                         r"\bhands? on\b|\bhand in\b|\bhands? up\b|\bholding\b|\barms?\b|\blegs? (up|apart|crossed)\b|"
                         r"\bspread\b|\bsmil|\bfrown|\bblush|\btears?\b|\bcrying|\bsweat|\bexpression|"
                         r"\bfrom (side|behind|above|below)\b|\bupper body\b|\bfull body\b|\bcowboy shot\b|"
                         r"\bsitting\b|\bstanding\b|\blying\b|\bkneeling\b|\bnude\b|\bnaked\b|\bwet\b", re.I)


def is_look_tag(t):
    return bool(LOOK_RX.search(t)) and not NOT_LOOK_RX.search(t)


def _tags(desc):
    return [t.strip() for t in (desc or "").split(",") if t.strip()]


def core_looks(rows):
    """rows: [(characters, tags)]. For each character, the look tags shared by at least half of the images that
    show them alone (and at least 2 of them)."""
    import math
    looks = {}
    for c in {c for chars, _ in rows for c in chars}:
        solo = [tags for chars, tags in rows if chars == [c]]
        if len(solo) < 2:
            continue
        counts = {}
        for tags in solo:
            for t in dict.fromkeys(x.lower() for x in tags if is_look_tag(x)):
                counts[t] = counts.get(t, 0) + 1
        need = max(2, math.ceil(len(solo) * 0.5))
        looks[c] = [t for t, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= need][:12]
    return looks


def clean_captions(pending, looks, log=print):
    """Caption mistakes teach mismatches: a solo image tagged 'blue eyes' for a purple-eyed character teaches blue.
    - solo image, ONE trait contradicts the character's usual look (hair colour, eye colour, skin, hair length):
      that tag is a caption mistake -> dropped;
    - solo image, TWO or more contradict: it's probably another character or a mislabel -> left out of training;
    - several characters in one image: hair/eye colour tags can't say whose they are, so they'd teach the colours
      to mix -> dropped (each character's tag carries their colours).
    -> (pending, excluded [{"path", "character", "why"}])"""
    out, excluded = [], []
    for fn, rel, chars, desc in pending:
        tags = _tags(desc)
        if len(chars) == 1 and looks.get(chars[0]):
            core = looks[chars[0]]
            core_kinds = {}
            for t in core:
                k = _kind(t)
                if k:
                    core_kinds.setdefault(k, set()).add(t.lower())
            wrong = [t for t in tags if _kind(t) in core_kinds and t.lower() not in core_kinds[_kind(t)]]
            if len({_kind(t) for t in wrong}) >= 2:
                excluded.append({"path": rel, "character": chars[0], "why": "doesn't look like their other images: "
                                 + ", ".join(wrong)})
                log(f"  left out {rel}: tagged {', '.join(wrong)}, but {chars[0]} usually has "
                    f"{', '.join(t for t in core if _kind(t))} (another character, or a mislabel?)")
                continue
            if wrong:
                log(f"  {rel}: dropped '{wrong[0]}' (a caption mistake: {chars[0]} has "
                    f"{', '.join(sorted(core_kinds[_kind(wrong[0])]))})")
                tags = [t for t in tags if t not in wrong]
        elif len(chars) > 1:
            cols = [t for t in tags if _kind(t) in ("hair", "eyes")]
            if cols:
                tags = [t for t in tags if t not in cols]
        out.append((fn, rel, chars, ", ".join(tags)))
    return out, excluded


def _square(im, size=1024):
    from PIL import Image
    im = im.convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    im = bg.convert("RGB")
    w, h = im.size
    side = max(w, h)
    sq = Image.new("RGB", (side, side), (255, 255, 255))
    sq.paste(im, ((side - w) // 2, (side - h) // 2))
    return sq.resize((size, size), Image.NEAREST if side < 256 else Image.LANCZOS)


def prepare_dataset(name, mid, log=print, caption_fn=None):
    """Square, white-backed 1024px copies + metadata.jsonl with captions: style tag, character tag, Qwen's tags."""
    import io
    from PIL import Image
    from . import art, coder, llm
    cfg = config_for(name)
    items = cfg.get("train") or []
    if len(items) < 5:
        raise RuntimeError("pick at least 5 game images for training (15-60 is best)")
    d = projects.pdir(name) / "work" / "style" / "dataset"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    trigger = style_trigger(name)
    tags_mode = mid != "sdxl"
    rows = []

    def default_caption(rel):
        url, _ = coder.image_for_model(name, rel, max_side=768)
        out = llm.chat([{"role": "user", "content": [{"type": "text", "text": CAPTION_TAGS if tags_mode else CAPTION_TEXT},
                                                     {"type": "image_url", "image_url": {"url": url}}]}],
                       temperature=0.2, max_tokens=300, think=False)
        return out.strip().strip(".").replace("\n", " ")
    caption = caption_fn or default_caption
    if caption_fn is None:
        wait_for_model(log)
    pending = []
    for i, it in enumerate(items):
        rel = it["path"]
        try:
            im = Image.open(io.BytesIO(art.read_game_image(name, rel)))
        except Exception as e:  # noqa: BLE001
            log(f"  skipped {rel}: {e}")
            continue
        if art.is_blank(im):
            log(f"  skipped {rel}: blank or a single colour (e.g. a hit-flash copy), it would teach nothing useful")
            continue
        fn = f"{i:03d}.png"
        _square(im).save(d / fn)
        try:
            desc = caption(rel)
        except Exception as e:  # noqa: BLE001
            log(f"  caption failed for {rel} ({e}); using tags only")
            desc = ""
        pending.append((fn, rel, split_chars(it.get("character", "")), desc))
        log(f"  captioned {i + 1}/{len(items)} {rel}")
    looks = core_looks([(chars, _tags(desc)) for _, _, chars, desc in pending]) if tags_mode else {}
    for c, lk in looks.items():
        if lk:
            log(f"  {c} always has: {', '.join(lk)} -> learned by the {char_tag(name, c)} tag")
    pending, excluded = clean_captions(pending, looks, log) if tags_mode else (pending, [])
    if excluded:
        (d / "excluded.json").write_text(json.dumps(excluded, ensure_ascii=False), encoding="utf-8")
    for fn, rel, chars, desc in pending:
        drop = {t for c in chars for t in looks.get(c, [])}
        kept = [t for t in _tags(desc) if t.lower() not in drop] if tags_mode else ([desc] if desc else [])
        parts = [trigger] + [char_tag(name, c) for c in chars] + kept   # every character in the image gets a tag
        rows.append({"file_name": fn, "text": ", ".join(parts)})
        log(f"  {rel}: {rows[-1]['text'][:140]}")
    (d / "looks.json").write_text(json.dumps(looks, ensure_ascii=False), encoding="utf-8")
    try:
        from . import layout
        layout.save_library(name, [{"path": rel, "characters": chars, "tags": desc} for _, rel, chars, desc in pending])
    except Exception as e:  # noqa: BLE001
        log(f"  (layout library not saved: {e})")
    (d / "metadata.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return d, rows


def balance_warnings(cfg):
    """Plain-language problems with the training set that make characters come out wrong."""
    solo, total = {}, {}
    for t in cfg.get("train", []):
        cs = split_chars(t.get("character", ""))
        for c in cs:
            total[c] = total.get(c, 0) + 1
        if len(cs) == 1:
            solo[cs[0]] = solo.get(cs[0], 0) + 1
    out = []
    for c in sorted(total):
        if solo.get(c, 0) < 4:
            out.append(f"{c} has only {solo.get(c, 0)} image(s) of them alone; 4+ lets training learn their usual "
                       "hair, eyes, body type and outfit (with fewer, those may drift)")
    counts = {c: total[c] for c in total}
    if len(counts) > 1 and max(counts.values()) > 3 * min(counts.values()):
        big = max(counts, key=counts.get)
        small = min(counts, key=counts.get)
        out.append(f"uneven: {big} has {counts[big]} images, {small} only {counts[small]}; {small} may come out "
                   f"looking like {big}. Aim for similar numbers (10-20 each)")
    return out


TEST_PROMPT = "solo, full body, standing, looking at viewer, simple background, white background"


def test_characters(name, log=print, progress=None, only=None):
    """Draw each trained character once on a plain background and let Qwen score it against their game art.
    -> [{"name", "score", "ok", "problems", "file"}]"""
    from . import art
    from . import charlora
    cfg = config_for(name)
    lora = cfg.get("lora") or {}
    mid = art.model_id(name)
    styled = bool(lora.get("base") == mid and cfg.get("use_lora"))
    imported = {m["name"].lower(): m for m in charlora.enabled(name)}
    names = ([c["name"] for c in lora.get("characters", [])] if styled else []) + \
        [m["name"] for m in imported.values()]
    chars = list(dict.fromkeys(c for c in names if not only or c.lower() in {o.lower() for o in only}))[:12]
    if not chars:
        if not styled and not imported:
            raise RuntimeError("train the game style for the selected image model first (and keep it switched on), "
                               "or import a character LoRA")
        raise RuntimeError("no characters to test (label images with character names and train, or import a "
                           "character LoRA)")
    res = []
    for i, c in enumerate(chars):
        log(f"Testing {c} ({i + 1}/{len(chars)}) ...")
        files = art.generate(name, TEST_PROMPT, style="none", width=832, height=1216, count=1, characters=[c],
                             check=True, check_tries=1, progress=lambda m: None)
        try:
            meta = json.loads((projects.pdir(name) / "art" / (files[0] + ".json")).read_text(encoding="utf-8"))
        except (OSError, ValueError, IndexError):
            meta = {}
        chk = meta.get("check") or {}
        r = {"name": c, "score": chk.get("score"), "ok": chk.get("ok"), "problems": chk.get("problems", []),
             "file": files[0] if files else None}
        res.append(r)
        try:
            from . import vislib
            im = imported.get(c.lower())
            setup = {"model": mid, "lora": ("imported:" + im["slug"]) if im else "trained game style",
                     "weight": im["weight"] if im else cfg.get("lora_scale"), "styled": styled}
            vislib.record_test(c, name, r["score"], r["problems"], setup)
        except Exception:  # noqa: BLE001
            pass
        log(f"  {c}: " + (f"{r['score']:g}/10" if r["score"] is not None else "unchecked") +
            (" - " + "; ".join(r["problems"][:3]) if r["problems"] else ""))
        if progress:
            progress(i + 1, len(chars))
    weak = [r["name"] for r in res if r["score"] is not None and r["score"] < 7]
    if weak:
        log("Weak: " + ", ".join(weak) + ". Add more images of them alone (portraits and full body, 10-20), "
            "check their labels, then train again.")
    else:
        log("All characters came out right. The test images are in the gallery.")
    return res


PICK_SEEDS = (1234, 98765)
PICK_CHARS = 3


def pick_best(name, mid, meta, cands, log=print, cancel=None, generate=None):
    """Draw the main characters with each candidate LoRA (same seeds) and let Qwen score them against the game art:
    the one whose characters come out most like themselves, with the fewest broken bodies, wins. A tie goes to the
    earlier one (less over-trained). -> (label, path)"""
    from . import art
    generate = generate or art.generate
    counts = {}
    for t in config_for(name).get("train", []):
        cs = split_chars(t.get("character", ""))
        if len(cs) == 1:
            counts[cs[0]] = counts.get(cs[0], 0) + 1
    chars = [c["name"] for c in meta["characters"]]
    chars = sorted(chars, key=lambda c: -counts.get(c, 0))[:PICK_CHARS]
    wait_for_model(log)
    log(f"Comparing {len(cands)} versions of the training ({', '.join(l for l, _ in cands)}) on "
        f"{', '.join(chars)} ...")
    results = []
    for label, path in cands:
        save_config(name, {"lora": dict(meta, file=str(path)), "use_lora": True})
        scores, broken, probs = [], 0, []
        for c in chars:
            for seed in PICK_SEEDS:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("stopped")
                files = generate(name, TEST_PROMPT, style="none", width=832, height=1216, count=1, characters=[c],
                                 seed=seed, check=True, check_tries=1, progress=lambda m: None)
                try:
                    chk = json.loads((projects.pdir(name) / "art" / (files[0] + ".json")).read_text(
                        encoding="utf-8")).get("check") or {}
                except (OSError, ValueError, IndexError):
                    chk = {}
                if chk.get("score") is not None:
                    scores.append(float(chk["score"]))
                pr = chk.get("problems") or []
                broken += sum(1 for x in pr if re.search(r"anatom|limb|finger|merged|broken|extra (arm|leg|hand|head)|"
                                                       r"missing (arm|leg|hand)|deform|distort|morph", str(x), re.I))
                probs += [str(x) if str(x).lower().startswith(c.lower()) else f"{c}: {x}" for x in pr[:2]]
                for f in files or []:                    # comparison images: not for the gallery
                    for g in (projects.pdir(name) / "art" / f, projects.pdir(name) / "art" / (f + ".json")):
                        g.unlink(missing_ok=True)
        avg = sum(scores) / len(scores) if scores else 0.0
        val = avg - 0.5 * broken
        results.append((val, avg, broken, label, path, probs))
        log(f"  {label}: {avg:.1f}/10 average, {broken} broken-body problem(s)" +
            (f" ({'; '.join(probs[:3])})" if probs else ""))
    top = max(r[0] for r in results)
    best = next(r for r in results if r[0] >= top - 0.25)      # first within reach of the top: the earliest
    log(f"Best: {best[3]} ({best[1]:.1f}/10)." + ("" if best is results[-1] else
                                                   " The end of training scored lower: it was starting to over-train."))
    return best[3], best[4]


def _script_path(log=print):
    """diffusers' SDXL LoRA training script, the version matching the installed diffusers (newer ones refuse to
    run on an older diffusers)."""
    tools = config.TOOLS / "train"
    tools.mkdir(parents=True, exist_ok=True)
    import diffusers
    ver = diffusers.__version__
    dst = tools / f"train_text_to_image_lora_sdxl_{ver}.py"
    if dst.exists():
        return dst
    import urllib.request
    refs = ([f"v{ver}"] if "dev" not in ver else []) + ["main"]
    for ref in refs:
        url = (f"https://raw.githubusercontent.com/huggingface/diffusers/{ref}/examples/text_to_image/"
               "train_text_to_image_lora_sdxl.py")
        try:
            dst.write_bytes(urllib.request.urlopen(url, timeout=60).read())
            log(f"training script: diffusers {ref}")
            return dst
        except Exception as e:  # noqa: BLE001
            log(f"  couldn't get the script for {ref}: {e}")
    raise RuntimeError("couldn't download diffusers' training script")


def gpu_free_mb():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        return int(r.stdout.split()[0])
    except Exception:  # noqa: BLE001
        return 0


def wait_for_model(log=print, wait_s=None, sleep=time.sleep):
    """Captions need Qwen: if the model server is still loading (or restarting), wait for it instead of training
    with name tags only. Raises if it never answers."""
    from . import llm
    wait_s = int(os.environ.get("MODSTUDIO_CAPTION_WAIT", "900")) if wait_s is None else wait_s
    if PAUSE_FLAG.exists():
        log("Qwen was left paused by an earlier training run; starting it again")
        PAUSE_FLAG.unlink()
    t0 = time.time()
    told = False
    while True:
        h = llm.health()
        if h.get("ok") and h.get("models"):
            if told:
                log(f"Qwen is ready (waited {int(time.time() - t0)} s); captioning")
            return True
        if time.time() - t0 >= wait_s:
            raise RuntimeError(f"Qwen didn't come up within {wait_s // 60} min, so the images can't be captioned. "
                               "Check the model log (logs/vllm.log), then train again once it's loaded.")
        if not told:
            log("Waiting for Qwen to finish loading before captioning (training without captions learns less)...")
            told = True
        sleep(10)


def pause_model(log=print, need_mb=24000, wait_s=180):
    """Free the GPU for training when there isn't room next to the chat model: start.sh waits while the pause
    flag exists, and the model server is stopped. Returns True if it paused."""
    if gpu_free_mb() >= need_mb:
        return False
    log("Not enough free GPU memory next to Qwen: pausing Qwen while the style trains (chat comes back after).")
    PAUSE_FLAG.write_text(time.strftime("%F %T"))
    subprocess.run(["pkill", "-f", "vllm serve"], stdin=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < wait_s and gpu_free_mb() < need_mb:
        time.sleep(5)
    return True


def resume_model():
    if PAUSE_FLAG.exists():
        PAUSE_FLAG.unlink()


STEP_RX = re.compile(r"Steps:\s+\d+%.*?\|\s*(\d+)/(\d+)")


def train(name, log=print, cancel=None, progress=None, steps=None):
    """Train the game-style LoRA for the project's current image model. Long-running; run as a job."""
    from . import art
    if not _train_lock.acquire(blocking=False):
        raise RuntimeError("a style training is already running")
    paused = False
    try:
        mid = art.model_id(name)
        m = art.MODELS[mid]
        art.anima_only_txt(mid, "game-style training (the trainer makes SDXL LoRAs)")
        if not art.downloaded(mid):
            raise RuntimeError(f"{m['label']} isn't downloaded yet (Art tab > Download)")
        log(f"Preparing the training set for {m['label']} ...")
        for w in balance_warnings(config_for(name)):
            log("  ⚠ " + w)
        data, rows = prepare_dataset(name, mid, log)
        n = len(rows)
        steps = int(steps or min(2500, max(600, n * 80)))
        cfg = config_for(name)
        out = projects.pdir(name) / "work" / "style" / "lora_out"
        if out.exists():
            shutil.rmtree(out)
        script = _script_path(log)
        art._pipes.clear()                       # free the image model's GPU memory for training
        paused = pause_model(log)
        try:
            import bitsandbytes  # noqa: F401
            adam8 = ["--use_8bit_adam"]
        except Exception:  # noqa: BLE001
            adam8 = []
        cmd = [sys.executable, str(script),
               "--pretrained_model_name_or_path", m["repo"],
               "--pretrained_vae_model_name_or_path", "madebyollin/sdxl-vae-fp16-fix",
               "--train_data_dir", str(data), "--caption_column", "text",
               "--resolution", "1024", "--train_batch_size", "1",   # no --random_flip: it mirrors one-sided details
               "--train_text_encoder",          # so the new character tags (lumi_game...) really mean that character
               "--gradient_accumulation_steps", "1", "--gradient_checkpointing",
               "--max_train_steps", str(steps), "--learning_rate", "1e-4",
               # cosine + warm-up and Min-SNR weighting: fewer burnt-in artifacts than a constant rate to the end
               "--lr_scheduler", "cosine", "--lr_warmup_steps", str(max(20, steps // 20)), "--snr_gamma", "5.0",
               "--rank", "32", "--mixed_precision", "bf16",
               # checkpoints at 50% and 75%: over-training (morphing faces/bodies) shows up late, so an earlier one
               # can be the best; they're compared after training
               "--checkpointing_steps", str(max(50, steps // 4)), "--dataloader_num_workers", "2", "--seed", "42",
               "--output_dir", str(out)] + adam8
        if m.get("variant"):
            cmd += ["--variant", m["variant"]]
        log(f"Training the game style: {n} images, {steps} steps (about {max(5, steps // 90)}-{max(8, steps // 50)} min)")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=env, bufsize=1)
        tail = []
        last = 0
        buf = ""
        while True:
            ch = proc.stdout.read(256)
            if not ch:
                break
            buf += ch
            for piece in re.split(r"[\r\n]", buf)[:-1]:
                tail = (tail + [piece])[-40:]
                mm = STEP_RX.search(piece)
                if mm and progress:
                    progress(int(mm.group(1)), int(mm.group(2)))
                if mm and time.time() - last > 30:
                    last = time.time()
                    log(f"  step {mm.group(1)}/{mm.group(2)}")
            buf = re.split(r"[\r\n]", buf)[-1]
            if cancel is not None and cancel.is_set():
                proc.terminate()
                log("Training stopped.")
                return None
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError("training failed:\n" + "\n".join(t for t in tail if t.strip())[-1500:])
        weights = next(iter(sorted(out.glob("*.safetensors"))), None)
        if not weights:
            raise RuntimeError("training finished but no LoRA file was written")
        dst_dir = projects.pdir(name) / "style"
        dst_dir.mkdir(exist_ok=True)
        dst = dst_dir / f"game_style_{mid}.safetensors"
        # the candidates: the end of training plus the checkpoints from its second half
        cands = []
        for ck in sorted(out.glob("checkpoint-*"), key=lambda x: int(x.name.split("-")[-1]) if
                         x.name.split("-")[-1].isdigit() else 0):
            n_ = int(ck.name.split("-")[-1]) if ck.name.split("-")[-1].isdigit() else 0
            w = next(iter(sorted(ck.glob("*.safetensors"))), None)
            if w and steps * 0.45 <= n_ < steps:
                c = dst_dir / f"game_style_{mid}_step{n_}.safetensors"
                shutil.copy2(w, c)
                cands.append((f"step {n_} ({round(100 * n_ / steps)}%)", c))
        final = dst_dir / f"game_style_{mid}_step{steps}.safetensors"
        shutil.copy2(weights, final)
        cands.append((f"step {steps} (end)", final))
        shutil.rmtree(out, ignore_errors=True)            # checkpoints hold optimizer state too: big
        try:
            looks = json.loads((data / "looks.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            looks = {}
        chars = [{"name": c, "tag": char_tag(name, c), "look": looks.get(c, [])} for c in characters(cfg)]
        meta = {"base": mid, "trigger": style_trigger(name), "characters": chars, "images": n, "steps": steps,
                "trained": time.strftime("%F %T")}
        if paused:                                        # the comparison needs Qwen to look at the test images
            resume_model()
            paused = False
            log("Qwen is restarting (a few minutes).")
        best = cands[-1]
        if len(cands) > 1 and chars and cfg.get("pick_best", True) and not (cancel is not None and cancel.is_set()):
            try:
                best = pick_best(name, mid, meta, cands, log, cancel)
            except Exception as e:  # noqa: BLE001
                log(f"  (couldn't compare the checkpoints: {str(e)[:200]}; using the end of training)")
                best = cands[-1]
        shutil.copy2(best[1], dst)
        for _, c in cands:
            c.unlink(missing_ok=True)
        save_config(name, {"lora": dict(meta, file=str(dst), picked=best[0]), "use_lora": True})
        log(f"Game style trained: {dst.name}, using {best[0]}" +
            (f" (characters: {', '.join(c['name'] for c in chars)})" if chars else ""))
        return str(dst)
    finally:
        if paused:
            resume_model()
            log("Qwen is restarting (a few minutes).")
        _train_lock.release()


def add_art(name, files, character="", log=print):
    """Gallery images (art/) -> training/<character>/, selected for LoRA training with that character's label."""
    import re as _re
    import shutil as _sh
    p = projects.pdir(name)
    char = _re.sub(r"[^\w .-]", "", (character or "").strip())[:60].strip()
    dst = p / "training" / (char or "extra")
    dst.mkdir(parents=True, exist_ok=True)
    copied = []
    for fn in files or []:
        src = p / "art" / Path(fn).name
        if not src.is_file() or src.suffix.lower() not in IMG_EXT:
            continue
        d = dst / src.name
        if not d.exists():
            _sh.copy2(src, d)
        copied.append(str(d.relative_to(p)))
    cfg = config_for(name)
    train = list(cfg.get("train") or [])
    have = {t["path"] for t in train}
    added = 0
    for rel in copied:
        if rel not in have:
            train.append({"path": rel, "character": char} if char else {"path": rel})
            added += 1
    save_config(name, {"train": train})
    log(f"Added {len(copied)} gallery image(s) to training" + (f" as {char}" if char else "")
        + f" ({added} newly selected, {len(train)} selected in total).")
    return {"copied": len(copied), "selected": added, "total": len(train)}
