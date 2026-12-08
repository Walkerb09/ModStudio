"""Catch runtime bugs before the game is run.

lint(name): an instant scan of the mod's code for the kinds of mistakes that compile fine but crash in game:
  - asset names written as quoted strings ("spr_gameover_11") where the game expects the asset (a number)
  - instance variables an object's Draw/Step reads that the mod sets only in another event, never in Create
    (Draw/Step can run before that other event)
  - global.<name> values the mod reads that nothing ever sets
  - a mod file that's suspiciously shorter than the original it replaces (an unfinished rewrite)
review_message(name): the request for Qwen's review: every change next to the original, plus the scan results.
"""
import difflib
import json
import re
from pathlib import Path

from . import projects

GML_EXT = ".gml"
ASSET_PREFIX = ("spr_", "snd_", "obj_", "rm_", "bg_", "sh_", "fnt_", "seq_", "ts_", "tl_", "path_", "scr_")
STR_RX = re.compile(r'"((?:spr|snd|obj|rm|bg|sh|fnt|seq|ts|tl|path)_[A-Za-z0-9_]+)"')
# a quoted asset name is fine inside these calls (they take names/text), anywhere in their arguments on that line
OK_STR_CONTEXT = re.compile(r"\b(asset_get_index|audio_get_index|room_get_name|sprite_get_name|object_get_name|"
                            r"string\w*|show_debug_message|draw_text\w*|variable_\w+|ds_map_\w+|struct_\w+|"
                            r"show_message|scribble|log)\s*\([^;]*$")
ASSIGN_RX = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*(?:\[[^\]\n]*\])?\s*(?:=(?!=)|\+=|-=|\*=|/=|\+\+|--)")
PLAIN_ASSIGN_RX = re.compile(r"(?<![\w.])[A-Za-z_]\w*\s*(?:\[[^\]\n]*\])?\s*=(?!=)")
GLOBAL_SET_RX = re.compile(r"\bglobal\.([A-Za-z_]\w*)\s*(?:\[[^\]\n]*\])?\s*(?:=(?!=)|\+=|-=|\*=|/=|\+\+|--)")
GLOBAL_ANY_RX = re.compile(r"\bglobal\.([A-Za-z_]\w*)")
IDENT_RX = re.compile(r"(?<![\w.\"'])([A-Za-z_]\w*)(?!\s*\()")
VAR_DECL_RX = re.compile(r"\bvar\s+([^;\n]+)")
BUILTIN = set("""x y xstart ystart xprevious yprevious direction speed hspeed vspeed gravity gravity_direction friction
image_index image_speed image_xscale image_yscale image_angle image_alpha image_blend image_number sprite_index
sprite_width sprite_height mask_index depth layer visible solid persistent alarm id object_index path_index
path_position path_speed timeline_index timeline_position bbox_left bbox_right bbox_top bbox_bottom other self all
noone global true false undefined pi room room_width room_height view_camera instance_count argument argument0
argument1 argument2 argument3 argument_count fps current_time delta_time mouse_x mouse_y keyboard_key
keyboard_lastkey score lives health in_sequence drawn_by_sequence if else for while do until repeat switch case
default break continue return exit with var function new delete and or not div mod constructor static""".split())
OBJ_EVENT_RX = re.compile(r"^gml_Object_(.+)_(Create|Step|Draw|Alarm|Destroy|Other|Collision|Mouse|KeyPress|"
                          r"Keyboard|KeyRelease|CleanUp|PreCreate|Gesture)_(\w+)$")


def _strip(code):
    """Code without comments and string contents (so names inside text don't count)."""
    code = re.sub(r"/\*.*?\*/", " ", code, flags=re.S)
    code = re.sub(r"//[^\n]*", " ", code)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', code)


def _assets(p):
    names = set()
    sj = p / "work" / "sprites" / "sprites.json"
    if sj.exists():
        try:
            names |= {s["name"] for s in json.loads(sj.read_text(encoding="utf-8"))}
        except (ValueError, KeyError):
            pass
    so = p / "work" / "sounds" / "sounds.json"
    if so.exists():
        try:
            names |= {s["name"] for s in json.loads(so.read_text(encoding="utf-8"))}
        except (ValueError, KeyError):
            pass
    for d in (p / "mod" / "sprites", p / "work" / "sprites"):
        if d.exists():
            names |= {x.name for x in d.iterdir() if x.is_dir()}
    if (p / "mod" / "sounds").exists():
        names |= {x.stem for x in (p / "mod" / "sounds").iterdir()}
    for d in (p / "work" / "code" / "gml", p / "mod" / "gml"):
        if d.exists():
            for f in d.glob("gml_Object_*.gml"):
                m = OBJ_EVENT_RX.match(f.stem)
                if m:
                    names.add(m.group(1))
    return names


def _object_events(d):
    out = {}
    if d.exists():
        for f in d.glob("gml_Object_*.gml"):
            m = OBJ_EVENT_RX.match(f.stem)
            if m:
                out.setdefault(m.group(1), {})[f"{m.group(2)}_{m.group(3)}"] = f
    return out


def _locals(code):
    out = set()
    for decl in VAR_DECL_RX.findall(code):
        for part in decl.split(","):
            n = part.split("=")[0].strip()
            if re.fullmatch(r"[A-Za-z_]\w*", n):
                out.add(n)
    out |= set(re.findall(r"\bfor\s*\(\s*var\s+([A-Za-z_]\w*)", code))
    return out


def _ack_file(name):
    return projects.pdir(name) / "work" / "lint_ok.json"


def _fhash(name, fname):
    import hashlib
    p = projects.pdir(name)
    f = p / "mod" / "gml" / fname
    if not f.exists() and "/" in fname:
        f = p / fname                                  # RPG Maker findings name a project path (mod/files/...)
    return hashlib.sha1(f.read_bytes()).hexdigest()[:16] if f.exists() and f.is_file() else ""


def _key(i):
    return f"{i['file']}|{i['kind']}|{i['msg']}"


def acked(name):
    try:
        return json.loads(_ack_file(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ack(name, findings, reason, by="Qwen"):
    """Mark findings as checked and safe; they stay quiet until their file changes."""
    data = acked(name)
    for i in findings:
        data[_key(i)] = {"hash": _fhash(name, i["file"]), "reason": reason[:300], "by": by}
    f = _ack_file(name)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def lint(name, include_acked=False):
    """-> list of {"file", "kind", "msg"} still needing attention (findings marked safe for the file's current
    content are left out unless include_acked)."""
    issues = _lint(name)
    if include_acked:
        return issues
    ok = acked(name)
    return [i for i in issues if not (_key(i) in ok and ok[_key(i)]["hash"] == _fhash(name, i["file"]))]


def _lint(name):
    p = projects.pdir(name)
    if projects.settings(name).get("engine") == "rpgmaker":
        return _lint_rpgm(name)
    if projects.settings(name).get("engine") == "pgmmv":
        from . import pgmmv
        try:
            rel = pgmmv.project_rel(p / "game") or "data/project.json"
            return [{"file": rel, "kind": "pgmmv", "msg": m} for m in pgmmv.lint(p)]
        except Exception as e:  # noqa: BLE001
            return [{"file": "project.json", "kind": "pgmmv", "msg": f"couldn't scan: {e}"}]
    mod_dir, orig_dir = p / "mod" / "gml", p / "work" / "code" / "gml"
    issues = []
    if not mod_dir.exists():
        return issues
    assets = _assets(p)
    mod_files = sorted(mod_dir.glob("*" + GML_EXT))
    all_code = {}
    for d in (orig_dir, mod_dir):
        if d.exists():
            for f in d.glob("*" + GML_EXT):
                all_code[f.name] = f.read_text(encoding="utf-8", errors="replace")   # mod overrides original

    # 1) asset names as quoted strings
    for f in mod_files:
        raw = f.read_text(encoding="utf-8", errors="replace")
        orig = orig_dir / f.name
        orig_raw = orig.read_text(encoding="utf-8", errors="replace") if orig.exists() else ""
        for m in STR_RX.finditer(raw):
            nm = m.group(1)
            before = raw[raw.rfind("\n", 0, m.start()) + 1:m.start()]          # this line, up to the string
            if OK_STR_CONTEXT.search(before) or f'"{nm}"' in orig_raw:
                continue
            if nm in assets or nm.startswith(ASSET_PREFIX):
                line = raw.count("\n", 0, m.start()) + 1
                issues.append({"file": f.name, "kind": "asset as text",
                               "msg": f'line {line}: "{nm}" is a quoted string. If the game uses it as a sprite/sound/'
                                      f"object, write {nm} (no quotes) or asset_get_index(\"{nm}\"); a string where the "
                                      "game expects an asset crashes (e.g. 'unable to convert string to int64')."})
        # 4) suspiciously short rewrite
        if orig_raw and len(raw) < 0.6 * len(orig_raw) and len(orig_raw) > 2000:
            issues.append({"file": f.name, "kind": "much shorter",
                           "msg": f"the mod's version is {len(raw)} chars, the original {len(orig_raw)}: if this was "
                                  "meant to be the whole file, part of it is missing (everything after it won't run)."})

    # 2) instance variables read in Draw/Step but only set outside Create
    mod_objs, orig_objs = _object_events(mod_dir), _object_events(orig_dir)
    for obj, evs in mod_objs.items():
        events = dict(orig_objs.get(obj, {}))
        events.update(evs)
        code = {ev: _strip(f.read_text(encoding="utf-8", errors="replace")) for ev, f in events.items()}
        orig_text = " ".join(_strip(f.read_text(encoding="utf-8", errors="replace"))
                             for f in orig_objs.get(obj, {}).values())
        create_sets = set(ASSIGN_RX.findall(code.get("Create_0", "")))
        sets_elsewhere = {}                      # var -> (event, set unconditionally at the top level?)
        for ev, c in code.items():
            if ev != "Create_0":
                loc = _locals(c)
                for m in ASSIGN_RX.finditer(c):
                    v = m.group(1)
                    if v in loc:
                        continue
                    top = c[:m.start()].count("{") - c[:m.start()].count("}") <= 0
                    prev = sets_elsewhere.get(v)
                    if prev is None or (prev[0] == ev and top and not prev[1]):
                        sets_elsewhere[v] = (ev, top)
        for ev in [e for e in evs if e.startswith(("Draw", "Step"))]:
            c = code[ev]
            loc = _locals(c)
            reads_code = PLAIN_ASSIGN_RX.sub(" ", c)          # setting a value isn't using it
            reads = set(IDENT_RX.findall(reads_code)) - loc - BUILTIN
            for v in sorted(reads):
                if v in create_sets or v not in sets_elsewhere or re.search(r"\b" + re.escape(v) + r"\b", orig_text):
                    continue
                setter, top = sets_elsewhere[v]
                if top and (setter == ev or (setter.startswith("Step") and ev.startswith("Draw"))):
                    continue                                   # set every frame before this runs: safe
                issues.append({"file": f"gml_Object_{obj}_{ev}.gml", "kind": "not set in Create",
                               "msg": f"{v} is used here but only set in {setter}{'' if top else ' (only under a condition)'}, never in {obj}'s Create: "
                                      f"if {ev.split('_')[0]} runs first it's undefined. Set it in Create."})

    # 3) globals read but never set
    stripped_all = {k: _strip(v) for k, v in all_code.items()}
    set_globals = set()
    for c in stripped_all.values():
        set_globals |= set(GLOBAL_SET_RX.findall(c))
    for f in mod_files:
        c = stripped_all.get(f.name, "")
        for g in sorted(set(GLOBAL_ANY_RX.findall(c)) - set_globals):
            issues.append({"file": f.name, "kind": "global never set",
                           "msg": f"global.{g} is read but nothing ever sets it (undefined at run time)."})
    # 5) functions that don't exist (not in the manual, not defined by the game or the mod): guessed names crash
    issues += _unknown_functions(name, p, mod_files, all_code)
    # 6) GML features this game's GameMaker version doesn't have
    issues += _version_features(p, mod_files)
    # 7) asset names that don't exist (passed to functions that take a sprite, sound or object)
    issues += _missing_assets(p, mod_files, all_code)
    return issues[:60]


CALL_RX = re.compile(r"(?<![\w.$])([A-Za-z_]\w*)\s*\(")
DEF_RX = re.compile(r"\bfunction\s+([A-Za-z_]\w*)|\b([A-Za-z_]\w*)\s*=\s*function\b")
KEYWORDS = set("if while for with switch return repeat until do function new case exit break continue not and or "
               "xor div mod var globalvar else then try catch finally throw delete static default enum begin end "
               "constructor".split())


def _manual_functions():
    try:
        from . import docs
        if not docs.available("gamemaker"):
            return None
        pages = docs._load("gamemaker")[0]
        names = {p["title"].strip().rstrip("()").strip() for p in pages
                 if re.fullmatch(r"[A-Za-z_]\w*(\(\))?", p["title"].strip())}
        for p in pages:                    # functions documented on shared pages, and in code examples
            names |= set(CALL_RX.findall(p["text"]))
        return names
    except Exception:  # noqa: BLE001
        return None


def _unknown_functions(name, p, mod_files, all_code):
    manual = _manual_functions()
    if not manual:
        return []                     # without the manual we can't tell built-ins from guesses
    known = set(manual) | KEYWORDS
    for fname, c in all_code.items():
        c2 = _strip(c)
        for a, b in DEF_RX.findall(c2):
            known.add(a or b)
        if fname.startswith("gml_Script_"):
            known.add(fname[len("gml_Script_"):-len(GML_EXT)])
    orig_dir = p / "work" / "code" / "gml"
    if orig_dir.exists():                                    # anything the original game calls exists
        for f in orig_dir.glob("*" + GML_EXT):
            known |= set(CALL_RX.findall(_strip(f.read_text(encoding="utf-8", errors="replace"))))
    known |= set(_assets(p))                                 # e.g. script assets called by name
    out = []
    for f in mod_files:
        c = _strip(f.read_text(encoding="utf-8", errors="replace"))
        for fn in sorted(set(CALL_RX.findall(c)) - known):
            out.append({"file": f.name, "kind": "unknown function",
                        "msg": f"{fn}() isn't in the GameMaker manual and the game doesn't define it: a guessed name "
                               f"crashes when it runs. Look it up (<<<DOCS {fn}>>>) and use the real function, or "
                               "define it."})
    return out


ASSET_ARGS = {"sound_exists": 0, "audio_play_sound": 0, "audio_stop_sound": 0, "audio_is_playing": 0,
              "audio_sound_gain": 0, "sprite_exists": 0, "draw_sprite": 0, "draw_sprite_ext": 0,
              "draw_sprite_stretched": 0, "draw_sprite_part": 0, "sprite_get_width": 0, "sprite_get_height": 0,
              "sprite_get_number": 0, "object_exists": 0, "instance_exists": 0, "instance_number": 0,
              "instance_find": 0, "instance_create_depth": 3, "instance_create_layer": 3, "instance_create": 2}
ASSIGN_RX = re.compile(r"\b([A-Za-z_]\w*)\s*(?:=(?!=)|\+=|-=|\*=|/=)|\bvar\s+([A-Za-z_]\w*)|"
                       r"\bfunction\s*[A-Za-z_]*\s*\(([^)]*)\)|\.\s*([A-Za-z_]\w*)\s*=(?!=)|\b([A-Za-z_]\w*)\s*:")
BUILTIN_VALUES = set("self other noone all global undefined true false pi id object_index sprite_index mask_index "
                     "image_index room argument0 argument1 argument2 argument3 argument".split())


def _call_args(code, start):
    """Arguments of the call whose '(' is at code[start] (top-level commas only)."""
    depth, cur, args = 0, "", []
    for ch in code[start:]:
        if ch in "([{":
            depth += 1
            if depth == 1:
                continue
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(cur.strip())
                return args
        elif ch == "," and depth == 1:
            args.append(cur.strip())
            cur = ""
            continue
        if depth >= 1:
            cur += ch
    return args


def _missing_assets(p, mod_files, all_code):
    assets = set(_assets(p))
    known = set(assets) | BUILTIN_VALUES | KEYWORDS
    for c in all_code.values():
        c2 = _strip(c)
        for groups in ASSIGN_RX.findall(c2):
            for g in groups:
                for nm in re.findall(r"[A-Za-z_]\w*", g):
                    known.add(nm)
    orig_dir = p / "work" / "code" / "gml"
    if orig_dir.exists():
        for f in orig_dir.glob("*" + GML_EXT):
            for groups in ASSIGN_RX.findall(_strip(f.read_text(encoding="utf-8", errors="replace"))):
                for g in groups:
                    for nm in re.findall(r"[A-Za-z_]\w*", g):
                        known.add(nm)
            if f.name.startswith("gml_Script_") or f.name.startswith("gml_GlobalScript_"):
                known.add(f.stem.split("_", 2)[-1])
    out = []
    for f in mod_files:
        c = _strip(f.read_text(encoding="utf-8", errors="replace"))
        for m in re.finditer(r"\b(" + "|".join(ASSET_ARGS) + r")\s*\(", c):
            args = _call_args(c, m.end() - 1)
            i = ASSET_ARGS[m.group(1)]
            if i < len(args) and re.fullmatch(r"[A-Za-z_]\w*", args[i] or "") and args[i] not in known \
                    and not args[i].startswith(("c_", "fa_", "vk_", "ev_", "bm_", "audio_", "layer_")):
                line = c.count("\n", 0, m.start()) + 1
                out.append({"file": f.name, "kind": "missing asset",
                            "msg": f"line {line}: {m.group(1)}({args[i]}...) uses {args[i]}, but no sprite, sound or "
                                   f"object called {args[i]} exists in the game or the mod, and no code sets a "
                                   "variable with that name: it crashes ('not set before reading it'). Use the real "
                                   "asset name, add the asset (GameMaker sounds: SOUND target sound:NAME), or look "
                                   "it up with asset_get_index(\"name\") and check for -1."})
    return out


NEW_GML = [
    (re.compile(r"\bfunction\s+[A-Za-z_]\w*\s*\(|=\s*function\s*\("), "function declarations / methods"),
    (re.compile(r"\bnew\s+[A-Za-z_]\w*\s*\("), "constructors (new)"),
    (re.compile(r"(?:=|\(|,|return)\s*\{\s*[A-Za-z_]\w*\s*:"), "struct literals { name: value }"),
    (re.compile(r"\btry\s*\{"), "try/catch"),
    (re.compile(r"\bvariable_struct_\w+\s*\(|\bstruct_\w+\s*\(|\bis_struct\s*\(|\bis_method\s*\("),
     "struct functions"),
    (re.compile(r"\bstatic\s+[A-Za-z_]"), "static variables"),
]


def _version_features(p, mod_files):
    try:
        from . import docs
        v = docs.gm_version(p)
    except Exception:  # noqa: BLE001
        v = None
    if not v or v.get("gms23"):
        return []
    out = []
    label = f"{v.get('major')}.{v.get('minor')}"
    for f in mod_files:
        c = _strip(f.read_text(encoding="utf-8", errors="replace"))
        for rx, what in NEW_GML:
            m = rx.search(c)
            if m:
                line = c.count("\n", 0, m.start()) + 1
                out.append({"file": f.name, "kind": "newer GML",
                            "msg": f"line {line}: uses {what}, which only exists from GameMaker 2.3, but this game "
                                   f"is GameMaker {label}: it crashes in game. Rewrite it with ds_map/ds_list/arrays "
                                   "and plain scripts."})
    return out


def _diff(a, b, path, limit=7000):
    d = "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), "original/" + path, "mod/" + path, n=3))
    return d if len(d) <= limit else d[:limit] + "\n... (diff cut)"


def changes(name, total_limit=60_000):
    """Every change the mod makes, as diffs against the originals (new files in full, cut if long)."""
    p = projects.pdir(name)
    out, total = [], 0
    pairs = []
    if (p / "mod" / "gml").exists():
        pairs += [(f, p / "work" / "code" / "gml" / f.name, "mod/gml/" + f.name)
                  for f in sorted((p / "mod" / "gml").glob("*.gml"))]
    mf = p / "mod" / "files"
    if mf.exists():
        for f in sorted(mf.rglob("*")):
            if f.is_file() and f.suffix.lower() in (".js", ".rpy", ".py", ".txt", ".json", ".cs", ".lua", ".ini"):
                rel = str(f.relative_to(mf))
                pairs.append((f, p / "game" / rel, "mod/files/" + rel))
    for f, o, label in pairs:
        if total >= total_limit:
            out.append(f"(more changed files not shown: {label} ...)")
            break
        new = f.read_text(encoding="utf-8", errors="replace")
        if o.exists():
            block = _diff(o.read_text(encoding="utf-8", errors="replace"), new, label)
            block = block or f"(no changes in {label})"
        else:
            block = f"NEW FILE {label}:\n" + (new if len(new) <= 7000 else new[:7000] + "\n... (cut)")
        out.append(block)
        total += len(block)
    pd = p / "mod" / "patches"
    if pd.exists():
        for f in sorted(pd.rglob("*.json")):
            out.append(f"JSON PATCH for {f.relative_to(pd).with_suffix('')}:\n" + f.read_text(encoding="utf-8")[:3000])
    return out


REVIEW_RULES_RPGM = """REVIEW FOR CRASHES (RPG Maker MV/MZ). The user tests the game by hand, so every crash costs them a lot
of time. Before they run it, go through everything the mod changed (diffs below) and find what would break AT RUN
TIME. Check, for each change:
- plugins: every new plugin is registered in js/plugins.js, ON, and BELOW every plugin it changes or relies on. Engine
  functions are ALIASED (const _old = X.prototype.f; X.prototype.f = function(...a) { _old.apply(this, a); ... }),
  never replaced, so the engine and other plugins keep running. Check with DOCS which plugins already alias the same
  function and what they expect.
- MV vs MZ: only APIs that exist in THIS engine (DOCS the function name: if it isn't in this game's code, it doesn't
  exist here). Plugin commands: MZ registerCommand, MV Game_Interpreter.prototype.pluginCommand.
- data: new database rows have id == array index and every field the engine reads (copy the structure of an
  existing row); notetags use the exact syntax the plugin's help gives; images and sounds referenced exist (encrypted
  games: the studio writes the encrypted copies).
- SAVING and LOADING: new state goes in $gameSystem / $gameParty / $gameVariables / objects that are saved, or is
  rebuilt after a load (DataManager.extractSaveContents); old saves made before the mod must still load (check for
  undefined on the new fields).
- events: switches and variables the mod uses don't collide with ones the game already uses.
Fix every real problem with EDIT or PATCH. Then reply with a short list: what you checked, what you fixed, and
anything the user should test by hand. If you find nothing, say so; don't change working code."""


REVIEW_RULES_PGMMV = """REVIEW FOR CRASHES (Pixel Game Maker MV). The user tests the game by hand, so every crash costs
them a lot of time. Before they run it, go through everything the mod changed (diffs below) and find what would break
AT RUN TIME. Check, for each change:
- plug-ins: each new .js file is ONE expression returning the plug-in object with getInfo, initialize, finalize,
  setParamValue, setInternal, call (and update if used); it has an ENABLED pluginList entry with a new id and the same
  filename style as the game's other plugins; it never pollutes the global scope; every Agtk call exists (DOCS it).
- project.json changes: new items in any list have a NEW unique id and "folder": false and copy every key an existing
  item of the same list has; every textId / fontId / imageId / objectId / sceneId / switch / variable it points to
  exists; JSON pointers in PATCHes point at the right item (READ the views to check).
- scripts inside actions return what that place expects (a commandBehavior value, true/false, or a number) on every
  path, and handle missing instances (Agtk.objectInstances.get can return null).
- texts: translated or new text fits its message window; image fonts have every letter it uses.
- art and sound: images keep the size and grid (horzDivCount x vertDivCount) the animations expect; sounds are .ogg.
- saving and loading: variables and switches the mod adds that must survive a save have toBeSaved true; old saves
  still load.
Fix every real problem with EDIT or PATCH. Then reply with a short list: what you checked, what you fixed, and
anything the user should test by hand. If you find nothing, say so; don't change working code."""


REVIEW_RULES = """REVIEW FOR CRASHES. The user tests the game by hand, so every crash costs them a lot of time. Before they
run it, go through everything the mod changed (diffs below) and find what would break AT RUN TIME (the code already
compiles). Check, for each change:
- every variable, array, struct, map and global it reads is set BEFORE it is read, on every path (new game, LOADING A
  SAVE, room changes, game over, restarting). Create runs before Step/Draw; a loaded save may skip normal setup.
- assets (sprites, sounds, objects, rooms) are used as assets (spr_x, or asset_get_index("spr_x")), not as text, and
  exist; types match what the game's own code passes to the same functions.
- new data has exactly the structure the game's own code builds for the same kind of thing (READ the original
  scripts that create and read it), with every id/key the new code asks for.
- SAVING and LOADING: SEARCH the game's code for how it saves and loads (ini_, file_text_, json_, buffer_, ds_map_
  ...save/load). New state the mod adds must survive saving/loading, or be rebuilt after a load; old saves (made
  before the mod) must still load.
- anything the mod changed in the game's shared systems still works for the scenes that already used them.
Fix every real problem with EDIT. Then reply with a short list: what you checked, what you fixed, and anything the
user should test by hand. If you find nothing, say so; don't change working code."""


def review_message(name):
    issues = lint(name)
    eng = projects.settings(name).get("engine")
    parts = [REVIEW_RULES_RPGM if eng == "rpgmaker" else REVIEW_RULES_PGMMV if eng == "pgmmv" else REVIEW_RULES]
    if issues:
        parts.append("The automatic scan flagged these. Handle each by number: fix it with EDIT, or if you verified "
                     "by READING the code that it's not a problem, mark it safe: <<<SAFE 2: reason>>>\n" +
                     "\n".join(f"{n}. {i['file']}: {i['msg']}" for n, i in enumerate(issues, 1)))
    ch = changes(name)
    parts.append("Everything the mod changes:\n\n" + ("\n\n".join(ch) if ch else "(no changed code files)"))
    return "\n\n".join(parts), issues


# --- RPG Maker MV/MZ ---------------------------------------------------------------------------------------------
MZ_ONLY = re.compile(r"\bPluginManager\.registerCommand\b|\bPluginManager\.callCommand\b|\bSprite_Gauge\b|"
                     r"\bWindow_StatusBase\b|\bColorManager\.|\bEffectManager\b|\bScene_Message\b|\bSprite_Clickable\b")
REPLACE_RX = re.compile(r"^\s*([A-Z][A-Za-z_$]*)\.prototype\.([A-Za-z_$][\w$]*)\s*=\s*function\b", re.M)


def _node():
    import shutil as _sh
    n = _sh.which("node")
    if n:
        return n
    try:                                  # Playwright ships its own Node.js
        import playwright
        cand = Path(playwright.__file__).parent / "driver" / "node"
        return str(cand) if cand.exists() else None
    except Exception:  # noqa: BLE001
        return None


def _engine_functions(p):
    """Class.prototype.method names the engine itself defines (replacing one of these needs an alias)."""
    from . import docs
    root = docs.rpgm_js_root(p / "game")
    names = set()
    if root:
        for f in list(root.glob("rmmz_*.js")) + list(root.glob("rpg_*.js")):
            for m in REPLACE_RX.finditer(f.read_text(encoding="utf-8", errors="replace")):
                names.add(f"{m.group(1)}.prototype.{m.group(2)}")
    return names


def _lint_rpgm(name):
    import subprocess
    from . import docs, rpgm_plugins
    p = projects.pdir(name)
    issues = []
    root = docs.rpgm_js_root(p / "game")
    if not root:
        return issues
    mz = (root / "rmmz_core.js").exists()
    rel_pl = root.relative_to(p / "game") / "plugins"
    mod_pl = p / "mod" / "files" / rel_pl
    files = sorted(mod_pl.glob("*.js")) if mod_pl.exists() else []
    listed = {x.get("name"): x for x in rpgm_plugins.load_list(name) if isinstance(x, dict)}
    engine_fns = _engine_functions(p) if files else set()
    node = _node() if files else None
    for f in files:
        rel = str(f.relative_to(p))
        code = f.read_text(encoding="utf-8", errors="replace")
        if node:
            try:
                r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    msg = (r.stderr or r.stdout).strip().splitlines()
                    where = next((ln for ln in msg if f.name in ln), "")
                    err = next((ln for ln in msg if "Error" in ln), msg[-1] if msg else "syntax error")
                    issues.append({"file": rel, "kind": "syntax error",
                                   "msg": f"{err.strip()} {('(' + where.strip() + ')') if where else ''}: the game "
                                          "stops with an error on start-up. Fix the JavaScript."})
            except Exception:  # noqa: BLE001
                pass
        if f.stem not in listed:
            issues.append({"file": rel, "kind": "not registered",
                           "msg": f"{f.stem}.js isn't in js/plugins.js, so the game never loads it. PATCH js/plugins.js "
                                  "to add {\"name\": \"" + f.stem + "\", \"status\": true, \"description\": ..., "
                                  "\"parameters\": {}} at the right place in the load order."})
        elif not listed[f.stem].get("status"):
            issues.append({"file": rel, "kind": "switched off",
                           "msg": f"{f.stem} is in js/plugins.js but switched OFF (status false): it won't load."})
        if not mz:
            m = MZ_ONLY.search(code)
            if m:
                line = code.count("\n", 0, m.start()) + 1
                issues.append({"file": rel, "kind": "MZ only",
                               "msg": f"line {line}: {m.group(0)} only exists in RPG Maker MZ; this game is MV, so it "
                                      "crashes. MV plugin commands: alias Game_Interpreter.prototype.pluginCommand."})
        stripped = re.sub(r"/\*.*?\*/|//[^\n]*", "", code, flags=re.S)
        for m in REPLACE_RX.finditer(stripped):
            fn = f"{m.group(1)}.prototype.{m.group(2)}"
            if fn not in engine_fns:
                continue
            body = stripped[m.end():m.end() + 3000]
            alias_var = re.search(r"(?:const|let|var)\s+(\w+)\s*=\s*" + re.escape(fn) + r"\s*;", stripped[:m.start()])
            calls_old = alias_var and re.search(re.escape(alias_var.group(1)) + r"\s*\.\s*(call|apply)\s*\(", body)
            if not calls_old:
                line = stripped.count("\n", 0, m.start()) + 1
                issues.append({"file": rel, "kind": "replaces engine function",
                               "msg": f"line {line}: {fn} is replaced without calling the original, so the engine's "
                                      "code AND every plugin that aliased it above this one stop running (a common "
                                      "cause of plugin conflicts). Alias it: const _old = " + fn + "; then "
                                      f"{fn} = function(...args) {{ _old.apply(this, args); ... }}."})
    for pr in rpgm_plugins.load_order_problems(rpgm_plugins.scan(name)):
        if any(n in pr for n in [f.stem for f in files]) or "missing" in pr:
            issues.append({"file": "mod/patches/" + str(rel_pl.parent / "plugins.js") + ".json",
                           "kind": "load order", "msg": pr})
    return issues[:60]
