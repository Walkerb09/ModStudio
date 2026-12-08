"""Manga -> RPG Maker MZ game: story scenes from the manga's panels with translated dialogue, real battles where the
manga shows fights or game mechanics, and branches on battle results with newly generated images.

Steps (each a background job, each resumable):
  1. import_pages   pages from a zip/cbz/pdf/folder -> work/manga/pages, panels found -> work/manga/panels
  2. read           Qwen (vision) reads every page: panel order, the Chinese text per bubble with speaker, the English
                    translation, what happens, and game mechanics shown (HP bars, stats, battles...)
  3. design         Qwen turns the script into scenes, battles and win/lose branches (work/manga/design.json)
  4. build          code writes the MZ game into mod/files: pictures, the story event, actors/enemies/troops, a map HP
                    HUD plugin and the branch images (art generation)
The project's game must be a blank RPG Maker MZ project (made with File > New Project in the user's own RPG Maker).
"""
import json
import re
import shutil
import subprocess
import textwrap
import time
import zipfile
from pathlib import Path

from . import projects

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
SCREEN_W, SCREEN_H, MSG_H = 816, 624, 180
WRAP = 52
BOX_LINES = 4
PIC_ID = 1
HUD_SWITCH = 90
TITLE_KEEP = ("data/System.json",)


def mdir(name, *parts):
    d = projects.pdir(name) / "work" / "manga"
    for x in parts:
        d = d / x
    d.mkdir(parents=True, exist_ok=True)
    return d


def _natkey(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]


def _jload(f, default=None):
    try:
        return json.loads(Path(f).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _jsave(f, obj):
    Path(f).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def status(name):
    pages = _jload(mdir(name) / "pages.json", []) or []
    read = sorted(p.stem for p in mdir(name, "read").glob("*.json"))
    design = _jload(mdir(name) / "design.json")
    built = _jload(mdir(name) / "build.json")
    p = projects.pdir(name)
    game = p / "game"
    mz = (game / "js" / "rmmz_core.js").exists() or (game / "js" / "rmmz_managers.js").exists()
    return {"pages": len(pages), "panels": sum(len(x.get("panels", [])) for x in pages), "read": len(read),
            "design": {"scenes": len(design.get("scenes", [])), "battles": sum(1 for s in design.get("scenes", [])
                                                                             if s.get("battle")),
                       "branches": len(design.get("extra_scenes", []))} if design else None,
            "built": built, "mz_project": mz, "cast": _jload(mdir(name) / "cast.json", {}) or {}}


# --- 1. pages + panels ------------------------------------------------------------------------------------------------
def _collect(src, tmp, log):
    src = Path(src)
    if src.is_dir():
        return sorted((f for f in src.rglob("*") if f.suffix.lower() in IMG_EXT), key=lambda f: _natkey(f.relative_to(src)))
    suf = src.suffix.lower()
    if suf == ".pdf":
        log("Rendering the PDF pages ...")
        r = subprocess.run(["pdftoppm", "-r", "150", "-png", str(src), str(tmp / "pg")], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("couldn't render the PDF (pdftoppm): " + r.stderr[-300:])
        return sorted(tmp.glob("pg*.png"), key=lambda f: _natkey(f.name))
    if suf in (".zip", ".cbz"):
        with zipfile.ZipFile(src) as z:
            root = tmp.resolve()
            for m in z.infolist():
                if m.is_dir() or Path(m.filename).suffix.lower() not in IMG_EXT or "__MACOSX" in m.filename:
                    continue
                t = (tmp / m.filename).resolve()
                if str(t).startswith(str(root)):
                    z.extract(m, tmp)
        return sorted((f for f in tmp.rglob("*") if f.suffix.lower() in IMG_EXT), key=lambda f: _natkey(f.relative_to(tmp)))
    if suf in (".7z", ".rar", ".cbr"):
        projects.extract_7z(src, tmp, log)
        return sorted((f for f in tmp.rglob("*") if f.suffix.lower() in IMG_EXT), key=lambda f: _natkey(f.relative_to(tmp)))
    if suf in IMG_EXT:
        return [src]
    raise ValueError("upload the manga as a .zip/.cbz of page images, a .pdf, or a .7z/.rar")


def import_pages(name, src, log=print):
    from PIL import Image
    d = mdir(name)
    shutil.rmtree(d / "pages", ignore_errors=True)
    shutil.rmtree(d / "panels", ignore_errors=True)
    pages_d, panels_d = mdir(name, "pages"), mdir(name, "panels")
    tmp = mdir(name, "_tmp")
    try:
        files = _collect(src, tmp, log)
        if not files:
            raise RuntimeError("no page images found")
        out = []
        for i, f in enumerate(files, 1):
            with Image.open(f) as im:
                im = im.convert("RGB")
                pid = f"{i:04d}"
                im.save(pages_d / f"{pid}.png")
                boxes = find_panels(im)
                panels = []
                for k, (x0, y0, x1, y1) in enumerate(boxes, 1):
                    cid = f"p{pid}_{k}"
                    im.crop((x0, y0, x1, y1)).save(panels_d / f"{cid}.png")
                    panels.append({"id": cid, "box": [x0, y0, x1, y1]})
                out.append({"page": pid, "source": f.name, "w": im.width, "h": im.height, "panels": panels})
            if i % 20 == 0:
                log(f"  {i}/{len(files)} pages")
        _jsave(d / "pages.json", out)
        log(f"Imported {len(out)} pages, {sum(len(p['panels']) for p in out)} panels found "
            "(Qwen confirms the reading order when it reads each page)")
        return {"pages": len(out)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def find_panels(im, min_area=0.03, depth=5):
    """Split a page into panels at its gutters (rows/columns with almost no ink). -> [(x0, y0, x1, y1)]
    Falls back to the whole page when the layout has no clean gutters."""
    import numpy as np
    g = np.asarray(im.convert("L"), dtype=np.int16)
    h, w = g.shape
    border = np.concatenate([g[0], g[-1], g[:, 0], g[:, -1]])
    bg = int(np.median(border))
    ink = np.abs(g - bg) > 45
    boxes = []

    def cut(x0, y0, x1, y1, lvl):
        sub = ink[y0:y1, x0:x1]
        if sub.size == 0:
            return
        rows, cols = np.nonzero(sub)
        if len(rows) == 0:
            return
        x0, x1, y0, y1 = x0 + cols.min(), x0 + cols.max() + 1, y0 + rows.min(), y0 + rows.max() + 1   # trim margins
        sub = ink[y0:y1, x0:x1]
        if lvl >= depth:
            boxes.append((x0, y0, x1, y1))
            return
        for axis in (0, 1):                     # 0: horizontal gutters (rows), 1: vertical gutters (columns)
            prof = sub.mean(axis=1 - axis)
            empty = prof < 0.004
            n = len(prof)
            gap_min = max(4, int(0.008 * (h if axis == 0 else w)))
            runs, i = [], 0
            while i < n:
                if empty[i]:
                    j = i
                    while j < n and empty[j]:
                        j += 1
                    if i > 0 and j < n and j - i >= gap_min:
                        runs.append((i, j))
                    i = j
                else:
                    i += 1
            if runs:
                edges = [0] + [r for a, b in runs for r in (a, b)] + [n]
                for a, b in zip(edges[::2], edges[1::2]):
                    if axis == 0:
                        cut(x0, y0 + a, x1, y0 + b, lvl + 1)
                    else:
                        cut(x0 + a, y0, x0 + b, y1, lvl + 1)
                return
        boxes.append((x0, y0, x1, y1))

    cut(0, 0, w, h, 0)
    keep = [b for b in boxes if (b[2] - b[0]) * (b[3] - b[1]) >= min_area * w * h]
    if not keep:
        return [(0, 0, w, h)]
    pad = 2
    return [(int(max(0, a - pad)), int(max(0, b - pad)), int(min(w, c + pad)), int(min(h, d + pad))) for a, b, c, d in keep]


# --- 2. reading + translating -----------------------------------------------------------------------------------------
READ_SYS = """You read one page of a Chinese manga (comic) at a time, to turn it into an English RPG Maker game.
The page image has its panels outlined and numbered in red (the numbers are ours, not the comic's reading order).
Return ONLY JSON:
{"order": [panel numbers in the comic's reading order],
 "panels": [{"n": 1, "what": "what happens, visually, one or two sentences",
             "characters": ["English names of who appears"],
             "lines": [{"speaker": "English name or '' for narration/caption", "kind": "speech|thought|narration|sfx|ui",
                        "zh": "the original Chinese text exactly", "en": "natural English translation"}],
             "mechanics": [{"type": "hp_bar|mp_bar|stats|level|battle|damage|item|skill|choice|other",
                            "detail": "what the game element shows, with numbers if visible"}]}],
 "new_cast": [{"en": "English name", "zh": "Chinese name", "desc": "who they are, look"}],
 "glossary": [{"zh": "term", "en": "translation"}],
 "summary": "one or two sentences: what this page is about"}
Rules: keep names and terms consistent with the cast and glossary given. Read every bubble, caption and on-screen game
text (status windows, HP bars and their numbers). Translate naturally for an English game, keeping each character's
voice. Panels with no text get "lines": []. Don't invent text that isn't on the page."""


def _overlay(name, page):
    from PIL import Image, ImageDraw
    im = Image.open(projects.pdir(name) / "work" / "manga" / "pages" / f"{page['page']}.png").convert("RGB")
    dr = ImageDraw.Draw(im)
    sc = max(1, im.width // 700)
    for k, pnl in enumerate(page["panels"], 1):
        x0, y0, x1, y1 = pnl["box"]
        dr.rectangle((x0, y0, x1, y1), outline=(230, 0, 0), width=3 * sc)
        dr.rectangle((x0, y0, x0 + 34 * sc, y0 + 30 * sc), fill=(230, 0, 0))
        dr.text((x0 + 8 * sc, y0 + 6 * sc), str(k), fill=(255, 255, 255))
    im.thumbnail((1600, 1600))
    return im


def _img_url(im):
    import base64
    import io
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def parse_json(text):
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    s = re.sub(r",\s*([}\]])", r"\1", m.group(0))
    return json.loads(s)


def read(name, log=print, cancel=None, chat=None, pages_only=None, redo=False):
    from . import llm
    chat = chat or llm.chat
    pages = _jload(mdir(name) / "pages.json", []) or []
    if not pages:
        raise RuntimeError("import the manga pages first")
    cast = _jload(mdir(name) / "cast.json", {"cast": [], "glossary": []})
    rd = mdir(name, "read")
    todo = [p for p in pages if (redo or not (rd / f"{p['page']}.json").exists())
            and (not pages_only or p["page"] in pages_only)]
    log(f"Reading {len(todo)} page(s) ({len(pages) - len(todo)} already read) ...")
    t0 = time.time()
    for i, page in enumerate(todo, 1):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        ctx = ("Cast so far: " + "; ".join(f"{c['en']} ({c.get('zh', '')}): {c.get('desc', '')[:80]}" for c in cast["cast"][-40:])
               + "\nGlossary: " + "; ".join(f"{g['zh']}={g['en']}" for g in cast["glossary"][-120:]))
        msgs = [{"role": "system", "content": READ_SYS},
                {"role": "user", "content": [
                    {"type": "text", "text": f"{ctx}\n\nPage {page['page']} ({len(page['panels'])} panels outlined)."},
                    {"type": "image_url", "image_url": {"url": _img_url(_overlay(name, page))}}]}]
        data = None
        for attempt in range(3):
            try:
                data = parse_json(chat(msgs, think=False, max_tokens=6000, temperature=0.2))
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    log(f"  page {page['page']}: couldn't read it ({str(e)[:120]}); left empty, you can re-read it")
                    data = {"order": list(range(1, len(page["panels"]) + 1)), "panels": [], "summary": "(unread)",
                            "error": str(e)[:200]}
        n = len(page["panels"])
        order = [int(x) for x in data.get("order") or [] if str(x).isdigit() and 1 <= int(x) <= n]
        order += [k for k in range(1, n + 1) if k not in order]
        by_n = {int(p.get("n", 0)): p for p in data.get("panels") or [] if str(p.get("n", "")).isdigit()}
        panels = []
        for k in order:
            p = by_n.get(k, {})
            panels.append({"id": page["panels"][k - 1]["id"], "what": str(p.get("what", ""))[:400],
                           "characters": [str(c) for c in p.get("characters") or []][:8],
                           "lines": [{"speaker": str(ln.get("speaker", "")).strip(), "kind": ln.get("kind", "speech"),
                                      "zh": str(ln.get("zh", "")), "en": str(ln.get("en", "")).strip()}
                                     for ln in p.get("lines") or [] if str(ln.get("en", "")).strip()],
                           "mechanics": [{"type": str(m.get("type", "other")), "detail": str(m.get("detail", ""))[:300]}
                                         for m in p.get("mechanics") or []]})
        _jsave(rd / f"{page['page']}.json", {"page": page["page"], "summary": data.get("summary", ""), "panels": panels,
                                            "error": data.get("error")})
        known = {c["en"].lower() for c in cast["cast"]}
        for c in data.get("new_cast") or []:
            if c.get("en") and c["en"].lower() not in known:
                cast["cast"].append({"en": c["en"], "zh": c.get("zh", ""), "desc": str(c.get("desc", ""))[:200]})
                known.add(c["en"].lower())
        gk = {g["zh"] for g in cast["glossary"]}
        for g in data.get("glossary") or []:
            if g.get("zh") and g.get("en") and g["zh"] not in gk:
                cast["glossary"].append({"zh": g["zh"], "en": g["en"]})
                gk.add(g["zh"])
        _jsave(mdir(name) / "cast.json", cast)
        if i % 5 == 0 or i == len(todo):
            rate = (time.time() - t0) / i
            log(f"  {i}/{len(todo)} pages read · ~{int(rate * (len(todo) - i) / 60)} min left")
    write_script(name)
    return f"{len(todo)} pages read"


def script(name):
    pages = _jload(mdir(name) / "pages.json", []) or []
    out = []
    for p in pages:
        r = _jload(mdir(name, "read") / f"{p['page']}.json")
        if r:
            out.append(r)
    return out


def write_script(name):
    lines = []
    for r in script(name):
        lines.append(f"\n## Page {r['page']}: {r.get('summary', '')}")
        for pnl in r["panels"]:
            lines.append(f"[{pnl['id']}] {pnl['what']}" + (f" ({', '.join(pnl['characters'])})" if pnl["characters"] else ""))
            for ln in pnl["lines"]:
                lines.append(f"    {ln['speaker'] or '(narration)'}: {ln['en']}")
            for m in pnl["mechanics"]:
                lines.append(f"    <GAME {m['type']}: {m['detail']}>")
    (mdir(name) / "script.md").write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


# --- 3. design ---------------------------------------------------------------------------------------------------------
DESIGN_SYS = """You turn a translated manga script into a simple RPG Maker MZ game: story scenes made of the manga's panels
(shown in order with their dialogue), real battles where the manga shows fights or game mechanics (HP bars, damage,
levels), and branches on battle results. Return ONLY JSON:
{"hero": "English name of the playable main character",
 "scenes": [{"id": "s01", "title": "short title", "from": "id of the scene's FIRST panel, e.g. p0001_1",
             "hud": true/false (show the hero's HP bar on screen during this scene, if the manga shows one here),
             "battle": null or {"enemy": "English name", "enemy_panel": "panel id that best shows the enemy",
                                "hp": 150, "mp": 30, "atk": 18, "def": 10, "mat": 12, "mdf": 10, "agi": 12, "luk": 10,
                                "exp": 40, "gold": 20, "skills": ["short names"], "note": "why a battle here"},
             "win": "scene id to go to after winning (default: the next scene)",
             "lose": null or "id of a scene in extra_scenes"}],
 "extra_scenes": [{"id": "s03_lose", "title": "...", "lines": [{"speaker": "", "en": "..."}],
                   "images": [{"key": "s03_lose_1", "prompt": "what the new image shows (for an image generator: who,
                               pose, place, mood; no text)", "characters": ["English names"]}],
                   "then": "retry" | "gameover" | "scene id to continue with"}],
 "notes": "anything the builder should know"}
Rules: scenes are in story order and each one runs from its "from" panel up to the next scene's "from" panel, so
every panel belongs to one scene: don't list all the panels. The first scene starts at the first panel you're given. Battles only where the story has a fight or a
game-like moment, with stats matching what the manga shows (use visible HP numbers). Losing a battle should lead to a
short alternate scene (new images + lines in the manga's tone) that then retries the battle, ends the game, or rejoins
the story. Keep it simple and playable."""


PART_PAGES, PART_TOKENS = 12, 14000           # small parts: the reply (with Qwen's thinking) has to fit in its limit


def _design_part(chat, user, ids, log, ci, n, depth=0):
    """One part of the design. A reply that can't be read is retried without thinking (the JSON was probably cut off
    by the length limit), then the part is split in half and each half designed on its own."""
    errs = []
    for think, mt in ((True, 16384), (False, 8192)):
        try:
            data = parse_json(chat([{"role": "system", "content": DESIGN_SYS}, {"role": "user", "content": user(ids)}],
                                   think=think, max_tokens=mt, temperature=0.3))
            return [dict(data, _ids=ids)]                    # the panels this reply covers
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "Model call failed" in msg and "HTTP 4" not in msg and "maximum context" not in msg:
                raise RuntimeError(f"part {ci}/{n}: {msg[:300]}")          # Qwen is down: splitting won't help
            errs.append(msg[:150])
            log(f"  part {ci}/{n}: reply couldn't be read ({msg[:100]}); " +
                ("retrying without thinking" if think else "splitting this part in half"))
    pages = sorted({pid.split("_")[0] for pid in ids})
    if len(pages) < 2 or depth >= 3:
        raise RuntimeError(f"part {ci}/{n} (pages {pages[0][1:]}-{pages[-1][1:]}): the design couldn't be read "
                           f"({'; '.join(errs)})")
    half = set(pages[:len(pages) // 2])
    a = [p for p in ids if p.split("_")[0] in half]
    b = [p for p in ids if p.split("_")[0] not in half]
    return _design_part(chat, user, a, log, ci, n, depth + 1) + _design_part(chat, user, b, log, ci, n, depth + 1)


def _expand_from(raw, ids):
    """Scenes given as "from" (first panel) -> their panel lists; scenes that list "panels" are kept as they are."""
    order = {pid: i for i, pid in enumerate(ids)}
    starts = [(order[s["from"]], k) for k, s in enumerate(raw)
              if isinstance(s, dict) and not s.get("panels") and s.get("from") in order]
    if not starts:
        return raw
    starts.sort()
    out = [dict(s) for s in raw if isinstance(s, dict)]
    for n, (pos, k) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(ids)
        if n == 0:
            pos = 0                                   # the panels before the first "from" join the first scene
        out[k]["panels"] = ids[pos:end]
    return out


def design(name, log=print, cancel=None, chat=None, pages_per_chunk=None, redo=False):
    import hashlib
    from . import gamestudy, llm
    chat = chat or llm.chat
    sc = script(name)
    if not sc:
        raise RuntimeError("read the pages first")
    cast = _jload(mdir(name) / "cast.json", {"cast": [], "glossary": []})
    budget = min(PART_TOKENS, max(4000, (gamestudy._ctx() - 16384 - 9000) // 2))
    per = pages_per_chunk or PART_PAGES
    chunks, cur, used = [], [], 0
    for r in sc:
        block = _page_block(r)
        t = llm.est_tokens(block)
        if cur and (used + t > budget or len(cur) >= per):
            chunks.append(cur)
            cur, used = [], 0
        cur.append(r)
        used += t
    if cur:
        chunks.append(cur)
    cache = mdir(name) / "design_parts"
    cache.mkdir(parents=True, exist_ok=True)
    log(f"Designing the game in {len(chunks)} part(s) ...")
    scenes, extra, hero, notes, prev = [], [], None, [], ""
    cast_txt = "Cast: " + "; ".join(f"{c['en']}: {c.get('desc', '')[:100]}" for c in cast["cast"][:40])
    for ci, ch in enumerate(chunks, 1):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        ids = [p["id"] for r in ch for p in r["panels"]]

        def user(part_ids, ci=ci):
            pg = {pid.split("_")[0] for pid in part_ids}
            rows = [{**r, "panels": [p for p in r["panels"] if p["id"] in part_ids]} for r in ch
                    if any(p["id"] in part_ids for p in r["panels"])]
            return (cast_txt + (f"\nThe story so far (already designed): {prev}" if prev else "")
                    + f"\nScene ids so far end at s{len(scenes):02d}; continue numbering from s{len(scenes) + 1:02d}."
                    + f"\nThe first panel of this part is {part_ids[0]}."
                    + f"\n\nPart {ci}/{len(chunks)} of the script ({len(pg)} pages):\n"
                    + "\n".join(_page_block(r) for r in rows))
        key = hashlib.sha1(("\n".join(_page_block(r) for r in ch) + DESIGN_SYS).encode()).hexdigest()[:16]
        cf = cache / f"part{ci:03d}_{key}.json"
        if cf.exists() and not redo:
            got_parts = _jload(cf, [])
            log(f"  part {ci}/{len(chunks)}: already designed (kept)")
        else:
            got_parts = _design_part(chat, user, ids, log, ci, len(chunks))
            _jsave(cf, got_parts)
        got = []
        for data in got_parts:
            hero = hero or data.get("hero")
            pids = [p for p in data.get("_ids") or ids if p in ids]
            raw = _expand_from(data.get("scenes") or [], pids)
            got += _clean_scenes(raw, pids, len(scenes) + len(got))
            extra += [x for x in data.get("extra_scenes") or [] if isinstance(x, dict) and x.get("id")]
            if data.get("notes"):
                notes.append(str(data["notes"])[:500])
        got = _clean_scenes(got, ids, len(scenes))
        scenes += got
        prev = (prev + " | " + "; ".join(s.get("title", "") for s in got))[-1500:]
        log(f"  part {ci}/{len(chunks)}: {len(got)} scenes, {sum(1 for s in got if s.get('battle'))} battles")
    used_ids = set()
    for k, s in enumerate(scenes):                    # ids unique across the parts
        if s["id"] in used_ids:
            s["id"] = f"s{k + 1:02d}x"
        used_ids.add(s["id"])
    known = {s["id"] for s in scenes} | {x["id"] for x in extra}
    for s in scenes:
        if s.get("lose") and s["lose"] not in known:
            s["lose"] = None
        if s.get("win") and s["win"] not in known:
            s["win"] = None
    d = {"hero": hero or (cast["cast"][0]["en"] if cast["cast"] else "Hero"), "scenes": scenes,
         "extra_scenes": extra, "notes": notes, "created": time.strftime("%Y-%m-%d %H:%M")}
    _jsave(mdir(name) / "design.json", d)
    log(f"Design: {len(scenes)} scenes, {sum(1 for s in scenes if s.get('battle'))} battles, "
        f"{len(extra)} branch scenes (work/manga/design.json)")
    return d


def _page_block(r):
    out = [f"Page {r['page']}: {r.get('summary', '')}"]
    for p in r["panels"]:
        out.append(f" [{p['id']}] {p['what']}")
        out += [f"   {ln['speaker'] or '-'}: {ln['en']}" for ln in p["lines"][:12]]
        out += [f"   <GAME {m['type']}: {m['detail']}>" for m in p["mechanics"]]
    return "\n".join(out)


def _clean_scenes(raw, ids, start):
    """Every panel exactly once, in order: missing panels join the scene before them."""
    order = {pid: i for i, pid in enumerate(ids)}
    seen, out = set(), []
    for s in raw:
        pans = [p for p in s.get("panels") or [] if p in order and p not in seen]
        if not pans and not s.get("battle"):
            continue
        seen.update(pans)
        out.append(dict(s, panels=pans))
    for pid in ids:
        if pid in seen:
            continue
        i = order[pid]
        tgt = None
        for s in out:
            if s["panels"] and order[s["panels"][0]] <= i:
                tgt = s
        if tgt is None:
            if not out:
                out.append({"id": f"s{start + 1:02d}", "title": "", "panels": []})
            tgt = out[0]
        tgt["panels"].append(pid)
        tgt["panels"].sort(key=lambda x: order[x])
        seen.add(pid)
    key, last = {}, -1.0                       # a battle-only scene (no panels) stays after the scene before it
    for k, s in enumerate(out):
        last = float(order[s["panels"][0]]) if s["panels"] else last + 0.001
        key[id(s)] = (last, k)
    out.sort(key=lambda s: key[id(s)])
    used = set()
    for k, s in enumerate(out):
        if not s.get("id") or s["id"] in used:
            s["id"] = f"s{start + k + 1:02d}"
        used.add(s["id"])
    return out


# --- 4. build ----------------------------------------------------------------------------------------------------------
def _wrap(text):
    lines = []
    for para in str(text).split("\n"):
        lines += textwrap.wrap(para, WRAP) or [""]
    return [lines[i:i + BOX_LINES] for i in range(0, len(lines), BOX_LINES)] or [[""]]


def _say(cmds, ind, speaker, text):
    for box in _wrap(text):
        cmds.append({"code": 101, "indent": ind, "parameters": ["", 0, 0, 2, speaker or ""]})
        cmds += [{"code": 401, "indent": ind, "parameters": [ln]} for ln in box]


HUD_H = 92                                    # the HP bar's height: panels sit below it when it's shown


def _show(cmds, ind, pic, w, h, hud=False):
    top = HUD_H if hud else 8
    room_h = SCREEN_H - MSG_H - top - 8
    s = min((SCREEN_W - 16) / w, room_h / h, 2.0) * 100
    cmds.append({"code": 231, "indent": ind, "parameters": [PIC_ID, pic, 1, 0, SCREEN_W // 2,
                                                            top + room_h // 2, round(s), round(s), 255, 0]})


def build(name, log=print, cancel=None, gen_images=True, generate=None):
    from PIL import Image
    p = projects.pdir(name)
    game = p / "game"
    st = status(name)
    if not st["mz_project"]:
        raise RuntimeError("this project's game isn't an RPG Maker MZ project: import your blank MZ project (File > New "
                           "Project in RPG Maker MZ, zip the folder) into this project first")
    d = _jload(mdir(name) / "design.json")
    if not d:
        raise RuntimeError("design the game first")
    lines_by = {pnl["id"]: pnl for r in script(name) for pnl in r["panels"]}
    files = p / "mod" / "files"
    pics = files / "img" / "pictures" / "manga"
    pics.mkdir(parents=True, exist_ok=True)
    sizes = {}
    for pid in lines_by:
        src = mdir(name, "panels") / f"{pid}.png"
        if src.exists():
            shutil.copy2(src, pics / f"{pid}.png")
            with Image.open(src) as im:
                sizes[pid] = im.size
    log(f"Placed {len(sizes)} panel pictures (img/pictures/manga/)")
    # branch images
    gen_sizes = {}
    for x in d.get("extra_scenes") or []:
        for im in x.get("images") or []:
            key = re.sub(r"[^\w-]", "_", str(im.get("key") or x["id"]))
            out = pics / f"gen_{key}.png"
            if not out.exists():
                made = None
                if gen_images:
                    try:
                        made = (generate or _gen_image)(name, im, log)
                    except Exception as e:  # noqa: BLE001
                        log(f"  image {key}: not generated ({str(e)[:120]}); using a placeholder")
                if made:
                    shutil.copy2(made, out)
                else:
                    _placeholder(out, im.get("prompt", ""))
            with Image.open(out) as i2:
                gen_sizes[key] = i2.size
    # database
    dj = lambda rel: projects.current_json(name, rel)  # noqa: E731
    system, actors, enemies, troops, skills = dj("data/System.json"), dj("data/Actors.json"), dj("data/Enemies.json"), \
        dj("data/Troops.json"), dj("data/Skills.json")
    hero = d.get("hero") or "Hero"
    if len(actors) > 1 and actors[1]:
        actors[1]["name"] = hero
    def have(folder, base):                   # in the game or in the mod (any image extension MZ can load)
        return any((root / "img" / folder / f"{base}{ext}").exists() for root in (game, files) for ext in (".png", ".png_"))
    for a in actors:                           # a trimmed blank project may lack MZ's default sprites: MZ stops with
        if not a:                              # "Failed to load" for any picture it can't find, even an invisible one
            continue
        for field, folder in (("characterName", "characters"), ("faceName", "faces"), ("battlerName", "sv_actors")):
            if a.get(field) and not have(folder, a[field]):
                a[field] = ""
    for v in ("boat", "ship", "airship"):
        veh = system.get(v) or {}
        if veh.get("characterName") and not have("characters", veh["characterName"]):
            veh["characterName"] = ""
    system["partyMembers"] = [1]
    system["gameTitle"] = system.get("gameTitle") or hero
    system["startMapId"], system["startX"], system["startY"] = 1, 0, 0
    system["optTransparent"] = True
    if len(system.get("switches") or []) <= HUD_SWITCH:
        system["switches"] = (system.get("switches") or [""]) + [""] * (HUD_SWITCH + 1 - len(system.get("switches") or [""]))
    system["switches"][HUD_SWITCH] = "Manga HP HUD"
    enemies = [enemies[0] if enemies else None]
    troops = [troops[0] if troops else None]
    edir = files / "img" / "enemies"
    edir.mkdir(parents=True, exist_ok=True)
    battle_troop = {}
    for s in d["scenes"]:
        b = s.get("battle")
        if not b:
            continue
        eid = len(enemies)
        bname = f"manga_enemy_{eid:03d}"
        src = mdir(name, "panels") / f"{b.get('enemy_panel')}.png"
        if src.exists():
            with Image.open(src) as im:
                im = im.convert("RGBA")
                im.thumbnail((520, 380))           # fits between the top of the screen and the battle windows
                im.save(edir / f"{bname}.png")
                eh = im.height
        else:
            _placeholder(edir / f"{bname}.png", b.get("enemy", "Enemy"), (300, 300))
            eh = 300
        num = lambda k, dflt: max(1, int(float(b.get(k) or dflt)))  # noqa: E731
        enemies.append({"id": eid, "actions": [{"conditionParam1": 0, "conditionParam2": 0, "conditionType": 0,
                                                 "rating": 5, "skillId": 1}],
                        "battlerHue": 0, "battlerName": bname, "dropItems": [{"dataId": 1, "denominator": 1, "kind": 0}] * 3,
                        "exp": num("exp", 20), "traits": [{"code": 22, "dataId": 0, "value": 0.95},
                                                          {"code": 22, "dataId": 1, "value": 0.05},
                                                          {"code": 31, "dataId": 1, "value": 0}],
                        "gold": num("gold", 10), "name": str(b.get("enemy") or "Enemy")[:40], "note": "",
                        "params": [num("hp", 100), num("mp", 0) if b.get("mp") else 0, num("atk", 15), num("def", 10),
                                   num("mat", 10), num("mdf", 10), num("agi", 10), num("luk", 10)]})
        tid = len(troops)
        troops.append({"id": tid, "members": [{"enemyId": eid, "x": SCREEN_W // 2, "y": min(436, eh + 36),
                                               "hidden": False}],     # MZ places enemies by their bottom edge
                       "name": str(b.get("enemy") or "Enemy")[:40],
                       "pages": [{"conditions": {"actorHp": 50, "actorId": 1, "actorValid": False, "enemyHp": 50,
                                                 "enemyIndex": 0, "enemyValid": False, "switchId": 1, "switchValid": False,
                                                 "turnA": 0, "turnB": 0, "turnEnding": False, "turnValid": False},
                                  "list": [{"code": 0, "indent": 0, "parameters": []}], "span": 0}]})
        battle_troop[s["id"]] = tid
    # battle backgrounds: the scene's own panel, blurred and darkened (a blank project may have none of MZ's own)
    bbacks = _battlebacks(name, files, d)
    # the story event
    cmds, ind = [], 0
    by_extra = {x["id"]: x for x in d.get("extra_scenes") or []}
    ids = [s["id"] for s in d["scenes"]]
    for i, s in enumerate(d["scenes"]):
        cmds.append({"code": 118, "indent": ind, "parameters": [s["id"]]})
        cmds.append({"code": 121, "indent": ind, "parameters": [HUD_SWITCH, HUD_SWITCH, 0 if s.get("hud") else 1]})
        for pid in s["panels"]:
            if pid not in sizes:
                continue
            _show(cmds, ind, f"manga/{pid}", *sizes[pid], hud=bool(s.get("hud")))
            pnl = lines_by.get(pid, {})
            said = [ln for ln in pnl.get("lines", []) if ln.get("kind") != "sfx" or len(ln["en"]) > 3]
            if said:
                for ln in said:
                    _say(cmds, ind, ln["speaker"] if ln.get("kind") in ("speech", "thought") else "", ln["en"])
            else:
                cmds.append({"code": 230, "indent": ind, "parameters": [45]})
        if s["id"] in battle_troop:
            cmds.append({"code": 235, "indent": ind, "parameters": [PIC_ID]})
            cmds.append({"code": 283, "indent": ind, "parameters": [bbacks.get(s["id"], "manga_dark"), "manga_none"]})
            cmds.append({"code": 301, "indent": ind, "parameters": [0, battle_troop[s["id"]], False, True]})
            nxt = s.get("win") if s.get("win") in ids else (ids[i + 1] if i + 1 < len(ids) else "the_end")
            cmds.append({"code": 601, "indent": ind, "parameters": []})
            cmds.append({"code": 119, "indent": ind + 1, "parameters": [nxt]})
            cmds.append({"code": 0, "indent": ind + 1, "parameters": []})
            cmds.append({"code": 603, "indent": ind, "parameters": []})
            cmds.append({"code": 314, "indent": ind + 1, "parameters": [0, 0]})          # recover all after a loss
            cmds.append({"code": 119, "indent": ind + 1, "parameters": [s["lose"] if s.get("lose") in by_extra
                                                                        else s["id"]]})
            cmds.append({"code": 0, "indent": ind + 1, "parameters": []})
            cmds.append({"code": 604, "indent": ind, "parameters": []})
        elif s.get("win") in ids and s.get("win") != (ids[i + 1] if i + 1 < len(ids) else None):
            cmds.append({"code": 119, "indent": ind, "parameters": [s["win"]]})
    cmds.append({"code": 118, "indent": ind, "parameters": ["the_end"]})
    cmds.append({"code": 235, "indent": ind, "parameters": [PIC_ID]})
    _say(cmds, ind, "", "THE END")
    cmds.append({"code": 354, "indent": ind, "parameters": []})
    for x in d.get("extra_scenes") or []:
        cmds.append({"code": 118, "indent": ind, "parameters": [x["id"]]})
        imgs = x.get("images") or []
        lines = x.get("lines") or []
        per = max(1, -(-len(lines) // max(1, len(imgs)))) if imgs else len(lines)
        for k, im in enumerate(imgs or [None]):
            if im:
                key = re.sub(r"[^\w-]", "_", str(im.get("key") or x["id"]))
                _show(cmds, ind, f"manga/gen_{key}", *gen_sizes.get(key, (832, 1216)))
            for ln in lines[k * per:(k + 1) * per] if imgs else lines:
                _say(cmds, ind, ln.get("speaker", ""), ln.get("en", ""))
        then = x.get("then") or "retry"
        cmds.append({"code": 235, "indent": ind, "parameters": [PIC_ID]})
        if then == "gameover":
            cmds.append({"code": 353, "indent": ind, "parameters": []})
        else:
            back = next((s["id"] for s in d["scenes"] if s.get("lose") == x["id"]), ids[0])
            cmds.append({"code": 119, "indent": ind, "parameters": [then if then in ids else back]})
    cmds.append({"code": 0, "indent": 0, "parameters": []})
    mp = dj("data/Map001.json")
    mp["events"] = [None, {"id": 1, "name": "Manga story", "note": "", "x": 0, "y": 0, "pages": [{
        "conditions": {"actorId": 1, "actorValid": False, "itemId": 1, "itemValid": False, "selfSwitchCh": "A",
                       "selfSwitchValid": False, "switch1Id": 1, "switch1Valid": False, "switch2Id": 1,
                       "switch2Valid": False, "variableId": 1, "variableValid": False, "variableValue": 0},
        "directionFix": False, "image": {"characterIndex": 0, "characterName": "", "direction": 2, "pattern": 0,
                                         "tileId": 0},
        "list": cmds, "moveFrequency": 3, "moveRoute": {"list": [{"code": 0, "parameters": []}], "repeat": True,
                                                        "skippable": False, "wait": False},
        "moveSpeed": 3, "moveType": 0, "priorityType": 0, "stepAnime": False, "through": False, "trigger": 3,
        "walkAnime": True}]}]
    mp["encounterList"] = []
    mp["data"] = [0] * len(mp.get("data") or [])   # an empty, black map: only the manga is on screen
    mp["parallaxName"], mp["parallaxShow"] = "", False
    mp["bgm"], mp["bgs"] = dict(mp.get("bgm") or {}, name=""), dict(mp.get("bgs") or {}, name="")
    mp["autoplayBgm"], mp["autoplayBgs"] = False, False
    mp["specifyBattleback"] = True                 # never fall back to terrain backgrounds the project may not have
    mp["battleback1Name"], mp["battleback2Name"] = "manga_dark", "manga_none"
    # sounds the project doesn't have (a trimmed blank project): MZ stops at the first one it can't load
    def have_audio(kind, base):
        return any((root / "audio" / kind / f"{base}{ext}").exists() for root in (game, files)
                   for ext in (".ogg", ".m4a", ".ogg_", ".m4a_"))
    anims = dj("data/Animations.json")
    dropped = 0
    for an in anims:
        if not an:
            continue
        keep = [t for t in an.get("soundTimings") or [] if not (t.get("se") or {}).get("name")
                or have_audio("se", t["se"]["name"])]
        dropped += len(an.get("soundTimings") or []) - len(keep)
        an["soundTimings"] = keep
    for key, kind in (("titleBgm", "bgm"), ("battleBgm", "bgm"), ("victoryMe", "me"), ("defeatMe", "me"),
                      ("gameoverMe", "me")):
        if (system.get(key) or {}).get("name") and not have_audio(kind, system[key]["name"]):
            system[key]["name"] = ""
    for snd in system.get("sounds") or []:
        if snd.get("name") and not have_audio("se", snd["name"]):
            snd["name"] = ""
    if dropped:
        log(f"  {dropped} animation sound(s) this project doesn't have were left out (silent hits instead of an error)")
    for rel, doc in (("data/System.json", system), ("data/Actors.json", actors), ("data/Enemies.json", enemies),
                     ("data/Troops.json", troops), ("data/Map001.json", mp), ("data/Animations.json", anims)):
        f = files / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    _write_hud(name, files)
    rep = {"scenes": len(d["scenes"]), "battles": len(battle_troop), "branches": len(d.get("extra_scenes") or []),
           "pictures": len(sizes), "generated": len(gen_sizes), "commands": len(cmds),
           "built": time.strftime("%Y-%m-%d %H:%M")}
    _jsave(mdir(name) / "build.json", rep)
    log(f"Built: {rep['scenes']} scenes, {rep['battles']} battles, {rep['branches']} branches, {rep['pictures']} panels, "
        f"{rep['generated']} new images. Playtest it, then Build modded game.")
    return rep


HUD_JS = """//=============================================================================
// MangaHUD.js
//=============================================================================
/*:
 * @target MZ
 * @plugindesc Shows the hero's HP bar on screen while switch 90 is ON (manga scenes that show one).
 * @author Mod Studio
 */
(() => {
  const SW = %d;
  class Window_MangaHud extends Window_Base {
    initialize() { super.initialize(new Rectangle(8, 8, 300, 76)); this.opacity = 160; this._last = ""; this.refresh(); }
    update() {
      super.update();
      this.visible = $gameSwitches.value(SW);
      const a = $gameParty.leader();
      const key = a ? `${a.hp}/${a.mhp}` : "";
      if (key !== this._last) this.refresh();
    }
    refresh() {
      this.contents.clear();
      const a = $gameParty.leader();
      if (!a) return;
      this._last = `${a.hp}/${a.mhp}`;
      this.drawText(a.name(), 0, 0, 120);
      const w = 150, x = 116, y = 12, h = 14, r = a.mhp > 0 ? a.hp / a.mhp : 0;
      this.contents.fillRect(x, y, w, h, ColorManager.gaugeBackColor());
      this.contents.gradientFillRect(x, y, Math.floor(w * r), h, ColorManager.hpGaugeColor1(), ColorManager.hpGaugeColor2());
      this.contents.fontSize = 18;
      this.drawText(`HP ${a.hp} / ${a.mhp}`, x, 18, w, "right");
      this.resetFontSettings();
    }
  }
  const _create = Scene_Map.prototype.createAllWindows;
  Scene_Map.prototype.createAllWindows = function() {
    _create.call(this);
    this._mangaHud = new Window_MangaHud();
    this.addWindow(this._mangaHud);
  };
})();
""" % HUD_SWITCH


def _write_hud(name, files):
    (files / "js" / "plugins").mkdir(parents=True, exist_ok=True)
    (files / "js" / "plugins" / "MangaHUD.js").write_text(HUD_JS, encoding="utf-8")
    pj = files / "js" / "plugins.js"
    src = pj if pj.exists() else projects.pdir(name) / "game" / "js" / "plugins.js"
    txt = src.read_text(encoding="utf-8") if src.exists() else "var $plugins =\n[\n];\n"
    m = re.search(r"\[.*\]", txt, re.S)
    arr = json.loads(m.group(0)) if m else []
    arr = [x for x in arr if x.get("name") != "MangaHUD"]
    arr.append({"name": "MangaHUD", "status": True, "description": "HP bar on screen in manga scenes", "parameters": {}})
    pj.write_text("// Generated by RPG Maker.\n// Do not edit this file directly.\nvar $plugins =\n"
                  + json.dumps(arr, ensure_ascii=False, indent=0) + ";\n", encoding="utf-8")


def _battlebacks(name, files, d):
    from PIL import Image, ImageEnhance, ImageFilter
    b1, b2 = files / "img" / "battlebacks1", files / "img" / "battlebacks2"
    b1.mkdir(parents=True, exist_ok=True)
    b2.mkdir(parents=True, exist_ok=True)
    W, H = 1000, 740
    Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(b2 / "manga_none.png")
    dark = Image.new("RGB", (W, H), (14, 10, 22))
    dark.save(b1 / "manga_dark.png")
    out = {}
    for s in d["scenes"]:
        if not s.get("battle"):
            continue
        pid = (s.get("panels") or [None])[0] or s["battle"].get("enemy_panel")
        src = mdir(name, "panels") / f"{pid}.png" if pid else None
        if not src or not src.exists():
            continue
        with Image.open(src) as im:
            im = im.convert("RGB")
            sc = max(W / im.width, H / im.height)
            im = im.resize((int(im.width * sc) + 1, int(im.height * sc) + 1))
            l, t = (im.width - W) // 2, (im.height - H) // 2
            im = im.crop((l, t, l + W, t + H)).filter(ImageFilter.GaussianBlur(10))
            im = ImageEnhance.Brightness(im).enhance(0.45)
            key = "manga_bb_" + re.sub(r"[^\w-]", "_", s["id"])
            im.save(b1 / f"{key}.png")
            out[s["id"]] = key
    return out


def _placeholder(out, text, size=(640, 420)):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", size, (24, 18, 32))
    dr = ImageDraw.Draw(im)
    y = 20
    for ln in textwrap.wrap(str(text), 60)[:14]:
        dr.text((20, y), ln, fill=(220, 210, 235))
        y += 22
    im.save(out)


def _gen_image(name, im, log):
    from . import art
    files = art.generate(name, str(im.get("prompt", ""))[:600], style="none", width=832, height=1216, count=1,
                         characters=im.get("characters") or None, check=False)
    if not files:
        return None
    log(f"  generated {files[0]}")
    return projects.pdir(name) / "art" / files[0]
