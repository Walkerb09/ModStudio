"""RPG Maker MV/MZ plugins: what a game has installed, in which order, what each one does and how it's used.

Every plugin documents itself in a header comment (/*: ... */): @plugindesc, @author, @help (its manual),
@param settings, @command plugin commands (MZ) and @base / @orderAfter / @orderBefore load-order rules.
js/plugins.js lists them in load order with ON/OFF and the values the game set. Some commercial plugins (VisuStella
MZ, for example) ship with obfuscated code: Qwen can't read that code, only their documentation.
"""
import json
import re
from pathlib import Path

from . import projects

FAMILIES = [
    (r"^VisuMZ_", "VisuStella MZ", "commercial suite: the code is obfuscated (use its help, notetags and plugin "
                                   "commands, never edit it); VisuMZ_0_CoreEngine must load first"),
    (r"^YEP_", "Yanfly Engine Plugins (MV)", "notetag-driven; YEP_CoreEngine loads first; respects load order "
                                             "tiers in its file names"),
    (r"^(YEP_X_|YEP_X)", "Yanfly extension", "needs its parent YEP plugin above it"),
    (r"^MOG_", "Moghunter", "mostly visual (HUDs, animations, title screens)"),
    (r"^Galv_", "Galv", "small focused plugins; documented in their help text"),
    (r"^SRD_", "SumRndmDde", ""),
    (r"^CGMZ_", "Casper Gaming (CGMZ)", "CGMZ_Core must load first"),
    (r"^NUUN_", "NUUN", "often needs NUUN_Base"),
    (r"^(PluginCommonBase|TRP_|Torigoya_|NRP_|DarkPlasma_|Tkool)", "Japanese community plugin", "help text is "
                                                                                               "often only in Japanese"),
    (r"^(Hime|HIME)_", "Hime Works", ""),
    (r"^(FOSSIL|Fossil)", "FOSSIL (MV plugins on MZ)", "lets MV-era plugins run on MZ; load order matters"),
]
TAGS = ("@param", "@command", "@arg", "@text", "@desc", "@default", "@type", "@help", "@plugindesc", "@author",
        "@target", "@url", "@base", "@orderAfter", "@orderBefore", "@noteParam", "@requiredAssets", "@option",
        "@value", "@min", "@max", "@parent", "@on", "@off", "@dir", "@require", "@struct", "@noteDir",
        "@noteType", "@noteData", "@decimals")


def plugins_file(game):
    for c in (Path(game) / "www" / "js" / "plugins.js", Path(game) / "js" / "plugins.js"):
        if c.exists():
            return c
    return None


def plugin_dir(game):
    f = plugins_file(game)
    return f.parent / "plugins" if f else None


def load_list(project):
    """[{name, status, description, parameters}] in load order, as the MOD sees it (the game's list + mod patches)."""
    p = projects.pdir(project)
    f = plugins_file(p / "game")
    if not f:
        return []
    rel = str(f.relative_to(p / "game"))
    try:
        return projects.current_json(project, rel)
    except Exception:  # noqa: BLE001
        try:
            return projects.load_data(f.read_text(encoding="utf-8-sig"), rel)
        except Exception:  # noqa: BLE001
            return []


def _blocks(code):
    """The header comment blocks: [(lang, lines)]; /*: is the default language, /*:ja Japanese, and so on."""
    out = []
    for m in re.finditer(r"/\*:(\w*)\s*\n(.*?)\*/", code, re.S):
        lines = [re.sub(r"^\s*\*\s?", "", ln) for ln in m.group(2).splitlines()]
        out.append((m.group(1) or "", lines))
    return out


def parse_header(code):
    """-> {target, desc, author, url, help, params: [{name, text, desc, default}], commands: [{name, text, desc,
    args}], base, order_after, order_before, lang}"""
    blocks = _blocks(code)
    if not blocks:
        return {}
    pick = next((b for b in blocks if b[0] in ("", "en")), blocks[0])
    lang, lines = pick
    h = {"lang": lang or "default", "params": [], "commands": [], "base": [], "order_after": [], "order_before": [],
         "help": "", "desc": "", "author": "", "target": "", "url": ""}
    cur, in_help, help_lines = None, False, []
    for ln in lines:
        s = ln.strip()
        m = re.match(r"(@\w+)\s*(.*)$", s)
        if m and m.group(1) in TAGS:
            tag, val = m.group(1), m.group(2).strip()
            in_help = tag == "@help"
            if tag == "@help":
                if val:
                    help_lines.append(val)
            elif tag == "@plugindesc":
                h["desc"] = val
            elif tag == "@author":
                h["author"] = val
            elif tag == "@target":
                h["target"] = val
            elif tag == "@url":
                h["url"] = val
            elif tag == "@base":
                h["base"].append(val)
            elif tag == "@orderAfter":
                h["order_after"].append(val)
            elif tag == "@orderBefore":
                h["order_before"].append(val)
            elif tag == "@param":
                cur = {"name": val, "text": "", "desc": "", "default": ""}
                h["params"].append(cur)
            elif tag == "@command":
                cur = {"name": val, "text": "", "desc": "", "args": []}
                h["commands"].append(cur)
            elif tag == "@arg" and h["commands"]:
                cur = {"name": val, "text": "", "desc": ""}
                h["commands"][-1]["args"].append(cur)
            elif tag in ("@text", "@desc", "@default") and cur is not None:
                cur[tag[1:]] = (cur.get(tag[1:], "") + " " + val).strip()
            continue
        if in_help:
            help_lines.append(ln.rstrip())
    h["help"] = "\n".join(help_lines).strip()
    return h


def obfuscated(code):
    """Commercial obfuscation: very long lines, hex-named variables, or a packer wrapper."""
    if not code:
        return False
    body = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    lines = body.splitlines() or [""]
    longest = max(len(ln) for ln in lines)
    hexnames = len(re.findall(r"\b_0x[0-9a-f]{4,}\b", body))
    return hexnames > 30 or (longest > 4000 and len(body) / max(1, len(lines)) > 400) or \
        "eval(function(p,a,c,k,e," in body


def family(name):
    for rx, fam, note in FAMILIES:
        if re.match(rx, name):
            return fam, note
    return "", ""


def scan(project):
    """Everything about the installed plugins, in load order."""
    p = projects.pdir(project)
    pdir = plugin_dir(p / "game")
    mod_pdir = None
    if pdir:
        mod_pdir = p / "mod" / "files" / pdir.relative_to(p / "game")
    out = []
    for i, entry in enumerate(load_list(project)):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name", "")
        f = None
        for d in (mod_pdir, pdir):
            if d and (d / f"{name}.js").exists():
                f = d / f"{name}.js"
                break
        code = f.read_text(encoding="utf-8", errors="replace") if f else ""
        hdr = parse_header(code) if code else {}
        fam, note = family(name)
        out.append({"order": i + 1, "name": name, "on": bool(entry.get("status")),
                    "description": entry.get("description") or hdr.get("desc", ""),
                    "params": entry.get("parameters") or {}, "file": str(f.relative_to(p)) if f else "",
                    "missing": f is None, "added_by_mod": bool(f and mod_pdir and f.parent == mod_pdir),
                    "obfuscated": obfuscated(code), "family": fam, "family_note": note, "header": hdr,
                    "size": len(code)})
    return out


def load_order_problems(plugins):
    """@base / @orderAfter / @orderBefore rules the current order breaks (a plugin above what it needs)."""
    pos = {pl["name"]: pl["order"] for pl in plugins if pl["on"]}
    probs = []
    for pl in plugins:
        if not pl["on"]:
            continue
        h = pl["header"] or {}
        for need in h.get("base", []):
            if need not in pos:
                probs.append(f"{pl['name']} needs {need} (@base), which isn't installed or is OFF")
            elif pos[need] > pl["order"]:
                probs.append(f"{pl['name']} must load AFTER {need} (@base), but it's above it")
        for after in h.get("order_after", []):
            if after in pos and pos[after] > pl["order"]:
                probs.append(f"{pl['name']} must load after {after} (@orderAfter)")
        for before in h.get("order_before", []):
            if before in pos and pos[before] < pl["order"]:
                probs.append(f"{pl['name']} must load before {before} (@orderBefore)")
        if pl["missing"]:
            probs.append(f"{pl['name']} is listed in plugins.js but its file is missing")
    return probs


def prompt_block(project, limit=70, chars=7000):
    """Qwen's summary of the installed plugins (in its instructions for every RPG Maker task)."""
    pls = scan(project)
    if not pls:
        return ""
    lines, total = [], 0
    for pl in pls[:limit]:
        bits = [f"{pl['order']}. {pl['name']} [{'ON' if pl['on'] else 'off'}]"]
        if pl["description"]:
            bits.append(pl["description"][:110])
        tags = []
        if pl["family"]:
            tags.append(pl["family"])
        if pl["obfuscated"]:
            tags.append("OBFUSCATED: don't read or edit its code")
        if pl["added_by_mod"]:
            tags.append("added by the mod")
        if pl["header"].get("commands"):
            tags.append("commands: " + ", ".join(c["name"] for c in pl["header"]["commands"][:6]))
        if pl["missing"]:
            tags.append("FILE MISSING")
        ln = " — ".join(bits) + (f" ({'; '.join(tags)})" if tags else "")
        if total + len(ln) > chars:
            lines.append(f"... and {len(pls) - len(lines)} more")
            break
        lines.append(ln)
        total += len(ln)
    fams = {}
    for pl in pls:
        if pl["family"] and pl["family_note"]:
            fams[pl["family"]] = pl["family_note"]
    probs = load_order_problems(pls)
    out = ["INSTALLED PLUGINS (load order; later plugins override earlier ones):"] + lines
    if fams:
        out.append("Plugin families here: " + "; ".join(f"{k}: {v}" for k, v in fams.items()) + ".")
    if probs:
        out.append("LOAD-ORDER PROBLEMS right now: " + "; ".join(probs[:8]))
    out.append("Before using or changing what a plugin does, read its manual with DOCS (\"plugin NAME\" gives its "
               "help text, settings and commands). A new plugin you write goes BELOW every plugin it changes or "
               "relies on; check what an engine function is already aliased by (DOCS the function name) so you "
               "alias it too instead of replacing it. For obfuscated plugins, use only their documented notetags, "
               "parameters and plugin commands (WEB-search their online docs if the help text isn't enough).")
    return "\n".join(out)


def manual_text(pl):
    """A plugin's whole manual as one DOCS page."""
    h = pl.get("header") or {}
    parts = [f"Plugin {pl['name']} ({'ON' if pl['on'] else 'off'}, load order {pl['order']})"
             + (f" by {h['author']}" if h.get("author") else "") + (f" — {h['url']}" if h.get("url") else ""),
             pl.get("description") or h.get("desc", "")]
    if pl.get("obfuscated"):
        parts.append("This plugin's code is OBFUSCATED: use only what this manual documents.")
    if h.get("base") or h.get("order_after") or h.get("order_before"):
        parts.append("Load order: " + "; ".join([f"needs {x}" for x in h.get("base", [])] +
                                                [f"after {x}" for x in h.get("order_after", [])] +
                                                [f"before {x}" for x in h.get("order_before", [])]))
    if h.get("help"):
        parts.append("HELP:\n" + h["help"][:20000])
    if h.get("params"):
        vals = pl.get("params") or {}
        parts.append("SETTINGS (@param; value set in this game):\n" + "\n".join(
            f"- {x['name']}" + (f" ({x['text']})" if x.get("text") else "") + (f": {x['desc']}" if x.get("desc") else "")
            + (f" [this game: {str(vals.get(x['name']))[:120]}]" if x["name"] in vals else "") for x in h["params"][:120]))
    if h.get("commands"):
        parts.append("PLUGIN COMMANDS (@command):\n" + "\n".join(
            f"- {c['name']}" + (f" ({c['text']})" if c.get("text") else "") + (f": {c['desc']}" if c.get("desc") else "")
            + ("; args: " + ", ".join(a["name"] for a in c.get("args", [])) if c.get("args") else "")
            for c in h["commands"][:80]))
    return "\n\n".join(p for p in parts if p)
