"""Character library: training sets for anime characters, downloaded once and reused by any project.

Images come from Safebooru (a safe-only anime image board) by tag, solo images only, no comics / black-and-white.
Small images and near-duplicates are dropped; optionally Qwen looks at each one and keeps only clear shots of the
character. A project pulls a character into its training/<Name>/ folder for LoRA training.
"""
import io
import json
import re
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, projects

API = "https://safebooru.org/index.php?page=dapi&s=post&q=index&json=1&limit=100&pid={pid}&tags={tags}"
IMG = "https://safebooru.org/images/{directory}/{image}"
EXCLUDE = ["-comic", "-monochrome"]           # the board limits how many tags one search may have; keep it short
LOCAL_SKIP = {"greyscale", "sketch", "lineart", "multiple_views", "4koma", "text_focus", "comic", "monochrome",
              "2koma", "chibi_inset", "character_sheet", "reference_sheet"}   # dropped here, by the post's own tags
# not the character's usual look: training on these is what makes outfits, hair and eye colours drift
OFF_MODEL = {"alternate_costume", "official_alternate_costume", "alternate_hairstyle", "alternate_hair_color",
             "alternate_eye_color", "alternate_hair_length", "alternate_skin_color", "alternate_breast_size",
             "alternate_form", "cosplay", "costume_switch", "genderswap", "genderswap_(mtf)", "genderswap_(ftm)",
             "age_switch", "aged_up", "aged_down", "recolor", "palette_swap", "chibi", "fusion",
             "alternate_universe", "multiple_persona"}
NOT_A_COLOUR = ("multicolored", "two-tone", "gradient", "streaked", "rainbow", "colored inner", "colored tips")
UA = "ModStudio/1.0 (personal LoRA dataset tool)"
MIN_SIDE = 512


def root():
    return config.DATA / "charlib"


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "character"


def cdir(name):
    return root() / slug(name)


def listing():
    out = []
    if root().exists():
        for d in sorted(root().iterdir()):
            m = d / "meta.json"
            if m.exists():
                meta = json.loads(m.read_text(encoding="utf-8"))
                meta["images"] = len(list((d / "images").glob("*"))) if (d / "images").exists() else 0
                meta["slug"] = d.name
                out.append(meta)
    return out


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://safebooru.org/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _ahash(im, n=8):
    """Average hash: near-identical pictures (resized, re-saved) get the same or a very close hash."""
    g = im.convert("L").resize((n, n))
    px = list(g.getdata())
    avg = sum(px) / len(px)
    return sum(1 << i for i, v in enumerate(px) if v > avg)


def _close(a, b, bits=5):
    return bin(a ^ b).count("1") <= bits


def _colours(ptags):
    """{'hair': {...}, 'eyes': {...}} base colours from a post's own tags (the board's tags are hand-made)."""
    from . import style
    out = {}
    for t in ptags:
        tt = t.replace("_", " ").lower()
        if any(w in tt for w in NOT_A_COLOUR):
            continue
        k = style._kind(tt)
        if k in ("hair", "eyes"):
            out.setdefault(k, set()).add(tt)
    return out


def consistent(posts, log=print):
    """Drop posts whose hair or eye colour disagrees with what most of this character's posts have (a recolour,
    another character, a fan's take). Colours are only judged when most posts agree on one."""
    cols = [_colours(set(str(p.get("tags", "")).split())) for p in posts]
    usual = {}
    for k in ("hair", "eyes"):
        have = [c[k] for c in cols if c.get(k)]
        if len(have) < 4:
            continue
        cnt = {}
        for h in have:
            for t in h:
                cnt[t] = cnt.get(t, 0) + 1
        top = {t for t, n in cnt.items() if n >= 0.5 * len(have)}
        if top:
            usual[k] = top
    if not usual:
        return posts
    keep, dropped = [], 0
    for p, c in zip(posts, cols):
        if any(c.get(k) and not (c[k] & usual[k]) for k in usual):
            dropped += 1
            continue
        keep.append(p)
    if dropped:
        log(f"  skipped {dropped} image(s) whose hair or eye colour isn't the character's usual "
            f"({'; '.join(', '.join(sorted(v)) for v in usual.values())})")
    return keep


def search(tag, count, log=print, fetch=None, extra=None, seen=None, keep_variants=False):
    """-> list of posts (best score first), only the ones the board itself marks safe. Falls back to fewer filters
    if the board returns nothing (it quietly returns nothing for searches it doesn't like)."""
    fetch = fetch or _get
    base = tag.strip().replace(" ", "_")
    ex = [t for t in re.split(r"[\s,]+", extra or "") if t]          # e.g. official_art, score:>=50, an artist tag
    tries = [[base, "solo"] + ex + EXCLUDE + ["sort:score"], [base, "solo"] + ex + ["sort:score"],
             [base, "solo"] + ex, [base] + ex]
    for tags in tries:
        posts, pid, off_model = [], 0, 0
        seen = seen or set()
        while len(posts) < count * 3 and pid < 60:      # dig deeper past images already in (or removed from) the set
            try:
                raw = fetch(API.format(pid=pid, tags=urllib.parse.quote(" ".join(tags))))
                page = json.loads(raw or b"[]")
            except Exception as e:  # noqa: BLE001
                log(f"  search page {pid} failed: {str(e)[:120]}")
                page = []
            if isinstance(page, dict):                   # some versions wrap the list
                page = page.get("post") or page.get("posts") or []
            if not page:
                break
            for p in page:
                ptags = set(str(p.get("tags", "")).split())
                if str(p.get("rating", "safe")).lower() not in ("safe", "general", "s", "g", "sensitive"):
                    continue
                if ptags & LOCAL_SKIP or str(p.get("id")) in seen:
                    continue
                if ptags & OFF_MODEL and not keep_variants:
                    off_model += 1
                    continue
                posts.append(p)
            pid += 1
            time.sleep(1.0)                               # be polite to the board
        if posts:
            if off_model:
                log(f"  skipped {off_model} image(s) tagged as another outfit, hair/eye colour, cosplay or genderswap "
                    "(they teach the wrong look)")
            posts = consistent(posts, log)
            log(f"found {len(posts)} new candidate images for {base}" +
                ("" if tags == tries[0] else f" (searched with fewer filters: {' '.join(tags)})"))
            return posts
    log(f"found no new images for {base}" + (" (every match is already in the set or was removed)" if seen else
                                               ": check the tag's spelling on safebooru.org"))
    return []


def download(name, tag, count=40, log=print, check=False, fetch=None, extra="", min_side=None):
    """Add up to `count` NEW images to one character's training set (a new set, or more for an existing one)."""
    from PIL import Image
    fetch = fetch or _get
    d = cdir(name)
    imgs = d / "images"
    imgs.mkdir(parents=True, exist_ok=True)
    meta_f = d / "meta.json"
    meta = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.exists() else {"name": name, "tag": tag,
                                                                                    "source": "safebooru", "ids": []}
    seen = set(meta.get("ids", []))
    hashes = []
    for f in imgs.glob("*"):
        try:
            hashes.append(_ahash(Image.open(f)))
        except Exception:  # noqa: BLE001
            pass
    have = len(hashes)
    posts = search(tag, count, log, fetch, extra, seen=set(seen))
    min_px = int(min_side or MIN_SIDE)
    kept = skipped = failed = small = dups = 0
    for p in posts:
        if kept >= count:
            break
        pid = str(p.get("id"))
        if pid in seen:
            continue
        seen.add(pid)
        w, h = int(p.get("width") or 0), int(p.get("height") or 0)
        if w and h and min(w, h) < min_px:
            small += 1
            continue
        url = p.get("file_url") or IMG.format(directory=p.get("directory"), image=p.get("image"))
        try:
            data = fetch(url)
            im = Image.open(io.BytesIO(data))
            im.load()
        except Exception as e:  # noqa: BLE001
            failed += 1
            if failed <= 3:
                log(f"  couldn't get image {pid} ({url}): {str(e)[:150]}")
            continue
        hsh = _ahash(im)
        if any(_close(hsh, x) for x in hashes):
            dups += 1
            continue
        if check and not _looks_right(im, name, log):
            skipped += 1
            continue
        hashes.append(hsh)
        ext = ".png" if (im.mode in ("RGBA", "LA", "P")) else ".jpg"
        out = imgs / f"{pid}{ext}"
        if ext == ".png":
            im.save(out)
        else:
            im.convert("RGB").save(out, quality=95)
        kept += 1
        log(f"  saved {kept}/{count}: {out.name} ({w}x{h})")
        time.sleep(0.5)
    meta.update(name=name, tag=tag, ids=sorted(seen), updated=time.strftime("%F %T"))
    meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    total = len(list(imgs.glob("*")))
    log(f"{name}: {total} training images in the library ({kept} new; skipped: {small} too small, {dups} duplicates, "
        f"{skipped} not a clear shot, {failed} failed to download).")
    if total == 0:
        log("No images saved. If 'failed to download' is high, the image host refused the requests: send the log "
            "lines above.")
    try:
        if kept and push(name, log):
            log("saved to your private backup repo (charlib/)")
    except Exception as e:  # noqa: BLE001
        log(f"(not saved to the backup repo: {e})")
    return total


def _looks_right(im, name, log):
    """Qwen looks at the picture: one clear view of this character? (Only when the model is loaded.)"""
    try:
        from . import artcheck, llm
        reply = llm.chat([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": artcheck._url(im)}},
            {"type": "text", "text": f"Is this a clear picture of {name} alone (not a different character, not a "
                                     "crowd, not mostly cropped out, no big text)? Answer only YES or NO."}]}],
            max_tokens=5, temperature=0, think=False)
        return "YES" in (reply or "").upper()
    except Exception as e:  # noqa: BLE001
        log(f"  (Qwen check skipped: {str(e)[:80]})")
        return True


def remove_image(name, fname):
    f = cdir(name) / "images" / Path(fname).name
    if f.exists():
        f.unlink()
    meta_f = cdir(name) / "meta.json"                 # a removed image is never downloaded again
    if meta_f.exists():
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        rid = Path(fname).stem
        if rid not in meta.setdefault("removed", []):
            meta["removed"].append(rid)
        meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def use_in_project(name, project, log=print):
    """Copy a character's training set into a project's training/<Name>/ (it then shows first in the LoRA picker,
    already labelled with the character)."""
    src = cdir(name) / "images"
    meta = json.loads((cdir(name) / "meta.json").read_text(encoding="utf-8"))
    dst = projects.pdir(project) / "training" / meta["name"]
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in src.glob("*"):
        if not (dst / f.name).exists():
            shutil.copy2(f, dst / f.name)
            n += 1
    # also select them for this project's LoRA training, labelled with the character
    from . import style
    cfg = style.config_for(project)
    train = list(cfg.get("train") or [])
    have = {t["path"] for t in train}
    added = 0
    for f in sorted(dst.glob("*")):
        rel = str(f.relative_to(projects.pdir(project)))
        if rel not in have:
            train.append({"path": rel, "character": meta["name"]})
            added += 1
    style.save_config(project, {"train": train})
    log(f"Added {n} images of {meta['name']} to this project and selected {added} for LoRA training "
        f"({len(train)} selected in total).")
    return {"copied": n, "selected": added, "total": len(train)}


# --- sync with the private backup repo (charlib/<slug>.zip) ----------------------------------------------------
def push(name, log=print):
    if not (config.HF_SYNC_REPO and config.HF_TOKEN):
        return False
    import zipfile
    d = cdir(name)
    zp = root() / f"{d.name}.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_STORED) as z:            # images are already compressed
        for f in d.rglob("*"):
            if f.is_file():
                z.write(f, str(f.relative_to(d)))
    try:
        projects.hf_push("", config.HF_SYNC_REPO, zp, f"charlib/{d.name}.zip", log)
    finally:
        zp.unlink(missing_ok=True)
    return True


def restore_missing(log=print, files=None):
    """Fresh instance: bring back every character in the repo that isn't here."""
    if not (config.HF_SYNC_REPO and config.HF_TOKEN):
        return 0
    import zipfile
    files = files if files is not None else projects.hf_list(config.HF_SYNC_REPO)
    n = 0
    for f in files:
        if not (f.startswith("charlib/") and f.endswith(".zip")):
            continue
        sl = Path(f).stem
        if (root() / sl / "meta.json").exists():
            continue
        zp = projects.hf_pull("", config.HF_SYNC_REPO, f, log)
        dst = root() / sl
        dst.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zp) as z:
            for m in z.infolist():
                t = (dst / m.filename).resolve()
                if str(t).startswith(str(dst.resolve())):
                    z.extract(m, dst)
        n += 1
        log(f"character library: restored {sl}")
    return n


# --- a training set made by the image model itself (one consistent style) --------------------------------------
FRAMING = ["full body", "full body", "upper body", "cowboy shot", "portrait, close-up"]
VIEW = ["front view, looking at viewer", "three-quarter view", "from side", "from behind, looking back",
        "front view, looking at viewer"]
POSE = ["standing", "arms crossed", "hand on hip", "waving", "sitting", "walking", "arms behind back",
        "hand up, pointing", "leaning forward", "standing, hands together"]
EXPRESSION = ["smile", "serious", "open mouth, surprised", "angry, frown", "sad", "blush, embarrassed",
              "smug, confident smile", "laughing", "determined", "neutral expression"]
BACKGROUND = ["simple background, white background", "simple background, white background", "simple background",
              "outdoors, scenery", "indoors"]


_COMBOS = None


def variety(i):
    """The i-th combination of framing, angle, pose, expression and background: all different (a fixed shuffle of
    every combination, with the framings spread evenly)."""
    global _COMBOS
    if _COMBOS is None:
        import itertools
        import random
        allc = list(itertools.product(range(len(VIEW)), range(len(POSE)), range(len(EXPRESSION)),
                                      range(len(BACKGROUND))))
        random.Random(7).shuffle(allc)
        _COMBOS = allc
    v, p, e, b = _COMBOS[i % len(_COMBOS)]
    return ", ".join([FRAMING[i % len(FRAMING)], VIEW[v], POSE[p], EXPRESSION[e], BACKGROUND[b]])


# Art tab styles that are only a rendering look (safe for a training set); the others fix the framing or the subject
TRAINING_STYLES = ("painted", "none")


def set_settings(project):
    """The Art tab's last settings, adapted for a training set: same model (the project's), same image check and
    tries, same resolution (kept as tall and square shapes for variety), and the style when it's only a look."""
    from . import art
    last = projects.settings(project).get("art_last") or {}
    style = last.get("style") if last.get("style") in TRAINING_STYLES else "none"
    try:
        area = max(512 * 512, min(1536 * 1536, int(last.get("width") or 1024) * int(last.get("height") or 1024)))
    except (TypeError, ValueError):
        area = 1024 * 1024
    k = (area / (1024 * 1024)) ** 0.5

    def snap(x):
        return max(512, int(round(x * k / 64)) * 64)
    square, tall = (snap(1024), snap(1024)), (snap(832), snap(1216))
    check = last.get("check", True) is not False
    tries = int(last.get("check_tries") or 3)
    skipped = last.get("style") if last.get("style") and last.get("style") not in TRAINING_STYLES else ""
    hires = art.hires_on(project, art.model_id(project), style, None, *tall)
    summary = (f"{art.MODELS[art.model_id(project)]['label']}, style {style}"
               + (f" ({skipped} left out: it would fix every image's framing)" if skipped else "")
               + f", {square[0]}x{square[1]} / {tall[0]}x{tall[1]}, image check {'on, ' + str(tries) + ' tries' if check else 'off'}"
               + (", second pass for detail" if hires else ""))
    return {"style": style, "square": square, "tall": tall, "check": check, "tries": tries, "summary": summary}


def generate_set(project, name, tag, count=30, look="", log=print, check=True, generate=None):
    """Make `count` images of the character with the image model alone (no project LoRA or style), each a different
    framing / angle / pose / expression, checked against the description, into the library."""
    from . import art
    generate = generate or art.generate
    d = cdir(name)
    imgs = d / "images"
    imgs.mkdir(parents=True, exist_ok=True)
    meta_f = d / "meta.json"
    meta = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.exists() else {"name": name, "tag": tag,
                                                                                    "source": "generated", "ids": []}
    who = tag.strip().replace("_", " ")
    kept = 0
    s = set_settings(project)
    log(f"Using the Art tab's settings: {s['summary']}")
    for i in range(count):
        v = variety(i)
        tall = v.startswith(("full body", "cowboy"))
        prompt = ", ".join(x for x in (who, "1girl, solo", look.strip(), v) if x)
        log(f"image {i + 1}/{count}: {v}")
        w, h = s["tall"] if tall else s["square"]
        try:
            files = generate(project, prompt, style=s["style"], width=w, height=h, count=1,
                             check=check and s["check"], check_tries=s["tries"], plain=True,
                             progress=lambda *_: None)
        except Exception as e:  # noqa: BLE001
            log(f"  failed: {str(e)[:160]}")
            continue
        for fn in files or []:
            src = projects.pdir(project) / "art" / fn
            if src.exists():
                shutil.copy2(src, imgs / f"gen_{i:03d}_{src.name}")
                kept += 1
    meta.update(name=name, tag=tag, look=look.strip(), updated=time.strftime("%F %T"),
                generated=meta.get("generated", 0) + kept)
    meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    total = len(list(imgs.glob("*")))
    log(f"{name}: made {kept} images (one consistent style, varied poses and expressions); {total} in the set now. "
        "Remove any that are off before training.")
    try:
        if kept and push(name, log):
            log("saved to your private backup repo (charlib/)")
    except Exception as e:  # noqa: BLE001
        log(f"(not saved to the backup repo: {e})")
    return kept


def reset(name, project=None, log=print):
    """Start fresh: delete the character's images and its memory of seen/removed images, here and in the backup repo
    (so a new instance doesn't bring them back). With a project, its training/<Name>/ copies go too."""
    d = cdir(name)
    meta = {}
    if (d / "meta.json").exists():
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    n = len(list((d / "images").glob("*"))) if (d / "images").exists() else 0
    shutil.rmtree(d, ignore_errors=True)
    removed_training = 0
    if project:
        t = projects.pdir(project) / "training" / (meta.get("name") or name)
        if t.exists():
            removed_training = len(list(t.glob("*")))
            shutil.rmtree(t)
    if config.HF_SYNC_REPO and config.HF_TOKEN:
        try:
            api = projects._hf()
            api.delete_file(f"charlib/{d.name}.zip", repo_id=config.HF_SYNC_REPO, repo_type="dataset",
                            commit_message=f"reset {d.name}")
        except Exception as e:  # noqa: BLE001
            if "404" not in str(e) and "not found" not in str(e).lower():
                log(f"(couldn't remove it from the backup repo: {e})")
    log(f"Reset {name}: deleted {n} images" + (f" and {removed_training} from this project's training images"
                                              if removed_training else "") + ". You can start fresh.")
    return n
