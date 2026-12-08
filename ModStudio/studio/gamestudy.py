"""Game study: after a game is prepared, Qwen studies it in depth (mechanics, systems, content, custom code) and
researches what it can't work out, area by area, with the same read-only tools the mod builder has.

Output: work/docs/game_facts.md (hard numbers pulled from the game's data, no model), work/docs/game_study.md (the
report) and work/docs/game_study.json (sections + a short brief that goes into Qwen's instructions on every turn).
Nothing in the game or the mod is changed.
"""
import json
import re
import time
from collections import Counter
from pathlib import Path

from . import projects

AREAS = [
    ("overview", "Overview & story",
     "What the game is: title, genre, premise, setting, tone, main and side characters (who they are, how they relate), "
     "factions, chapters/routes/endings, how long it is. Use the text (Actors, maps' Show Text, script files) and, if the "
     "title is known, the web (store page, wiki, VNDB/fan wiki, walkthrough)."),
    ("loop", "Core gameplay loop & controls",
     "What the player actually does minute to minute and over a session: exploration, dialogue choices, battles, "
     "puzzles, minigames, management, dating/affection, crafting... Controls, menus, custom scenes or HUDs, how a "
     "session flows from title screen to save."),
    ("battle", "Battle & challenge systems",
     "Battle system type (turn-based, ATB/TPB, action, side view...), damage formulas and what drives them, elements, "
     "states/buffs, enemy design and AI, difficulty, escape/defeat handling, special mechanics (combos, limit breaks, "
     "summons, QTEs). If the game has no battles, the main challenge system instead (puzzles, timers, stealth...)."),
    ("progression", "Progression & economy",
     "Levels/EXP curves, stats, skill learning, equipment, items, shops and prices, currency sources and sinks, rewards, "
     "unlocks, the switches/variables that gate story and content, affection/flags, new game+, achievements."),
    ("world", "World & content map",
     "Maps/rooms/scenes/chapters and how they connect, key events and quests, recurring event patterns, CG/gallery or "
     "scene-replay systems, collectibles, optional content. Name the files/map ids/labels where things live."),
    ("code", "Custom code, plugins & scripts",
     "Every plugin/script that changes how the game works: what it does, its important parameters, notetags and plugin "
     "commands the game actually uses, load-order dependencies, and what a mod must be careful with (aliases, "
     "overrides, conflicts). Use PLUGINWEB / WEB for plugins you can't work out from their header."),
    ("tech", "UI, text, saves & technical notes",
     "Resolution, window/message system, fonts, text codes, name boxes, languages; save system and what's saved; "
     "encryption, packaging, version; anything a translator or modder must know so they don't break the game."),
]
DEPTH = {"quick": 3, "thorough": 6, "deep": 10}
SECTION_RX = re.compile(r"<<<SECTION\s*\n(.*?)\n?>>>END", re.S)
BRIEF_RX = re.compile(r"<<<BRIEF\s*\n(.*?)\n?>>>END", re.S)
WRITE_RX = re.compile(r"<<<(FILE|EDIT|PATCH|DELETE|ART|SOUND)\b")


def docs_dir(name):
    d = projects.pdir(name) / "work" / "docs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load(name):
    f = docs_dir(name) / "game_study.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except (OSError, json.JSONDecodeError):
        return None


def fingerprint(name):
    a = projects.pdir(name) / "analysis.json"
    try:
        d = json.loads(a.read_text())
        return f"{d.get('engine')}:{d.get('files')}:{d.get('bytes')}"
    except (OSError, json.JSONDecodeError):
        return ""


def prompt_block(name):
    s = load(name)
    if s and s.get("partial"):                       # a study in progress: keep using the last finished one
        try:
            s = json.loads((docs_dir(name) / "game_study.prev.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    if not s or not s.get("brief"):
        return ""
    return ("Game study (your own earlier in-depth analysis of this game; the full report with every system and where "
            "it lives is in work/docs/game_study.md, READ it when a task touches a system):\n" + s["brief"][:2500])


# --- facts (no model) -------------------------------------------------------------------------------------------------
def _j(f):
    try:
        return json.loads(Path(f).read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return None


def _rng(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return f"{min(vals)}-{max(vals)}" if vals else "-"


NOTETAG_RX = re.compile(r"<([A-Za-z][\w ]{1,40}?)(?:[:\s>])")
CMD = {101: "Show Text", 102: "Show Choices", 103: "Input Number", 104: "Select Item", 111: "Conditional Branch",
       112: "Loop", 117: "Common Event", 121: "Control Switches", 122: "Control Variables", 123: "Self Switch",
       124: "Timer", 125: "Change Gold", 126: "Change Items", 129: "Change Party", 201: "Transfer Player",
       205: "Set Movement Route", 213: "Balloon Icon", 230: "Wait", 231: "Show Picture", 232: "Move Picture",
       235: "Erase Picture", 241: "Play BGM", 250: "Play SE", 261: "Play Movie", 301: "Battle Processing",
       302: "Shop Processing", 303: "Name Input", 311: "Change HP", 313: "Change State", 315: "Change EXP",
       318: "Change Skill", 319: "Change Equipment", 322: "Change Actor Image", 352: "Open Save Screen",
       355: "Script", 356: "Plugin Command (MV)", 357: "Plugin Command (MZ)", 108: "Comment"}


def _walk_cmds(lists, counter, plugin_cmds, scripts):
    for lst in lists:
        for c in lst or []:
            code = c.get("code")
            if code in CMD:
                counter[CMD[code]] += 1
            prm = c.get("parameters") or []
            if code == 356 and prm:
                plugin_cmds[str(prm[0]).split(" ")[0]] += 1
            elif code == 357 and prm:
                plugin_cmds[f"{prm[0]}:{prm[1] if len(prm) > 1 else ''}"] += 1
            elif code in (355, 655) and prm and len(scripts) < 40:
                s = str(prm[0]).strip()
                if s and s not in scripts:
                    scripts.append(s[:160])


def rpgmaker_facts(game):
    data = next((d for d in (game / "www" / "data", game / "data") if d.is_dir()), None)
    if not data:
        return "(no data folder found)"
    out, tags = [], Counter()

    def notes(items):
        for it in items or []:
            if isinstance(it, dict):
                for t in NOTETAG_RX.findall(it.get("note") or ""):
                    tags[t.strip()] += 1
    sysj = _j(data / "System.json") or {}
    actors = [a for a in (_j(data / "Actors.json") or []) if a]
    classes = [c for c in (_j(data / "Classes.json") or []) if c]
    cname = {c["id"]: c.get("name") for c in classes}
    bs = {0: "turn-based", 1: "time progress (active)", 2: "time progress (wait)"}.get(sysj.get("battleSystem"))
    out.append(f"Title: {sysj.get('gameTitle', '?')} | currency: {sysj.get('currencyUnit', '')} | locale: "
               f"{sysj.get('locale', '?')} | side view: {bool(sysj.get('optSideView'))}"
               + (f" | battle system: {bs}" if bs else "") + f" | start map: {sysj.get('startMapId')}")
    party = [next((a.get("name") for a in actors if a.get("id") == i), str(i)) for i in sysj.get("partyMembers") or []]
    out.append("Starting party: " + ", ".join(party))
    for k in ("elements", "skillTypes", "weaponTypes", "armorTypes", "equipTypes"):
        v = [x for x in sysj.get(k) or [] if x]
        if v:
            out.append(f"{k}: " + ", ".join(v))
    sw = [f"{i}:{n}" for i, n in enumerate(sysj.get("switches") or []) if n]
    va = [f"{i}:{n}" for i, n in enumerate(sysj.get("variables") or []) if n]
    out.append(f"Named switches ({len(sw)}): " + ", ".join(sw[:150]))
    out.append(f"Named variables ({len(va)}): " + ", ".join(va[:150]))
    out.append(f"\nActors ({len(actors)}):")
    for a in actors[:40]:
        out.append(f"  {a['id']}: {a.get('name')} {('(' + a['nickname'] + ')') if a.get('nickname') else ''} class "
                   f"{cname.get(a.get('classId'), a.get('classId'))}, Lv {a.get('initialLevel')}-{a.get('maxLevel')}"
                   + (f" | {a.get('profile', '')[:120]!r}" if a.get("profile") else ""))
    notes(actors)
    out.append(f"\nClasses ({len(classes)}): " + "; ".join(
        f"{c['id']}:{c.get('name')} (learns {len(c.get('learnings') or [])} skills)" for c in classes[:30]))
    notes(classes)
    skills = [s for s in (_j(data / "Skills.json") or []) if s and s.get("name")]
    formulas = Counter((s.get("damage") or {}).get("formula", "") for s in skills if (s.get("damage") or {}).get("type"))
    out.append(f"\nSkills ({len(skills)}): " + ", ".join(s["name"] for s in skills[:60]))
    out.append("Most used damage formulas: " + " | ".join(f"{f} (x{n})" for f, n in formulas.most_common(12)))
    notes(skills)
    for fn, label in (("Items.json", "Items"), ("Weapons.json", "Weapons"), ("Armors.json", "Armors")):
        its = [i for i in (_j(data / fn) or []) if i and i.get("name")]
        keys = sum(1 for i in its if i.get("itypeId") == 2)
        out.append(f"{label} ({len(its)}, price {_rng([i.get('price') for i in its])}"
                   + (f", {keys} key items" if keys else "") + "): " + ", ".join(i["name"] for i in its[:40]))
        notes(its)
    enemies = [e for e in (_j(data / "Enemies.json") or []) if e and e.get("name")]
    out.append(f"Enemies ({len(enemies)}, EXP {_rng([e.get('exp') for e in enemies])}, gold "
               f"{_rng([e.get('gold') for e in enemies])}, max HP {_rng([(e.get('params') or [0])[0] for e in enemies])}): "
               + ", ".join(e["name"] for e in enemies[:50]))
    notes(enemies)
    troops = [t for t in (_j(data / "Troops.json") or []) if t]
    cnt, pcmds, scripts = Counter(), Counter(), []
    _walk_cmds([pg.get("list") for t in troops for pg in t.get("pages") or []], cnt, pcmds, scripts)
    out.append(f"Troops: {len(troops)} ({sum(1 for t in troops if any(len(pg.get('list') or []) > 1 for pg in t.get('pages') or []))} "
               "with battle events)")
    states = [s for s in (_j(data / "States.json") or []) if s and s.get("name")]
    out.append(f"States ({len(states)}): " + ", ".join(s["name"] for s in states[:50]))
    notes(states)
    ces = [c for c in (_j(data / "CommonEvents.json") or []) if c and (c.get("name") or c.get("list"))]
    trig = {0: "", 1: " [autorun", 2: " [parallel"}
    out.append(f"\nCommon events ({len(ces)}): " + "; ".join(
        f"{c['id']}:{c.get('name') or '(unnamed)'}{trig.get(c.get('trigger'), '')}"
        + (f" sw{c.get('switchId')}]" if c.get('trigger') else "") + f" ({len(c.get('list') or [])} cmds)"
        for c in ces[:120]))
    _walk_cmds([c.get("list") for c in ces], cnt, pcmds, scripts)
    infos = [m for m in (_j(data / "MapInfos.json") or []) if m]
    per_map = []
    for m in infos:
        mj = _j(data / f"Map{m['id']:03d}.json") or {}
        evs = [e for e in mj.get("events") or [] if e]
        before = sum(cnt.values())
        _walk_cmds([pg.get("list") for e in evs for pg in e.get("pages") or []], cnt, pcmds, scripts)
        per_map.append((m["id"], m.get("name"), m.get("parentId"), len(evs), sum(cnt.values()) - before,
                        len(mj.get("encounterList") or []), mj.get("width"), mj.get("height")))
    out.append(f"\nMaps ({len(infos)}): id:name(parent) events/commands [encounters] size")
    out += [f"  {i}:{n}({p}) {e}ev/{c}cmd" + (f" [{enc} enc]" if enc else "") + f" {w}x{h}"
            for i, n, p, e, c, enc, w, h in per_map[:250]]
    out.append("\nEvent commands used (all maps, common events, troops): " + ", ".join(
        f"{k} {v}" for k, v in cnt.most_common()))
    if pcmds:
        out.append("Plugin commands used: " + ", ".join(f"{k} x{v}" for k, v in pcmds.most_common(40)))
    if scripts:
        out.append("Script calls (sample): " + " | ".join(scripts[:25]))
    if tags:
        out.append("Notetags used in the database: " + ", ".join(f"<{k}> x{v}" for k, v in tags.most_common(50)))
    return "\n".join(out)


def plugin_facts(name):
    try:
        from . import rpgm_plugins
        pls = rpgm_plugins.scan(name)
    except Exception as e:  # noqa: BLE001
        return f"(plugins not read: {e})"
    rows = []
    for pl in pls:
        h = pl.get("header") or {}
        rows.append(f"  {'ON ' if pl.get('on') else 'off'} {pl['name']}" + (f" - {h.get('desc', '')[:100]}" if h.get('desc') else "")
                    + (f" ({h.get('author')})" if h.get("author") else ""))
    return f"Plugins in load order ({len(pls)}):\n" + "\n".join(rows[:200])


def renpy_facts(game):
    rpy = [f for f in game.rglob("*.rpy") if f.is_file()]
    if not rpy:
        n = sum(1 for _ in game.rglob("*.rpyc"))
        return f"No .rpy source files ({n} compiled .rpyc): read what the studio extracted, and the rpa/rpyc notes."
    labels, screens, defines, menus, calls, images = [], [], [], 0, Counter(), 0
    for f in rpy[:400]:
        try:
            t = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(f.relative_to(game))
        labels += [f"{m}@{rel}" for m in re.findall(r"^\s*label\s+([\w.]+)", t, re.M)]
        screens += re.findall(r"^\s*screen\s+(\w+)", t, re.M)
        defines += re.findall(r"^\s*(?:define|default)\s+([\w.]+)", t, re.M)
        menus += len(re.findall(r"^\s*menu\s*(?:\w+\s*)?:", t, re.M))
        images += len(re.findall(r"^\s*image\s+", t, re.M))
        for c in re.findall(r"renpy\.(\w+)\(", t):
            calls[c] += 1
    return (f"Ren'Py: {len(rpy)} .rpy files, {len(labels)} labels, {menus} menus, {images} image statements\n"
            f"Labels: {', '.join(labels[:200])}\nScreens: {', '.join(sorted(set(screens))[:120])}\n"
            f"define/default: {', '.join(defines[:200])}\nrenpy.* calls: "
            + ", ".join(f"{k} x{v}" for k, v in calls.most_common(30)))


def facts(name, log=print):
    p = projects.pdir(name)
    game = p / "game"
    s = projects.settings(name)
    eng = s.get("engine") or "?"
    parts = [f"Engine: {eng}"]
    try:
        a = json.loads((p / "analysis.json").read_text())
        parts.append(f"Files: {a.get('files')} ({(a.get('bytes') or 0) // 1048576} MB); text entries: {a.get('text_entries')}; "
                     f"code files: {a.get('code_files')}; art files: {a.get('art_files')}; folders: "
                     + ", ".join(a.get("folders") or []))
        parts.append("Biggest file types: " + ", ".join(f"{t['ext']} x{t['count']}" for t in a.get("top_types", [])[:10]))
    except (OSError, json.JSONDecodeError):
        pass
    try:
        if eng == "rpgmaker":
            parts += [rpgmaker_facts(game), plugin_facts(name)]
        elif eng == "renpy":
            parts.append(renpy_facts(game))
        elif eng == "pgmmv":
            from . import pgmmv
            parts.append(pgmmv.summary_block(p))
            parts.append("Readable views: work/pgmmv/views/overview.txt, texts.txt, objects/, scenes/, scripts.js")
    except Exception as e:  # noqa: BLE001
        parts.append(f"(engine data not fully read: {e})")
    try:
        tree = projects.tree(name, "game", depth=3, limit=250)
        parts.append("\nFile tree (game/, 3 levels):\n" + "\n".join(x["path"] + ("/" if x["dir"] else "") for x in tree))
    except Exception:  # noqa: BLE001
        pass
    txt = "\n".join(parts)
    (docs_dir(name) / "game_facts.md").write_text(txt, encoding="utf-8")
    log(f"Pulled the game's facts from its data ({len(txt) // 1000}k characters): work/docs/game_facts.md")
    return txt


# --- the study (Qwen) -----------------------------------------------------------------------------------------------
STUDY_RULES = """GAME STUDY MODE. You are studying this game in depth so that every later translation and mod is built on
a real understanding of how it works. In this task you change NOTHING: no FILE/EDIT/PATCH/DELETE/ART/SOUND blocks.
Use the read-only tools (READ, SEARCH, LIST, DOCS, WEB, FETCH, PLUGINWEB) as much as you need: open the actual data,
scripts, plugin code and events instead of guessing. If something can't be worked out from the files (what a plugin
does, what the game is about, how a known system is meant to work), research it on the web. Be concrete: name files,
JSON pointers, map/common event ids, labels, plugin names, switches/variables, formulas. Say clearly when something is
inferred rather than seen, and list what is still unknown."""


def _wait_model(log, cancel=None, wait_s=1800, sleep=time.sleep):
    from . import llm
    t0, told = time.time(), False
    while True:
        h = llm.health()
        if h.get("ok") and h.get("models"):
            return
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        if time.time() - t0 > wait_s:
            raise RuntimeError("Qwen didn't come up within 30 min; click Study the game once it's loaded")
        if not told:
            log("Waiting for Qwen to finish loading before the study starts ...")
            told = True
        sleep(15)


OUT_TOKENS = 8192


def _ctx():
    import os
    try:
        return int(os.environ.get("MODSTUDIO_CTX") or 131072)
    except ValueError:
        return 131072


def _fit_call(chat, sysmsg, hist, log, title):
    """Send the area's conversation trimmed to what fits (system prompt + history + reply <= the context); if the
    server still says it's too long (the estimate is rough), trim harder and try again."""
    from . import coder, llm
    room = _ctx() - OUT_TOKENS - llm.est_tokens(sysmsg) - 2000
    for shrink in (1.0, 0.6, 0.35):
        budget = max(4000, int(room * shrink))
        try:
            return chat([{"role": "system", "content": sysmsg}] + coder._trim(hist, budget), think=True,
                        max_tokens=OUT_TOKENS, temperature=0.3)
        except RuntimeError as e:
            if not llm.is_context_error(e) or shrink == 0.35:
                raise
            log(f"  {title}: the request was too long for Qwen's context; trimming older tool output and retrying")


def _cap_tokens(text, tokens):
    from . import llm
    t = llm.est_tokens(text)
    if t <= tokens:
        return text
    return text[:max(1000, int(len(text) * tokens / t) - 100)] + "\n...(cut to fit; READ work/docs/game_facts.md for the rest)"


def investigate(name, key, title, focus, fact_text, rounds, log=print, cancel=None, chat=None, tools=None):
    """One area: Qwen digs with tools for up to `rounds` rounds, then writes the section. -> markdown"""
    from . import coder, llm
    chat = chat or llm.chat
    tools = tools or coder.run_tools
    sysmsg = coder.system_prompt(name, f"game study {title} {focus}") + "\n\n" + STUDY_RULES
    task = (f"AREA: {title}\nWhat to find out: {focus}\n\nFacts pulled from the game's data (READ "
            f"work/docs/game_facts.md for all of them):\n{_cap_tokens(fact_text, 12000)}\n\n"
            "Investigate with tools first (several per reply is fine). When you understand this area, write it as\n"
            "<<<SECTION\n## " + title + "\n...markdown: how it works, where it lives (files/ids/pointers), numbers, "
            "examples, what a mod or translation must watch out for, open questions...\n>>>END")
    hist = [{"role": "user", "content": task}]
    used = 0
    for rnd in range(rounds + 1):
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        last = rnd == rounds
        if last:
            hist.append({"role": "user", "content": "Time's up for research: write the <<<SECTION for this area now "
                                                    "from what you found (mark open questions)."})
        reply = _fit_call(chat, sysmsg, hist, log, title)
        hist.append({"role": "assistant", "content": reply})
        m = SECTION_RX.search(reply)
        if m:
            log(f"  {title}: done after {rnd + 1} round(s), {used} tool call(s)")
            return m.group(1).strip()
        if last:
            break
        blob, calls, _imgs = tools(name, WRITE_RX.sub("<<<IGNORED", reply))
        if blob:
            used += len(calls)
            log(f"  {title}: round {rnd + 1}: " + ", ".join(str(c)[:70] for c in calls[:4])
                + (" ..." if len(calls) > 4 else ""))
            hist.append({"role": "user", "content": blob + "\n\nContinue investigating, or write the <<<SECTION when "
                                                           "you know enough."})
        else:
            hist.append({"role": "user", "content": "No tool call found. Use the tools to look at the actual files, or "
                                                    "write the <<<SECTION if you're done."})
    text = SECTION_RX.sub("", reply).strip()
    log(f"  {title}: written without the SECTION wrapper")
    return f"## {title}\n" + text[:20000]


def study(name, log=print, cancel=None, depth="thorough", chat=None, tools=None, areas=None, wait=True):
    from . import llm
    chat = chat or llm.chat
    if wait:
        _wait_model(log, cancel)
    d = docs_dir(name)
    if (d / "game_study.json").exists() and not (load(name) or {}).get("partial"):
        for ext in ("json", "md"):                    # keep the last finished study until this one is done
            if (d / f"game_study.{ext}").exists():
                (d / f"game_study.prev.{ext}").write_bytes((d / f"game_study.{ext}").read_bytes())
        log("Your previous study is kept as work/docs/game_study.prev.md until this one finishes.")
    rounds = DEPTH.get(depth, DEPTH["thorough"])
    t0 = time.time()
    log(f"Studying the game ({depth}: up to {rounds} research rounds per area, {len(AREAS)} areas). This runs in the "
        "background; you can keep working.")
    fact_text = facts(name, log)
    secs, done_keys = {}, []
    for key, title, focus in AREAS:
        if areas and key not in areas:
            continue
        log(f"Area: {title}")
        try:
            secs[key] = investigate(name, key, title, focus, fact_text, rounds, log, cancel, chat, tools)
            done_keys.append(key)
        except Exception as e:  # noqa: BLE001
            if "cancelled" in str(e) or (cancel is not None and cancel.is_set()):
                raise
            log(f"  {title}: failed ({str(e)[:160]}); continuing with the next area")
            secs[key] = f"## {title}\n(not studied: {str(e)[:200]})"
        _save(name, secs, "", depth, t0, partial=True)
    log("Writing the summary and modding guide ...")
    body = "\n\n".join(secs.values())
    syn = chat([{"role": "system", "content": STUDY_RULES},
                {"role": "user", "content":
                 "Here is your study of the game, area by area:\n\n" + _cap_tokens(body, _ctx() - OUT_TOKENS - 6000)
                 + "\n\nWrite:\n"
                 "1) <<<SECTION\n## Summary & modding guide\n...a tight overview of the game, then a table "
                 "'to change X, edit Y' for the main systems, then the biggest risks for mods/translations...\n>>>END\n"
                 "2) <<<BRIEF\n...at most 1800 characters: what the game is and the systems/files/conventions you'd "
                 "want to remember before ANY change (it goes into your instructions every turn)...\n>>>END"}],
               think=True, max_tokens=8192, temperature=0.3)
    m = SECTION_RX.search(syn)
    summary = m.group(1).strip() if m else ""
    b = BRIEF_RX.search(syn)
    brief = (b.group(1).strip() if b else summary[:1800])[:2500]
    out = _save(name, dict([("summary", summary)] + list(secs.items())) if summary else secs, brief, depth, t0)
    _index(name, out["sections"])
    log(f"Game study done in {int(time.time() - t0) // 60} min: work/docs/game_study.md (Qwen now reads its brief "
        "every turn)")
    return f"{len(done_keys)} areas studied"


def _index(name, secs):
    """Put each section into the project's DOCS search (RPG Maker / Pixel Game Maker MV projects have one)."""
    try:
        from . import docs
        pdir = projects.pdir(name)
        eng = projects.settings(name).get("engine")
        f = docs._pages_file("pgmmv" if eng == "pgmmv" else "rpgmaker", pdir)
        if not f or not f.exists():
            return False
        pages = [x for x in json.loads(f.read_text(encoding="utf-8")) if not str(x.get("title", "")).startswith("game study:")]
        for k, v in secs.items():
            pages.append({"path": "work/docs/game_study.md", "title": f"game study: {k}", "text": v[:30000]})
        f.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
        docs._cache.pop(str(f), None)
        return True
    except Exception:  # noqa: BLE001
        return False


def _save(name, secs, brief, depth, t0, partial=False):
    d = docs_dir(name)
    out = {"brief": brief, "sections": secs, "depth": depth, "partial": partial, "fingerprint": fingerprint(name),
           "minutes": round((time.time() - t0) / 60, 1), "created": time.strftime("%Y-%m-%d %H:%M")}
    (d / "game_study.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    md = "# Game study\n\n" + (f"**Brief:** {brief}\n\n" if brief else "") + "\n\n".join(secs.values())
    (d / "game_study.md").write_text(md, encoding="utf-8")
    return out


def needed(name):
    """Auto-study after Prepare: when the engine is known and the game is new or changed."""
    s = projects.settings(name)
    if not s.get("engine") or s.get("auto_study") is False:
        return False
    cur = load(name)
    # a finished study is never redone automatically (it can take an hour); if the game changed, the card says so
    # and Study the game redoes it on request
    return not cur or bool(cur.get("partial") and not cur.get("brief"))


def changed_since(name):
    cur = load(name)
    return bool(cur and cur.get("fingerprint") and cur.get("fingerprint") != fingerprint(name))
