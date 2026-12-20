"""Qwen's art pipeline tools: find and propose character LoRAs, build training sets, pick the game-style training
images, train, test characters and keep the visual library. Run inside a chat turn or a plan step, like ART.

Safety: Civitai searches ask for SFW models only and drop anything flagged NSFW (model or preview image); nothing is
downloaded until the user approves the proposal in the studio; training sets come from the safe-rated image board the
Character library already uses; game files are never changed by these tools.
"""
import base64
import io
import json
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid

from . import projects

TOOL_RX = re.compile(r"<<<\s*(ARTMODEL|LORASEARCH|LORAPROPOSE|CHARSET|STYLEIMAGES|STYLEPICK|TRAINSTYLE|TESTCHARS|VISNOTE"
                     r"|MANGASTATUS|MANGAREAD|MANGADESIGN|MANGASCENE|MANGALINE|MANGABUILD)\b"
                     r"[ \t]*:?[ \t]*(.*?)\s*>>>(?:\s*END)?", re.S)
SDXL_BASES = ("illustrious", "noobai", "sdxl", "pony")
APPROVAL_WAIT = 30 * 60

DOCS = """- ART PIPELINE tools (character swaps and art that matches the game; each runs right away and reports back):
  <<<LORASEARCH kaguya shinomiya>>>        search Civitai for character LoRAs (SDXL / Illustrious / NoobAI / Pony, or Anima ones on an Anima project,
                                            safe-for-work only); shows candidates with previews, numbered
  <<<LORAPROPOSE {"pick": 2, "name": "Kaguya", "triggers": "shinomiya kaguya", "look": "black hair, red eyes,
     folded ponytail, school uniform", "weight": 0.8, "why": "Illustrious, 40k downloads, previews match the anime"}>>>
                                            ask the user to approve importing it (nothing downloads until they do;
                                            this waits for their answer). "pick" is the LORASEARCH number, or give "url"
  <<<CHARSET {"name": "Kaguya", "tag": "shinomiya_kaguya", "count": 40, "extra": "anime_screencap", "check": true}>>>
                                            download a training set of the character from the safe-rated image board
                                            into the Character library and select it for this project's style training
  <<<STYLEIMAGES pictures>>>               list the game images you can train the style on (filter optional), with
                                            the character the studio thinks is in each
  <<<STYLEPICK {"add": [["game/www/img/pictures/cg_01.png", "Mona"], ["game/www/img/titles1/Title.png", ""]],
     "remove": ["..."], "clear": false}>>>   choose the game-style training images (and who is in each; "" = nobody)
  <<<TRAINSTYLE>>>                          train the game-style LoRA on the selection (30-60 min; you are paused
                                            meanwhile and continue with the result)
  <<<TESTCHARS Kaguya, Mona>>>              draw each character once, score it against their reference, and show you
                                            the images (results also go into the visual library)
  <<<ARTMODEL realvis>>>                     switch this project's image model (sdxl = general/pixel, noobai or
                                            animagine = anime, realvis = semi-realistic / 3D-render CG look);
                                            downloads it first if needed. Training and ART use the selected model, so
                                            switch BEFORE TRAINSTYLE. <<<ARTMODEL>>> alone lists them.
  <<<VISNOTE Kaguya: weight 0.7 + 'red hair ribbon' in the prompt fixes the missing ribbon>>>
                                            remember a visual lesson across projects (character or "style <name>")
  For a character swap: study who is being replaced and where their art lives; get the new character (LORASEARCH +
  LORAPROPOSE, or CHARSET if no good LoRA exists); pick 15-30 varied game images for the style (STYLEPICK, a few of
  the replaced character labelled with their name, more images of the new character than of them); TRAINSTYLE;
  TESTCHARS and fix weak results; then regenerate each still/face/sprite with ART using the original as the layout
  reference and target. Stop for the user's look after the first test images before replacing everything.
- MANGA -> GAME tools (when this project turns a manga into an RPG Maker MZ game; the script is
  work/manga/script.md, the cast/glossary work/manga/cast.json, the game design work/manga/design.json: READ them):
  <<<MANGASTATUS>>>                          what's done: pages, panels, pages read, design, build
  <<<MANGAREAD 0001-0020>>>                  read + translate those pages (vision); "redo 0005" re-reads one; empty = all unread
  <<<MANGADESIGN>>>                          (re)design the whole game from the script: scenes, battles, branches
  <<<MANGASCENE {"scene": {"id": "s04", "title": "...", "panels": [...], "hud": true, "battle": {"enemy": "...",
     "enemy_panel": "p0012_2", "hp": 180, "atk": 20, "def": 12}, "lose": "s04_lose"}}>>>   add or replace a scene
  <<<MANGASCENE {"extra": {"id": "s04_lose", "title": "...", "lines": [{"speaker": "Lilith", "en": "..."}],
     "images": [{"key": "s04_lose_1", "prompt": "...", "characters": ["Lilith"]}], "then": "retry"}}>>>
                                              add or replace a branch scene ("then": retry | gameover | a scene id)
  <<<MANGASCENE {"remove": "s04_lose"}>>>
  <<<MANGALINE {"panel": "p0012_3", "index": 0, "en": "better translation", "speaker": "Lilith"}>>>  fix one line
  <<<MANGABUILD {"images": true}>>>           write the game (pictures, story event, battles, branches, HP HUD);
                                              images:true generates missing branch images (slow)
  Then playtest with CLOUDTEST like any game."""


def has_tools(reply):
    return bool(TOOL_RX.search(reply or ""))


def _json(arg):
    arg = (arg or "").strip()
    if not arg.startswith("{"):
        return None
    try:
        return json.loads(arg)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", arg, re.S)
        return json.loads(m.group(0)) if m else None


def _work(name):
    d = projects.pdir(name) / "work" / "artpipe"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- Civitai search -------------------------------------------------------------------------------------------------
def _get(url, limit=8_000_000):
    from . import charlora, web
    web.check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "ModStudio"})
    with charlora._opener().open(req, timeout=30) as r:
        return r.read(limit)


def _thumb(raw, side=384):
    from PIL import Image
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def _safe_img(img):
    lvl = img.get("nsfwLevel")
    if isinstance(lvl, (int, float)):
        return lvl <= 1
    return str(img.get("nsfw", "None")).lower() in ("none", "false", "")


ANIMA_BASES = ("anima",)


def search_civitai(query, get=None, limit=6, bases=SDXL_BASES):
    """-> [{"n", "name", "version", "base", "triggers", "downloads", "url", "file_mb", "preview"}] (SFW; SDXL family,
    or Anima with bases=ANIMA_BASES)"""
    get = get or _get
    q = urllib.parse.urlencode({"query": query, "types": "LORA", "nsfw": "false", "sort": "Most Downloaded",
                                "limit": 20})
    data = json.loads(get(f"https://civitai.com/api/v1/models?{q}", 5_000_000))
    out = []
    for it in data.get("items") or []:
        if it.get("nsfw") or (isinstance(it.get("nsfwLevel"), (int, float)) and it["nsfwLevel"] > 1):
            continue
        for v in it.get("modelVersions") or []:
            base = str(v.get("baseModel") or "")
            if not base.lower().startswith(bases):
                continue
            files = [f for f in v.get("files") or [] if str(f.get("name", "")).lower().endswith(".safetensors")]
            if not files:
                continue
            imgs = [i for i in v.get("images") or [] if _safe_img(i) and i.get("url")]
            out.append({"n": len(out) + 1, "name": it.get("name"), "version": v.get("name"), "base": base,
                        "triggers": v.get("trainedWords") or [], "downloads": (it.get("stats") or {}).get("downloadCount"),
                        "url": f"https://civitai.com/models/{it.get('id')}?modelVersionId={v.get('id')}",
                        "file_mb": round(max(f.get("sizeKB") or 0 for f in files) / 1024),
                        "preview": imgs[0]["url"] if imgs else None})
            break                                       # newest matching version of each model
        if len(out) >= limit:
            break
    return out


# --- proposals (user approval) --------------------------------------------------------------------------------------
def _pfile():
    from . import charlora
    return charlora.root() / "proposals.json"


_plock = threading.Lock()


def proposals(status=None):
    try:
        allp = json.loads(_pfile().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        allp = []
    return [p for p in allp if status is None or p["status"] == status]


def _save_proposals(allp):
    _pfile().write_text(json.dumps(allp[-100:], indent=1, ensure_ascii=False), encoding="utf-8")


def propose(project, info):
    with _plock:
        allp = proposals()
        p = dict(info, id=uuid.uuid4().hex[:10], project=project, status="pending",
                 created=time.strftime("%Y-%m-%d %H:%M"))
        allp.append(p)
        _save_proposals(allp)
    return p


def decide(pid, approve, note=""):
    with _plock:
        allp = proposals()
        for p in allp:
            if p["id"] == pid and p["status"] == "pending":
                p["status"] = "approved" if approve else "rejected"
                p["note"] = str(note or "")[:300]
                p["decided"] = time.strftime("%Y-%m-%d %H:%M")
                _save_proposals(allp)
                return p
    raise KeyError("no pending proposal " + str(pid))


def preview_file(pid):
    from . import charlora
    return charlora.root() / "previews" / f"{re.sub(r'[^a-f0-9]', '', pid)}.jpg"


# --- the tools ---------------------------------------------------------------------------------------------------------
def _stream(fn, *a, **k):
    """Run fn(log=...) in a thread; yield ("status", line) as it logs, then ("value", result) or raise its error."""
    q, box = queue.Queue(), {}

    def run():
        try:
            box["v"] = fn(*a, log=lambda m: q.put(str(m)), **k)
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
        finally:
            q.put(None)
    threading.Thread(target=run, daemon=True).start()
    while True:
        m = q.get()
        if m is None:
            break
        yield ("status", m)
    if "e" in box:
        raise box["e"]
    yield ("value", box.get("v"))


def _img_url(raw):
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode()


def t_artmodel(name, arg, ctx):
    from . import art
    want = (arg or "").strip().lower()
    cur = art.model_id(name)
    if not want:
        return "ARTMODEL: " + "; ".join(f"{k} = {m['label']}" + (" (selected)" if k == cur else "")
                                        + ("" if art.downloaded(k) else " (not downloaded)") for k, m in art.MODELS.items())
    if want not in art.MODELS:
        return f"ARTMODEL: unknown model {want!r}; choose one of {', '.join(art.MODELS)}"
    if not art.downloaded(want):
        ctx["status"](f"Downloading {art.MODELS[want]['label']} (one time, several GB) ...")
        for ev in _stream(ctx.get("download") or art.download, want):
            if ev[0] == "status":
                ctx["status"](ev[1])
    projects.save_settings(name, {"art_model": want})
    from . import style
    lora = style.config_for(name).get("lora") or {}
    note = (f" The trained game style was made for {lora['base']}, so it's off with this model until you TRAINSTYLE "
            "again." if lora.get("base") and lora["base"] != want else "")
    return f"ARTMODEL: this project now draws with {art.MODELS[want]['label']}.{note} {art.MODELS[want]['prompt_hint']}"


def t_lorasearch(name, arg, ctx):
    from . import web
    if not web.enabled():
        return "LORASEARCH needs web access: the user can turn on 'Let Qwen search the web' in the Memory tab. Until " \
               "then use CHARSET to build a training set instead."
    from . import art
    anima = art.is_anima(art.model_id(name))
    res = search_civitai(arg.strip(), get=ctx.get("get"), bases=ANIMA_BASES if anima else SDXL_BASES)
    (_work(name) / "last_search.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    family = "Anima" if anima else "SDXL-family"
    if not res:
        return (f"LORASEARCH {arg}: no SFW {family} character LoRAs found. Try other spellings" +
                (", or ARTMODEL noobai (far more SDXL LoRAs exist), or use CHARSET." if anima else ", or use CHARSET."))
    lines = [f"LORASEARCH {arg}: {len(res)} {family} candidates (previews attached in order, where available):"]
    for r in res:
        lines.append(f"  {r['n']}. {r['name']} [{r['version']}] base {r['base']}, {r['downloads']} downloads, "
                     f"{r['file_mb']} MB, triggers: {', '.join(r['triggers'][:6]) or '(none listed)'}")
        if r.get("preview") and len(ctx["images"]) < 6:
            try:
                ctx["images"].append(_img_url(_thumb((ctx.get("get") or _get)(r["preview"]))))
            except Exception:  # noqa: BLE001
                lines[-1] += " (preview not loaded)"
    lines.append("Prefer Illustrious / NoobAI versions, previews that look like the character, and listed trigger "
                 "words. Propose one with LORAPROPOSE.")
    return "\n".join(lines)


def t_loraproprose(name, arg, ctx):
    from . import charlora
    d = _json(arg) or {}
    res = []
    try:
        res = json.loads((_work(name) / "last_search.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
    pick = next((r for r in res if r["n"] == int(d.get("pick") or 0)), None) if d.get("pick") else None
    url = d.get("url") or (pick or {}).get("url")
    if not url or not d.get("name"):
        return 'LORAPROPOSE needs {"pick": N from LORASEARCH or "url": ..., "name": "Character", ...}'
    charlora.resolve_url(url, get_json=lambda u: {"modelVersions": [{"id": 0}]})     # https + allowed host only
    info = {"url": url, "name": str(d["name"]).strip(), "triggers": d.get("triggers") or ", ".join((pick or {}).get("triggers", [])[:3]),
            "look": d.get("look") or "", "weight": float(d.get("weight") or 0.8), "why": str(d.get("why") or "")[:500],
            "title": (pick or {}).get("name") or "", "base": (pick or {}).get("base") or "",
            "file_mb": (pick or {}).get("file_mb")}
    p = propose(name, info)
    if pick and pick.get("preview"):
        try:
            f = preview_file(p["id"])
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(_thumb((ctx.get("get") or _get)(pick["preview"]), 512))
        except Exception:  # noqa: BLE001
            pass
    ctx["status"](f"Waiting for your approval: import '{info['title'] or url}' as {info['name']}? (Art tab > "
                  "Imported character LoRAs, or the banner in the AI mod builder)")
    t0, last = time.time(), time.time()
    sleep = ctx.get("sleep") or time.sleep
    wait = ctx.get("approval_wait", APPROVAL_WAIT)
    while True:
        cur = next((x for x in proposals() if x["id"] == p["id"]), p)
        if cur["status"] != "pending":
            break
        if ctx["cancel"] is not None and ctx["cancel"].is_set():
            return "Stopped while waiting for approval (the proposal stays in the Art tab)."
        if time.time() - t0 > wait:
            return (f"The user hasn't answered the proposal yet (it stays in the Art tab). Don't import or download it "
                    f"another way. End this step; it continues when they approve and build again.")
        if time.time() - last > 60:
            ctx["status"]("still waiting for your approval of the LoRA proposal")
            last = time.time()
        sleep(3)
    if cur["status"] == "rejected":
        return f"The user REJECTED importing {info['name']} from {url}" + (f": {cur.get('note')}" if cur.get("note") else "") \
            + ". Don't propose it again; try another candidate or CHARSET."
    lines = []
    m = None
    for ev in _stream(charlora.download, url, info["name"], info["triggers"], info["look"], info["weight"],
                      cancel=ctx["cancel"], opener=ctx.get("opener"), get_json=ctx.get("get_json")):
        if ev[0] == "status":
            ctx["status"](ev[1])
            lines.append(ev[1])
        else:
            m = ev[1]
    charlora.set_enabled(name, m["slug"], True)
    return (f"Approved and imported {m['name']} (SDXL LoRA, {m['size'] // 1048576} MB, triggers "
            f"{', '.join(m['triggers'])}, weight {m['weight']}). It's on for this project: put \"{m['name']}\" in "
            "ART \"characters\". TESTCHARS it next.")


def t_charset(name, arg, ctx):
    from . import charlib
    d = _json(arg) or {}
    if not d.get("name") or not d.get("tag"):
        return 'CHARSET needs {"name": "Kaguya", "tag": "shinomiya_kaguya", "count": 40}'
    n = None
    for ev in _stream(ctx.get("charlib_download") or charlib.download, d["name"], d["tag"],
                      max(5, min(120, int(d.get("count") or 40))), check=bool(d.get("check", True)),
                      extra=d.get("extra", "")):
        if ev[0] == "status":
            ctx["status"](ev[1])
        else:
            n = ev[1]
    used = charlib.use_in_project(d["name"], name, log=ctx["status"]) if d.get("use", True) else None
    folder = projects.pdir(name) / "training" / str(d["name"]).strip()
    for f in sorted(folder.glob("*"))[:4] if folder.exists() else []:
        try:
            ctx["images"].append(_img_url(_thumb(f.read_bytes(), 256)))
        except Exception:  # noqa: BLE001
            pass
    return (f"CHARSET {d['name']}: {n} new images in the Character library"
            + (f"; {used['selected']} selected for this project's style training ({used['total']} selected in total)"
               if used else "") + ". A few are attached: check they really show the character.")


def t_styleimages(name, arg, ctx):
    from . import style
    flt = (arg or "").strip().lower()
    cands = style.candidates(name)
    cfg = style.config_for(name)
    sel = {t["path"]: t.get("character", "") for t in cfg.get("train") or []}
    rows = [c for c in cands if not flt or flt in c["path"].lower() or flt in str(c.get("suggest", "")).lower()]
    lines = [f"STYLEIMAGES {flt or '(all)'}: {len(rows)} of {len(cands)} images; {len(sel)} selected for training"]
    for c in rows[:250]:
        mark = "[x]" if c["path"] in sel else "[ ]"
        who = sel.get(c["path"]) or c.get("suggest") or ""
        lines.append(f"  {mark} {c['path']}" + (f"  ({c.get('w')}x{c.get('h')})" if c.get("w") else "")
                     + (f"  {who}" if who else ""))
    if len(rows) > 250:
        lines.append(f"  ... {len(rows) - 250} more (use a filter)")
    return "\n".join(lines)


def t_stylepick(name, arg, ctx):
    from . import style
    d = _json(arg) or {}
    cfg = style.config_for(name)
    train = [] if d.get("clear") else list(cfg.get("train") or [])
    valid = {c["path"] for c in style.candidates(name)}
    gone = set(d.get("remove") or [])
    train = [t for t in train if t["path"] not in gone]
    have = {t["path"]: t for t in train}
    bad = []
    for item in d.get("add") or []:
        path, who = (item[0], item[1] if len(item) > 1 else "") if isinstance(item, (list, tuple)) else (item, "")
        if path not in valid:
            bad.append(path)
            continue
        if path in have:
            have[path]["character"] = who
        else:
            t = {"path": path, "character": who}
            train.append(t)
            have[path] = t
    style.save_config(name, {"train": train})
    counts = {}
    for t in train:
        counts[t.get("character") or "(style only)"] = counts.get(t.get("character") or "(style only)", 0) + 1
    warn = style.balance_warnings(style.config_for(name))
    return (f"STYLEPICK: {len(train)} selected: " + ", ".join(f"{k} {v}" for k, v in counts.items())
            + (f"\nNot game/training images (skipped): {', '.join(bad[:10])}" if bad else "")
            + ("\nWarnings: " + "; ".join(warn) if warn else ""))


def t_trainstyle(name, arg, ctx):
    from . import gamestudy, style
    ctx["status"]("Training the game style (Qwen pauses while the GPU trains; 30-60 min) ...")
    res = None
    for ev in _stream(ctx.get("train") or style.train, name, cancel=ctx["cancel"]):
        if ev[0] == "status":
            ctx["status"](ev[1])
        else:
            res = ev[1]
    if ctx.get("wait_model", True):
        gamestudy._wait_model(ctx["status"], ctx["cancel"])
    lora = style.config_for(name).get("lora") or {}
    return (f"TRAINSTYLE finished: {res}. Trained characters: "
            + ", ".join(f"{c['name']} ({c.get('count', '?')} images)" for c in lora.get("characters", []))
            + ". Run TESTCHARS next.")


def t_testchars(name, arg, ctx):
    from . import art, style
    only = [x.strip() for x in (arg or "").split(",") if x.strip()] or None
    res = None
    for ev in _stream(ctx.get("test") or style.test_characters, name, only=only):
        if ev[0] == "status":
            ctx["status"](ev[1])
        else:
            res = ev[1]
    lines = ["TESTCHARS (images attached in this order; results saved in the visual library):"]
    for r in res or []:
        lines.append(f"  {r['name']}: score {r.get('score')}" + (f" - {'; '.join(r.get('problems') or [])}"
                                                                    if r.get("problems") else ""))
        if r.get("file") and len(ctx["images"]) < 6:
            try:
                from . import coder
                url, _ = coder.image_for_model(name, f"art/{r['file']}")
                ctx["images"].append(url)
            except Exception:  # noqa: BLE001
                pass
    lines.append("Look at the images yourself too. Under 7: fix (weight, look tags, more/better training images) and "
                 "test again; save what fixed it with VISNOTE.")
    return "\n".join(lines)


def t_visnote(name, arg, ctx):
    from . import vislib
    m = re.match(r"\s*(style\s+)?([^:]{1,60}):\s*(.+)", arg or "", re.S)
    if not m:
        return "VISNOTE needs 'Name: what you learned' (or 'style GameName: ...')"
    kind = "style" if m.group(1) else "character"
    vislib.note(m.group(2).strip(), m.group(3), project=name, kind=kind)
    return f"VISNOTE saved for {kind} {m.group(2).strip()}."


def _manga_run(name, ctx, fn, *a, **k):
    res = None
    for ev in _stream(fn, name, *a, cancel=ctx["cancel"], **k):
        if ev[0] == "status":
            ctx["status"](ev[1])
        else:
            res = ev[1]
    return res


def t_mangastatus(name, arg, ctx):
    from . import manga
    st = manga.status(name)
    return (f"MANGASTATUS: {st['pages']} pages, {st['panels']} panels, {st['read']} read; design: {st['design']}; "
            f"built: {st['built']}; blank MZ project imported: {st['mz_project']}; cast: "
            + ", ".join(c["en"] for c in st["cast"].get("cast", [])[:20]))


def t_mangaread(name, arg, ctx):
    from . import manga
    a = (arg or "").strip()
    redo = a.startswith("redo")
    a = a.replace("redo", "").strip()
    only = None
    if a:
        only = set()
        for part in re.split(r"[,\s]+", a):
            m = re.match(r"(\d+)(?:-(\d+))?$", part)
            if m:
                lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
                only |= {f"{i:04d}" for i in range(lo, hi + 1)}
    res = _manga_run(name, ctx, manga.read, chat=ctx.get("chat"), pages_only=only, redo=redo)
    return f"MANGAREAD: {res}. The script is in work/manga/script.md."


def t_mangadesign(name, arg, ctx):
    from . import manga
    d = _manga_run(name, ctx, manga.design, chat=ctx.get("chat"))
    return (f"MANGADESIGN: {len(d['scenes'])} scenes, {sum(1 for s in d['scenes'] if s.get('battle'))} battles, "
            f"{len(d['extra_scenes'])} branch scenes, hero {d['hero']}. READ work/manga/design.json to review it.")


def t_mangascene(name, arg, ctx):
    from . import manga
    d = _json(arg) or {}
    f = manga.mdir(name) / "design.json"
    des = manga._jload(f) or {"hero": "", "scenes": [], "extra_scenes": []}
    valid = {p["id"] for r in manga.script(name) for p in r["panels"]}
    if d.get("remove"):
        rid = d["remove"]
        des["scenes"] = [s for s in des["scenes"] if s["id"] != rid]
        des["extra_scenes"] = [x for x in des["extra_scenes"] if x["id"] != rid]
        manga._jsave(f, des)
        return f"MANGASCENE: removed {rid}."
    if d.get("scene"):
        sc = d["scene"]
        bad = [p for p in sc.get("panels") or [] if p not in valid]
        if bad or not sc.get("id"):
            return f"MANGASCENE: refused (id missing or unknown panels: {bad[:8]})"
        taken = {p for s in des["scenes"] if s["id"] != sc["id"] for p in s.get("panels") or []}
        dup = [p for p in sc.get("panels") or [] if p in taken]
        if dup:
            return f"MANGASCENE: refused, panels already in other scenes: {dup[:8]} (move them out first)"
        idx = next((i for i, s in enumerate(des["scenes"]) if s["id"] == sc["id"]), None)
        if idx is None:
            des["scenes"].append(sc)
        else:
            des["scenes"][idx] = sc
        manga._jsave(f, des)
        return f"MANGASCENE: scene {sc['id']} saved ({len(sc.get('panels') or [])} panels" + \
            (", battle" if sc.get("battle") else "") + "). MANGABUILD to apply."
    if d.get("extra"):
        x = d["extra"]
        if not x.get("id"):
            return "MANGASCENE: an extra scene needs an id"
        des["extra_scenes"] = [e for e in des["extra_scenes"] if e["id"] != x["id"]] + [x]
        manga._jsave(f, des)
        return f"MANGASCENE: branch scene {x['id']} saved. MANGABUILD to apply."
    return 'MANGASCENE needs {"scene": {...}}, {"extra": {...}} or {"remove": "id"}'


def t_mangaline(name, arg, ctx):
    from . import manga
    d = _json(arg) or {}
    pid = str(d.get("panel", ""))
    m = re.match(r"p(\d{4})_\d+$", pid)
    if not m:
        return "MANGALINE needs a panel id like p0012_3"
    f = manga.mdir(name, "read") / f"{m.group(1)}.json"
    r = manga._jload(f)
    pnl = next((p for p in (r or {}).get("panels", []) if p["id"] == pid), None)
    if not pnl:
        return f"MANGALINE: no panel {pid}"
    i = int(d.get("index", 0))
    if i >= len(pnl["lines"]):
        pnl["lines"].append({"speaker": d.get("speaker", ""), "kind": d.get("kind", "speech"), "zh": "", "en": d.get("en", "")})
    else:
        if "en" in d:
            pnl["lines"][i]["en"] = str(d["en"])
        if "speaker" in d:
            pnl["lines"][i]["speaker"] = str(d["speaker"])
    manga._jsave(f, r)
    manga.write_script(name)
    return f"MANGALINE: {pid} line {i} updated. MANGABUILD to apply."


def t_mangabuild(name, arg, ctx):
    from . import manga
    d = _json(arg) or {}
    rep = _manga_run(name, ctx, manga.build, gen_images=bool(d.get("images", True)), generate=ctx.get("generate"))
    return (f"MANGABUILD: {rep['scenes']} scenes, {rep['battles']} battles, {rep['branches']} branches, "
            f"{rep['pictures']} panels, {rep['generated']} new images. Playtest it (CLOUDTEST).")


HANDLERS = {"ARTMODEL": t_artmodel, "MANGASTATUS": t_mangastatus, "MANGAREAD": t_mangaread, "MANGADESIGN": t_mangadesign,
            "MANGASCENE": t_mangascene, "MANGALINE": t_mangaline, "MANGABUILD": t_mangabuild,
            "LORASEARCH": t_lorasearch, "LORAPROPOSE": t_loraproprose, "CHARSET": t_charset,
            "STYLEIMAGES": t_styleimages, "STYLEPICK": t_stylepick, "TRAINSTYLE": t_trainstyle,
            "TESTCHARS": t_testchars, "VISNOTE": t_visnote}


def run(name, reply, cancel=None, **opts):
    """Generator: ("status", text) while working, then ("result", (note_for_qwen, [image data urls]))."""
    q = queue.Queue()
    ctx = dict(opts, cancel=cancel, images=[], status=lambda m: q.put(("status", m)))
    notes = []
    for kind, arg in TOOL_RX.findall(reply)[:6]:
        if cancel is not None and cancel.is_set():
            break
        yield ("status", f"{kind} {arg.strip()[:80]}")
        box = {}

        def work(kind=kind, arg=arg, box=box):
            try:
                box["v"] = HANDLERS[kind](name, arg, ctx)
            except Exception as e:  # noqa: BLE001
                box["v"] = f"{kind} failed: {str(e)[:400]}"
            finally:
                q.put(("done", None))
        threading.Thread(target=work, daemon=True).start()
        while True:
            ev = q.get()
            if ev[0] == "done":
                break
            yield ev
        notes.append(box.get("v", f"{kind}: no result"))
    yield ("result", ("\n\n".join(notes), ctx["images"][:6]))
