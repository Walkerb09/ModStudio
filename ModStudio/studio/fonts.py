"""Fonts & Fit: make translated text display properly, mainly Japanese/Chinese games translated to English.

Two halves:
- Text fit (every engine): full-width punctuation -> normal, original line breaks reflowed, optional re-wrap
  at N characters. Engine codes (colors, variables, waits) are never split and count as zero width.
- Font swap (per engine): GameMaker font images rebuilt from a TTF/OTF (with a CJK fallback for anything left
  untranslated); RPG Maker font file swap + word-wrap plugin; Ren'Py font + Western line breaking for the
  translated language; Unity via XUnity.AutoTranslator's font override.

Settings live in project.json under "fonts".
"""
import json
import re
import shutil
import unicodedata
from pathlib import Path

from . import config, protect

FONT_EXT = (".ttf", ".otf", ".ttc")
SYSTEM_DIRS = [Path("/usr/share/fonts")]
LATIN_TARGETS = ("english", "spanish", "french", "german", "italian", "portuguese", "polish", "dutch", "turkish",
                 "indonesian", "vietnamese", "swedish", "norwegian", "danish", "finnish", "czech", "romanian",
                 "hungarian", "tagalog", "filipino", "malay", "latin")
CJK_RX = re.compile(r"[぀-ヿ㐀-䶿一-鿿가-힯ｦ-ﾟ]")

DEFAULTS = {
    "enabled": False,          # swap fonts on export
    "fit": "auto",             # text fit: auto (on for Japanese/Chinese/Korean -> Latin-script), on, off
    "font": "",                # path or library id of the main font
    "fallback": "",            # font for characters the main font lacks (e.g. leftover Japanese)
    "scale": 1.0,              # size multiplier vs the game's original size
    "pixel": "auto",           # auto / on / off: crisp 1-bit glyphs (GameMaker)
    "normalize": True,         # full-width punctuation -> normal (only for Latin-script targets)
    "reflow": True,            # join the original line breaks (they were placed for Japanese/Chinese widths)
    "wrap_chars": 0,           # re-wrap at this many characters (0 = let the engine/plugin wrap)
    "wrap_px": "auto",         # GameMaker: wrap by measured pixel width: auto (the width of the game's own
                               # dialogue lines), a number of pixels, or off
    "wrap_margin": 0.96,       # use this share of that width (a little room for the box's edges)
    "rpgm_wrap": True,         # RPG Maker: install the pixel-accurate word-wrap plugin
    "unity_font": "Arial",     # XUnity OverrideFont (a font installed on the PC that plays the game)
}


def settings(proj_settings):
    s = dict(DEFAULTS)
    s.update(proj_settings.get("fonts") or {})
    try:
        s["scale"] = min(2.0, max(0.5, float(s.get("scale") or 1.0)))   # a multiplier: 0.9 = 10% smaller
    except (TypeError, ValueError):
        s["scale"] = 1.0
    return s


def is_latin_target(target):
    t = (target or "").lower()
    return any(t.startswith(x) for x in LATIN_TARGETS)


def looks_cjk(texts, sample=400):
    texts = [t for t in texts if t][:sample]
    if not texts:
        return False
    hits = sum(1 for t in texts if CJK_RX.search(t))
    return hits / len(texts) > 0.3


# --- font library ------------------------------------------------------------------------
def library(project_dir: Path = None):
    """All usable fonts: bundled (tools/fonts), project uploads (fonts/), and system fonts."""
    seen, out = set(), []
    roots = [("bundled", config.TOOLS / "fonts")]
    if project_dir:
        roots.insert(0, ("uploaded", project_dir / "fonts"))
    roots += [("system", d) for d in SYSTEM_DIRS]
    for kind, root in roots:
        if not root.exists():
            continue
        for f in sorted(root.rglob("*")):
            if f.suffix.lower() in FONT_EXT and f.name not in seen:
                seen.add(f.name)
                out.append({"name": f.stem, "file": f.name, "path": str(f), "kind": kind,
                            "cjk": bool(re.search(r"cjk|jp|sc|tc|kr|zenhei|ipag|gothic|mincho|hei|song", f.stem, re.I)),
                            "pixel": bool(re.search(r"pixel|press ?start|8bit|bit|silkscreen|vt323", f.stem, re.I))})
        if len(out) > 400:
            break
    return out


def resolve_font(value, project_dir=None):
    """Turn a setting (path, file name or stem) into a font path."""
    if not value:
        return None
    p = Path(value)
    if p.is_file():
        return p
    for f in library(project_dir):
        if value in (f["file"], f["name"], f["path"]):
            return Path(f["path"])
    return None


def default_fonts(project_dir=None):
    """Sensible picks when the user hasn't chosen: a clean Latin sans, and a CJK fallback."""
    lib = library(project_dir)

    def pick(patterns, cjk=None):
        for pat in patterns:
            for f in lib:
                if re.search(pat, f["name"], re.I) and (cjk is None or f["cjk"] == cjk):
                    return f["path"]
        return ""
    main = pick([r"^NotoSans(\[|-Regular|$)", r"NotoSans-Regular", r"DejaVuSans$", r"LiberationSans-Regular",
                 r"texgyreheros-regular", r"Sans"], cjk=False)
    fb = pick([r"NotoSansCJK-Regular", r"NotoSansJP", r"NotoSansCJK", r"NotoSansSC", r"ipag", r"zenhei", r"CJK"], cjk=True)
    return main, fb


# --- glyph coverage ----------------------------------------------------------------------------
_cmap_cache = {}


def coverage(path):
    """Set of code points a font file has glyphs for (fontTools; falls back to 'everything' if missing)."""
    path = str(path)
    if path in _cmap_cache:
        return _cmap_cache[path]
    cps = None
    try:
        from fontTools.ttLib import TTCollection, TTFont
        fonts = TTCollection(path).fonts if path.lower().endswith(".ttc") else [TTFont(path, lazy=True)]
        cps = set()
        for ft in fonts[:1]:
            cmap = ft.getBestCmap() or {}
            cps.update(cmap.keys())
    except Exception:  # noqa: BLE001
        cps = None
    _cmap_cache[path] = cps
    return cps


def missing_chars(text_chars, font_path):
    cov = coverage(font_path)
    if cov is None:
        return set()
    return {c for c in text_chars if ord(c) not in cov and not c.isspace() and unicodedata.category(c)[0] != "C"}


# --- text fit ----------------------------------------------------------------------------------
FULLWIDTH_MAP = {
    "　": " ", "、": ", ", "。": ". ", "・": "·", "「": "\"", "」": "\"", "『": "\"", "』": "\"",
    "【": "[", "】": "]", "〈": "<", "〉": ">", "《": "\"", "》": "\"", "〜": "~", "～": "~", "ー": "-",
    "‥": "..", "…": "...", "“": "\"", "”": "\"", "‘": "'", "’": "'",
}


def normalize(text):
    out = []
    for ch in text:
        o = ord(ch)
        if 0xFF01 <= o <= 0xFF5E:            # full-width ASCII -> ASCII
            out.append(chr(o - 0xFEE0))
        elif ch in FULLWIDTH_MAP and ch not in "…“”‘’ー":
            out.append(FULLWIDTH_MAP[ch])
        else:
            out.append(ch)
    s = "".join(out)
    s = re.sub(r" {2,}", " ", s)
    s = re.sub(r" +([,.!?;:])", r"\1", s)     # no space before punctuation
    return s


def _visible_len(s):
    return len(protect.RX.sub(lambda m: "" if "\n" not in m.group(0) else m.group(0), s))


def reflow(text, nl):
    """Join single line breaks into spaces (keep blank-line paragraph breaks). Lines ending/starting with CJK
    are joined without a space."""
    parts = text.split(nl + nl)
    res = []
    for p in parts:
        lines = p.split(nl)
        acc = lines[0]
        for ln in lines[1:]:
            if not ln:
                continue
            if acc and (CJK_RX.match(acc[-1]) or CJK_RX.match(ln[0])):
                acc += ln
            else:
                acc = acc.rstrip() + " " + ln.lstrip()
        res.append(acc)
    return (nl + nl).join(res)


def wrap(text, width, nl):
    """Greedy word wrap at `width` visible characters; engine codes count as zero width and are never split."""
    out_lines = []
    for para in text.split(nl):
        words = para.split(" ")
        line = ""
        for w in words:
            cand = w if not line else line + " " + w
            if line and _visible_len(cand) > width:
                out_lines.append(line)
                line = w
            else:
                line = cand
            while _visible_len(line) > width and " " not in line.strip() and not protect.RX.fullmatch(line):
                # a single over-long run (e.g. untranslated CJK): hard-split by characters, not inside codes
                cut, n = 0, 0
                for m in re.finditer(protect.RX.pattern + r"|.", line, re.S):
                    seg = m.group(0)
                    n += 0 if protect.RX.fullmatch(seg) else len(seg)
                    if n > width:
                        break
                    cut = m.end()
                if cut <= 0:
                    break
                out_lines.append(line[:cut])
                line = line[cut:]
        out_lines.append(line)
    return nl.join(out_lines)


def newline_of(text, engine):
    if "\n" in text:
        return "\n"
    if "\\n" in text:
        return "\\n"
    if engine == "gamemaker" and "#" in text and "\\#" not in text:
        return "#"
    return "\n"


# --- pixel-accurate wrapping (GameMaker draws text itself: letters have different widths) -------------------------
def _gm_fonts(project_dir):
    f = Path(project_dir) / "work" / "gamemaker" / "fonts.json" if project_dir else None
    if not f or not f.exists():
        return []
    try:
        return [x for x in json.loads(f.read_text(encoding="utf-8")) if not x.get("sdf")]
    except ValueError:
        return []


def _dialogue_font(fonts, rows):
    """The font that draws the dialogue: the one that can draw the most characters used in the original text."""
    used = set("".join(r.get("text", "") for r in rows))
    best, score = None, -1
    for f in fonts:
        sc = len(used & set(f.get("chars", "")))
        if sc > score:
            best, score = f, sc
    return best


def _measurer_original(font):
    adv = {int(k): v for k, v in (font.get("adv") or {}).items()}
    em = int(font.get("cell_h") or 16)
    return lambda s: sum(adv.get(ord(c), em if CJK_RX.match(c) else em // 2) for c in protect.RX.sub("", s))


def _measurer_new(project_dir, fs, font):
    """Width of text in the font the export will build (the replacement font at the size it'll be drawn)."""
    main = resolve_font(fs.get("font"), project_dir)
    fb = resolve_font(fs.get("fallback"), project_dir)
    if not main or not fb:
        dm, dfb = default_fonts(project_dir)
        main = main or (Path(dm) if dm else None)
        fb = fb or (Path(dfb) if dfb else None)
    if not main:
        return None
    cell_h = max(6, int(round(int(font.get("cell_h") or 16) * float(fs.get("scale") or 1))))
    px = _fit_size(main, cell_h)
    fm = _pil_font(main, px)
    ff = _pil_font(fb, px) if fb else None
    cov = coverage(main)
    cache = {}

    def w(ch):
        if ch not in cache:
            if ord(ch) < 32 or ch in "\u200b\u200c\u200d\ufeff\u00ad":
                cache[ch] = 0                                   # line breaks / invisible marks take no width
            else:
                use = ff if (ff is not None and cov is not None and ord(ch) not in cov) else fm
                try:
                    cache[ch] = int(round(use.getlength(ch)))   # the atlas stores rounded advances: match them
                except Exception:  # noqa: BLE001
                    try:
                        cache[ch] = int(round(fm.getlength(ch)))
                    except Exception:  # noqa: BLE001
                        cache[ch] = int(px * 0.6)               # a typical letter width as a last resort
        return cache[ch]
    return lambda s: sum(w(c) for c in protect.RX.sub("", s))


def wrap_context(project_dir, fs, rows, engine):
    """-> {"limit": px, "measure": fn, "font": name, "how": str} or None. Only GameMaker (others wrap by
    themselves or by character count)."""
    if engine not in ("gamemaker", "pgmmv") or str(fs.get("wrap_px", "auto")).lower() in ("off", "0", "", "none",
                                                                                            "false"):
        return None
    if engine == "pgmmv":
        return _pgmmv_wrap(project_dir, fs, rows)
    fonts_ = _gm_fonts(project_dir)
    font = _dialogue_font(fonts_, rows) if fonts_ else None
    if not font:
        return None
    measure = _measurer_new(project_dir, fs, font) if fs.get("enabled") else None
    measure = measure or _measurer_original(font)
    v = str(fs.get("wrap_px", "auto")).lower()
    if v != "auto":
        try:
            return {"limit": int(float(v)), "measure": measure, "font": font.get("name"), "how": "set by you"}
        except ValueError:
            return None
    # auto: how wide the game's own multi-line dialogue gets (its author broke lines to fit the box)
    orig = _measurer_original(font)
    widths = []
    for r in rows:
        t = r.get("text") or ""
        nl = newline_of(t, engine)
        lines = t.split(nl)
        if len(lines) >= 2:
            widths.append(max(orig(ln) for ln in lines))
    if len(widths) < 8:
        return None
    widths.sort()
    limit = widths[int(len(widths) * 0.95) - 1 if len(widths) >= 20 else -1]
    limit = int(limit * float(fs.get("wrap_margin") or 0.96))
    return {"limit": limit, "measure": measure, "font": font.get("name"),
            "how": f"auto: the game's own dialogue lines reach {widths[-1]} px (95% within {int(limit / float(fs.get('wrap_margin') or 0.96))} px)"}


def _pgmmv_wrap(project_dir, fs, rows):
    """Pixel Game Maker MV draws message windows at a fixed size: wrap by the text font's real widths."""
    from . import pgmmv
    wf = pgmmv.wrap_font(project_dir, rows)
    if not wf:
        return None
    orig = pgmmv.measurer(project_dir, wf["font"], wf["locale"])
    if not orig:
        return None
    measure = orig
    if wf["font"].get("imageFontFlag"):          # a bitmap font gets swapped to a TTF if it lacks the new letters
        from . import projects
        ps = projects.settings(Path(project_dir).name)
        layout = set((wf["font"].get("letterLayout") or ""))
        has_latin = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ") <= layout
        if ps.get("pgmmv_fix_fonts", True) and not (has_latin and is_latin_target(ps.get("target", "English"))):
            ff = pgmmv.replacement_font(project_dir, ps, [])
            measure = pgmmv.measurer(project_dir, wf["font"], wf["locale"], font_file=ff) or orig
    v = str(fs.get("wrap_px", "auto")).lower()
    if v != "auto":
        try:
            return {"limit": int(float(v)), "measure": measure, "font": wf["name"], "how": "set by you"}
        except ValueError:
            return None
    widths = sorted(max(orig(ln) for ln in (r.get("text") or "").split("\n")) for r in rows
                    if "\n" in (r.get("text") or ""))
    if wf["window"]:
        return {"limit": int(wf["window"] * float(fs.get("wrap_margin") or 0.96)), "measure": measure,
                "font": wf["name"], "how": f"the message window is {wf['window']} px wide inside its margins"}
    if len(widths) < 8:
        return None
    limit = widths[int(len(widths) * 0.95) - 1 if len(widths) >= 20 else -1]
    return {"limit": int(limit * float(fs.get("wrap_margin") or 0.96)), "measure": measure, "font": wf["name"],
            "how": f"auto: the game's own multi-line texts reach {widths[-1]} px"}


def wrap_pixels(text, limit, nl, measure):
    """Greedy word wrap by measured width; engine codes are never split and take no space."""
    out_lines = []
    for para in text.split(nl):
        words = para.split(" ")
        line = ""
        for w in words:
            cand = w if not line else line + " " + w
            if line and measure(cand) > limit:
                out_lines.append(line)
                line = w
            else:
                line = cand
            while measure(line) > limit and " " not in line.strip() and not protect.RX.fullmatch(line):
                cut = 0
                for m in re.finditer(protect.RX.pattern + r"|.", line, re.S):
                    if measure(line[:m.end()]) > limit:
                        break
                    cut = m.end()
                if cut <= 0:
                    break
                out_lines.append(line[:cut])
                line = line[cut:]
        out_lines.append(line)
    return nl.join(out_lines)


def fit_text(original, translated, fs, target, engine, wctx=None):
    """Apply the text-fit settings to one translated string."""
    t = translated
    if fs.get("normalize") and is_latin_target(target):
        t = normalize(t)
    nl = newline_of(original, engine)
    rpgm_plugin = engine == "rpgmaker" and fs.get("rpgm_wrap") and fs.get("enabled")
    width = int(fs.get("wrap_chars") or 0)
    engine_wraps = rpgm_plugin or engine in ("renpy", "unity")    # these wrap long lines by themselves
    if fs.get("reflow") and nl in t and (engine_wraps or width > 0):
        t = reflow(t, nl)
    if wctx and not engine_wraps:
        # dialogue (the original had line breaks) or anything too wide for the box: rewrap by real width.
        # Short one-line texts (menus, names) that fit are left alone.
        too_wide = any(wctx["measure"](ln) > wctx["limit"] for ln in t.split(nl))
        if nl in original or too_wide:
            if fs.get("reflow") and nl in t:
                t = reflow(t, nl)
            t = wrap_pixels(t, wctx["limit"], nl, wctx["measure"])
        return t
    if width > 0 and not engine_wraps:
        t = wrap(t, width, nl)
    return t


def fit_active(fs, proj_settings, rows):
    if fs.get("fit") == "on" or fs.get("fit") is True:
        return True
    if fs.get("fit") in ("off", False):
        return False
    return is_latin_target(proj_settings.get("target", "English")) and looks_cjk([r["text"] for r in rows])


def fit_results(results, rows_by_id, proj_settings, engine, project_dir=None, log=None):
    fs = settings(proj_settings)
    if not fit_active(fs, proj_settings, list(rows_by_id.values())):
        return dict(results)
    target = proj_settings.get("target", "English")
    wctx = None
    try:
        wctx = wrap_context(project_dir, fs, list(rows_by_id.values()), engine)
    except Exception as e:  # noqa: BLE001
        if log:
            log(f"Text fit: pixel wrapping skipped ({e})")
    if wctx and log:
        log(f"Text fit: wrapping dialogue at {wctx['limit']} px in font {wctx['font']} ({wctx['how']})")
    out = {}
    for k, v in results.items():
        orig = rows_by_id.get(k, {}).get("text", "")
        out[k] = fit_text(orig, v, fs, target, engine, wctx)
    return out


# --- RPG Maker word wrap plugin -------------------------------------------------------------------
RPGM_PLUGIN = r"""//=============================================================================
// MS_FontFit.js - added by Mod Studio
//=============================================================================
/*:
 * @target MZ
 * @plugindesc Mod Studio: font size and pixel-accurate word wrap for translated messages.
 * @param fontSize
 * @default 0
 * @param wrap
 * @default true
 * @param joinLines
 * @default true
 */
/*:ja
 * @target MZ
 * @plugindesc Mod Studio: font size and word wrap.
 */
(function() {
    "use strict";
    var P = PluginManager.parameters("MS_FontFit");
    var fontSize = Number(P.fontSize || 0);
    var doWrap = String(P.wrap) !== "false";
    var join = String(P.joinLines) !== "false";
    var isMZ = Utils.RPGMAKER_NAME === "MZ";

    if (fontSize > 0) {
        if (isMZ) {
            Game_System.prototype.mainFontSize = function() { return fontSize; };
        } else {
            Window_Base.prototype.standardFontSize = function() { return fontSize; };
        }
    }
    if (!doWrap) return;

    var CODE = /\\[A-Za-z]+\[[^\]]*\]|\\[{}.|!<>^$G]|\\\\/g;
    var CJK = /[぀-ヿ㐀-鿿ｦ-ﾟ]/;
    var measure = null;

    function bitmap() {
        if (!measure) measure = new Bitmap(8, 8);
        if (isMZ) {
            measure.fontFace = $gameSystem.mainFontFace();
            measure.fontSize = $gameSystem.mainFontSize();
        } else {
            measure.fontFace = Window_Base.prototype.standardFontFace.call(Window_Base.prototype);
            measure.fontSize = Window_Base.prototype.standardFontSize.call(Window_Base.prototype);
        }
        return measure;
    }
    function width(s) { return bitmap().measureTextWidth(s.replace(CODE, "")); }
    function maxWidth() {
        var w = Graphics.boxWidth - (isMZ ? 2 * 12 + 2 * 8 : 2 * 18 + 2 * 6);
        if ($gameMessage.faceName()) w -= isMZ ? ImageManager.faceWidth + 20 : Window_Base._faceWidth + 24;
        return w - 4;
    }
    function wrapLine(line, max) {
        if (width(line) <= max) return [line];
        var out = [], cur = "", words = line.split(" ");
        for (var i = 0; i < words.length; i++) {
            var w = words[i];
            var cand = cur ? cur + " " + w : w;
            if (cur && width(cand) > max) { out.push(cur); cur = w; } else { cur = cand; }
            while (width(cur) > max && cur.indexOf(" ") < 0) {      // long run (CJK): split by characters
                var n = 1;
                while (n < cur.length && width(cur.slice(0, n + 1)) <= max) n++;
                out.push(cur.slice(0, n)); cur = cur.slice(n);
            }
        }
        if (cur) out.push(cur);
        return out;
    }
    var _allText = Game_Message.prototype.allText;
    Game_Message.prototype.allText = function() {
        var t = _allText.call(this).replace(/\n+$/, "");
        if (join) {
            t = t.replace(/([^\n])\n(?=[^\n])/g, function(m, a, off, s) {
                var b = s.charAt(off + 2);
                return CJK.test(a) || CJK.test(b) ? a : a + " ";
            });
        }
        var max = maxWidth(), lines = t.split("\n"), out = [];
        for (var i = 0; i < lines.length; i++) out = out.concat(wrapLine(lines[i], max));
        return out.join("\n");
    };
})();
"""


def _read_plugins_js(path: Path):
    s = path.read_text(encoding="utf-8")
    a, b = s.index("["), s.rindex("]")
    return json.loads(s[a:b + 1])


def _write_plugins_js(path: Path, plugins):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ",\n".join(json.dumps(p, ensure_ascii=False) for p in plugins)
    path.write_text("// Generated by RPG Maker (updated by Mod Studio).\n// Do not edit this file directly.\n"
                    "var $plugins =\n[\n" + body + "\n];\n", encoding="utf-8")


# --- apply per engine ------------------------------------------------------------------------------
def apply(project_dir: Path, proj_settings: dict, results: dict, rows: list, log):
    """Write font changes into project/out. Returns relative paths written into out/ that must win over the
    same path in mod/files (because they were built on top of it)."""
    fs = settings(proj_settings)
    if not fs.get("enabled"):
        return []
    engine = proj_settings.get("engine")
    game, out = project_dir / "game", project_dir / "out"
    main = resolve_font(fs.get("font"), project_dir)
    fb = resolve_font(fs.get("fallback"), project_dir)
    if not main or not fb:
        dm, dfb = default_fonts(project_dir)
        main = main or (Path(dm) if dm else None)
        fb = fb or (Path(dfb) if dfb else None)
    if not main:
        log("Fonts: no font chosen and none found; skipping font swap (upload one on the Translate tab).")
        return []
    log(f"Fonts: main {main.name}" + (f", fallback {fb.name}" if fb else ""))
    fn = {"gamemaker": _apply_gamemaker, "rpgmaker": _apply_rpgmaker, "renpy": _apply_renpy,
          "unity": _apply_unity}.get(engine)
    if not fn:
        log(f"Fonts: no font swap for {engine} games yet (text fit still applied).")
        return []
    return fn(project_dir, game, out, proj_settings, fs, main, fb, results, rows, log)


def _base(project_dir, game, out, rel):
    """Current version of a game file: out/ (translated) > mod/files > game."""
    for b in (out, project_dir / "mod" / "files", game):
        if (b / rel).exists():
            return b / rel
    return None


def _copy_font(src: Path, dst_dir: Path):
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    shutil.copy2(src, dst)
    return dst


def _apply_rpgmaker(project_dir, game, out, ps, fs, main, fb, results, rows, log):
    from .adapters.rpgmaker import find_data_dir
    data = find_data_dir(game)
    root = data.parent                      # www/ (MV) or game root (MZ)
    rel_root = root.relative_to(game)
    written = []
    _copy_font(main, out / rel_root / "fonts")
    written.append(str(rel_root / "fonts" / main.name))
    sysrel = str(data.relative_to(game) / "System.json")
    sysj = json.loads(_base(project_dir, game, out, sysrel).read_text(encoding="utf-8-sig"))
    is_mz = "advanced" in sysj
    size = 0
    if is_mz:
        adv = sysj["advanced"]
        orig = int(adv.get("fontSize") or 26)
        size = max(8, round(orig * float(fs.get("scale") or 1)))
        adv["mainFontFilename"] = main.name
        adv["fontSize"] = size
        p = out / sysrel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(sysj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        written.append(sysrel)
        size = 0  # MZ reads it from System.json
    else:
        css = out / rel_root / "fonts" / "gamefont.css"
        css.write_text('@font-face {\n    font-family: GameFont;\n    src: url("%s");\n}\n' % main.name, encoding="utf-8")
        written.append(str(css.relative_to(out)))
        if float(fs.get("scale") or 1) != 1:
            size = max(8, round(28 * float(fs["scale"])))
    if fs.get("rpgm_wrap", True) or size:
        plug = out / rel_root / "js" / "plugins" / "MS_FontFit.js"
        plug.parent.mkdir(parents=True, exist_ok=True)
        plug.write_text(RPGM_PLUGIN, encoding="utf-8")
        written.append(str(plug.relative_to(out)))
        pjrel = str(rel_root / "js" / "plugins.js")
        base = _base(project_dir, game, out, pjrel)
        plugins = _read_plugins_js(base) if base else []
        plugins = [p for p in plugins if p.get("name") != "MS_FontFit"]
        plugins.append({"name": "MS_FontFit", "status": True, "description": "Mod Studio: font size and word wrap",
                        "parameters": {"fontSize": str(size), "wrap": str(bool(fs.get("rpgm_wrap", True))).lower(),
                                       "joinLines": str(bool(fs.get("reflow", True))).lower()}})
        _write_plugins_js(out / pjrel, plugins)
        written.append(pjrel)
    log(f"Fonts: RPG Maker {'MZ' if is_mz else 'MV'} now uses {main.name}" + (" with word wrap" if fs.get("rpgm_wrap", True) else ""))
    return written


def _apply_renpy(project_dir, game, out, ps, fs, main, fb, results, rows, log):
    from .adapters.renpy import game_dir, lang_of
    g = game_dir(game)
    grel = g.relative_to(game)
    lang = lang_of(ps)
    _copy_font(main, out / grel / "fonts")
    scale = float(fs.get("scale") or 1)
    lines = ["# Added by Mod Studio: fonts and line breaking for the translated language.",
             f"translate {lang} python:",
             f'    gui.text_font = "fonts/{main.name}"',
             f'    gui.name_text_font = "fonts/{main.name}"',
             f'    gui.interface_text_font = "fonts/{main.name}"']
    if scale != 1:
        lines += [f"    gui.text_size = int(gui.text_size * {scale})",
                  f"    gui.name_text_size = int(gui.name_text_size * {scale})"]
    lines += ["", f"translate {lang} style default:", '    language "unicode"', ""]
    f = out / grel / "zz_modstudio_font.rpy"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("\n".join(lines), encoding="utf-8")
    log(f"Fonts: Ren'Py '{lang}' uses {main.name} with Western line breaking")
    return [str(grel / "fonts" / main.name), str(grel / "zz_modstudio_font.rpy")]


def _apply_unity(project_dir, game, out, ps, fs, main, fb, results, rows, log):
    hits = sorted(game.rglob("AutoTranslatorConfig.ini"))
    rel = str(hits[0].relative_to(game)) if hits else "BepInEx/config/AutoTranslatorConfig.ini"
    base = _base(project_dir, game, out, rel)
    text = base.read_text(encoding="utf-8-sig") if base else ""
    want = {"OverrideFont": fs.get("unity_font") or "Arial", "ForceUIResizing": "True"}
    lines = text.splitlines()
    sec = next((i for i, l in enumerate(lines) if l.strip().lower() == "[behaviour]"), None)
    if sec is None:
        lines += ["", "[Behaviour]"]
        sec = len(lines) - 1
    end = next((i for i in range(sec + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    for k, v in want.items():
        idx = next((i for i in range(sec + 1, end) if lines[i].split("=", 1)[0].strip() == k), None)
        if idx is None:
            lines.insert(end, f"{k}={v}")
            end += 1
        else:
            lines[idx] = f"{k}={v}"
    p = out / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log(f"Fonts: XUnity OverrideFont={want['OverrideFont']} (a font installed on the PC that runs the game)")
    return [rel]


# --- GameMaker: rebuild baked font images ----------------------------------------------------------
def _pil_font(path, px):
    """Basic layout (one glyph at a time, like GameMaker's atlas): no shaping library, so it can't fail on odd
    characters the way raqm does."""
    from PIL import ImageFont
    try:
        return ImageFont.truetype(str(path), px, layout_engine=ImageFont.Layout.BASIC)
    except Exception:  # noqa: BLE001
        return ImageFont.truetype(str(path), px)


def _fit_size(path, cell_h):
    """Largest pixel size whose ascent+descent fits the original glyph cell height."""
    for px in range(max(4, int(cell_h * 1.3)), 3, -1):
        f = _pil_font(path, px)
        a, d = f.getmetrics()
        if a + d <= cell_h:
            return px
    return max(4, int(cell_h * 0.75))


def render_atlas(chars, main, fb, cell_h, pixel, out_png: Path, max_w=2048):
    """Render glyphs (white on transparent, the way GameMaker stores fonts) and pack them into one image.
    Returns (glyphs, width, height, ascent)."""
    from PIL import Image, ImageDraw
    px = _fit_size(main, cell_h)
    fm = _pil_font(main, px)
    a_m, d_m = fm.getmetrics()
    ff = None
    cov_main = coverage(main)
    if fb:
        ff = _pil_font(fb, px)          # same em size as the main font so mixed text matches
    cov_fb = coverage(fb) if fb else None
    H = max(1, min(cell_h, a_m + d_m) if cell_h else a_m + d_m)
    items = []
    for ch in sorted(set(chars), key=ord):
        use = fm
        if cov_main is not None and ord(ch) not in cov_main and ff is not None and (cov_fb is None or ord(ch) in cov_fb):
            use = ff
        try:
            adv = use.getlength(ch) if ord(ch) >= 32 else 0
            l, t, r, b = use.getbbox(ch) if ch.strip() else (0, 0, 0, 0)
        except Exception:  # noqa: BLE001
            continue                                  # a character the font can't lay out: leave it out

        x0 = min(0, l)
        w = max(1, int(round(max(adv, r) - x0)))
        items.append((ch, use, x0, w, int(round(adv))))
    pad = 2
    x = y = 0
    placed = []
    W = 256
    while W < max_w and sum(w + pad for _, _, _, w, _ in items) * (H + pad) > W * W:
        W *= 2
    for ch, use, x0, w, adv in items:
        if x + w + pad > W:
            x, y = 0, y + H + pad
        placed.append((ch, use, x0, w, adv, x, y))
        x += w + pad
    total_h = y + H + pad
    Hpow = 1
    while Hpow < total_h:
        Hpow *= 2
    img = Image.new("RGBA", (W, Hpow), (255, 255, 255, 0))
    mask = Image.new("L", (W, Hpow), 0)
    glyphs = []
    for ch, use, x0, w, adv, gx, gy in placed:
        if ch.strip():
            # draw on the main font's baseline ("ls" anchor), clipped to this glyph's cell
            cell = Image.new("L", (w, H), 0)
            ImageDraw.Draw(cell).text((-x0, a_m), ch, font=use, fill=255, anchor="ls")
            if pixel:
                # crisp: the rasterizer's aliased pass keeps thin strokes; a thresholded smooth pass keeps tiny
                # dots (. : !) that the aliased pass can miss at small sizes. Union of both, 1-bit.
                mono = Image.new("L", (w, H), 0)
                md = ImageDraw.Draw(mono)
                md.fontmode = "1"
                md.text((-x0, a_m), ch, font=use, fill=255, anchor="ls")
                soft = cell.point(lambda v: 255 if v >= 96 else 0)
                both = Image.eval(Image.merge("RGB", (mono, soft, soft)).convert("L"), lambda v: 255 if v > 0 else 0)
                if both.getbbox() is None and cell.getbbox() is not None:
                    peak = cell.getextrema()[1]       # tiny glyph (a period at 7 px): keep its strongest pixels
                    both = cell.point(lambda v: 255 if v >= max(1, peak // 2) else 0)
                cell = both
            mask.paste(cell, (gx, gy))
        glyphs.append({"c": ord(ch), "x": gx, "y": gy, "w": w, "h": H, "shift": adv, "offset": int(round(x0))})
    img.putalpha(mask)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return glyphs, W, Hpow, a_m


def gamemaker_plan(project_dir: Path, proj_settings: dict, results: dict, rows: list, main, fb, log):
    """Build atlases + glyph data for every game font; returns the plan dict for ms_import_fonts.csx."""
    fs = settings(proj_settings)
    info_f = project_dir / "work" / "gamemaker" / "fonts.json"
    if not info_f.exists():
        log("Fonts: no font list yet; click Prepare (it now also reads the game's fonts).")
        return None
    fonts = json.loads(info_f.read_text(encoding="utf-8"))
    final = set()
    trans = {r["id"]: (results.get(r["id"]) or r["text"]) for r in rows}
    for v in trans.values():
        final.update(v)
    final.update(chr(c) for c in range(32, 127))
    plan = {}
    wd = project_dir / "work" / "fonts"
    for f in fonts:
        if f.get("sdf"):
            log(f"Fonts: {f['name']} is an SDF font; left as is.")
            continue
        chars = set(f.get("chars", "")) | final
        chars = {c for c in chars if ord(c) < 0x10000 and (c == " " or unicodedata.category(c)[0] != "C")}
        cell_h = int(f.get("cell_h") or 16)
        cell_h = max(6, int(round(cell_h * float(fs.get("scale") or 1))))
        pixel = fs.get("pixel") == "on" or (fs.get("pixel") == "auto" and int(f.get("antialias", 1)) == 0)
        png = wd / f"{f['name']}.png"
        glyphs, w, h, asc = render_atlas(chars, main, fb, cell_h, pixel, png)
        plan[f["name"]] = {"png": str(png), "width": w, "height": h, "line_height": cell_h, "ascender": asc,
                           "glyphs": glyphs}
        log(f"Fonts: rebuilt {f['name']} ({len(glyphs)} glyphs, {w}x{h}, {'pixel' if pixel else 'smooth'})")
    return plan


def _apply_gamemaker(project_dir, game, out, ps, fs, main, fb, results, rows, log):
    from .adapters.gamemaker import find_data, run_utmt
    data = find_data(game)
    if not data:
        log("Fonts: GameMaker source projects (.yyp) pick fonts in the IDE; change the font in the project's "
            "fonts/*.yy and rebuild. Text fit was still applied.")
        return []
    plan = gamemaker_plan(project_dir, ps, results, rows, main, fb, log)
    if not plan:
        return []
    rel = str(data.relative_to(game))
    cur = out / rel if (out / rel).exists() else data
    pf = project_dir / "work" / "fonts" / "plan.json"
    pf.write_text(json.dumps(plan), encoding="utf-8")
    dst = out / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".fonts")
    run_utmt(cur, config.TOOLS / "ms_import_fonts.csx", {"MS_IN": pf}, output=tmp, log=log)
    tmp.replace(dst)
    return [rel]


def check(project_dir: Path, proj_settings: dict, rows: list):
    """Report: which characters in the translated text each game font (or the chosen font) can't draw."""
    fs = settings(proj_settings)
    chars = set()
    for r in rows:
        if r.get("out"):
            chars.update(r["out"])
    report = {"chars_in_translation": len(chars), "fonts": [], "suggest_enable": False}
    src_cjk = looks_cjk([r["text"] for r in rows])
    report["source_cjk"] = src_cjk
    report["suggest_enable"] = src_cjk and is_latin_target(proj_settings.get("target", "English"))
    fw = sorted({c for c in chars if 0xFF01 <= ord(c) <= 0xFF5E or c in FULLWIDTH_MAP})
    report["fullwidth_in_translation"] = "".join(fw)[:80]
    info_f = project_dir / "work" / "gamemaker" / "fonts.json"
    if proj_settings.get("engine") == "gamemaker" and info_f.exists():
        for f in json.loads(info_f.read_text(encoding="utf-8")):
            have = set(f.get("chars", ""))
            miss = sorted(c for c in chars if c not in have and not c.isspace())
            report["fonts"].append({"name": f["name"], "size": f.get("size"), "glyphs": len(have),
                                    "missing": len(miss), "sample": "".join(miss[:60])})
    main = resolve_font(fs.get("font"), project_dir) or (Path(default_fonts(project_dir)[0])
                                                        if default_fonts(project_dir)[0] else None)
    if main:
        miss = sorted(missing_chars(chars, main))
        report["chosen_font"] = {"name": main.name, "missing": len(miss), "sample": "".join(miss[:60])}
    return report
