"""Pixel Game Maker MV (アクションゲームツクールMV) games: find the data, decrypt it for modding (the encrypted
originals are kept and put back on export), readable views of project.json for Qwen, the text list, plugins,
embedded scripts, the cloud-test hook plugin and the crash scan.

Built game layout: player.exe + Resources/{data/project.json, data/info.json (the key), img/, audio/, fonts/,
plugins/, script/ (the player's own engine JavaScript)}. An editor project is the same folder without player.exe.
project.json (schema from the open-source player, github.com/GGGweb-adm/PGMMV, Player/Classes/Data):
  gameInformation {title, author, language: ["ja_JP", "en_US"...], mainLanguage}
  textList / fontList / imageList / bgmList / seList / voiceList / movieList / variableList / switchList /
  pluginList / objectList / sceneList / tilesetList / animationList / databaseList: trees of
  {id, name, folder: bool, children: [...]} where leaves carry the data:
    text   {text: {locale: str}, fontId, letterSpacing, lineSpacing}       (tags \\V[..] \\T[..] \\O[..])
    font   {imageFontFlag, imageId, fontName, ttfName, fontSize, fixedWidth, hankakuWidth, zenkakuWidth,
            letterLayout, localeSettings: {locale: {same keys}}}
    image  {filename, horzDivCount, vertDivCount};  sounds {filename, volume, pan, pitch, loop}
    plugin {filename, enabled, internalJson, paramValueJson}
  Object action commands: {id, commandType, <wrapper>: {...}}: messageShow {textId, fontId, windowWidth, ...},
  scriptEvaluate {script}, switchVariableChange {assignScript}, custom {customId, valueJson} (plugin commands).
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import pgmm_crypto

ENC_STORE = "work/pgmmv/encrypted"
VIEWS = "work/pgmmv/views"
TREE_LISTS = ("textList", "fontList", "imageList", "bgmList", "seList", "voiceList", "movieList", "variableList",
              "switchList", "pluginList", "objectList", "sceneList", "tilesetList", "animationList", "databaseList",
              "animationOnlyList", "transitionPortalList")
SCRIPT_KEYS = ("script", "assignScript", "javaScript")
SKIP_DECRYPT = ("info.json",)


# --- finding the game ----------------------------------------------------------------------------------------------
def find_root(game: Path):
    """The folder that holds data/project.json (Resources/ in a built game)."""
    game = Path(game)
    for cand in (game / "Resources", game):
        if (cand / "data" / "project.json").exists():
            return cand
    best = None
    for f in game.rglob("project.json"):
        if f.parent.name == "data" and ((f.parent / "info.json").exists() or (f.parent.parent / "img").exists()
                                        or (f.parent.parent.parent / "player.exe").exists()):
            if best is None or len(f.parts) < len(best.parts):
                best = f
    return best.parent.parent if best else None


def project_rel(game: Path):
    r = find_root(game)
    return str((r / "data" / "project.json").relative_to(game)) if r else None


def root_rel(game: Path):
    r = find_root(game)
    return "" if r is None or r == Path(game) else str(r.relative_to(game))


# --- encryption ----------------------------------------------------------------------------------------------------
def crypto_meta(project_dir):
    f = Path(project_dir) / "work" / "pgmmv" / "crypto.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def game_key(project_dir=None, game=None):
    m = crypto_meta(project_dir) if project_dir else {}
    if m.get("key_hex") is not None:
        return bytes.fromhex(m["key_hex"]) or None
    game = Path(game) if game else Path(project_dir) / "game"
    r = find_root(game)
    info = r / "data" / "info.json" if r else None
    if info and info.exists():
        return pgmm_crypto.decode_key(info.read_text(encoding="utf-8-sig", errors="replace"))
    return None


def read_plain(path: Path, key=None, project_dir=None):
    data = Path(path).read_bytes()
    if pgmm_crypto.is_encrypted(data):
        data = pgmm_crypto.decrypt(data, key if key is not None else game_key(project_dir))
    return data


def _parses(data: bytes):
    try:
        json.loads(data.decode("utf-8-sig"))
        return True
    except (ValueError, UnicodeDecodeError):
        return False


def _key_candidates(game):
    """The documented key, then the variants the two decoders disagree on (full width, no NUL cut)."""
    r = find_root(game)
    info = r / "data" / "info.json"
    out = []
    if info.exists():
        k = pgmm_crypto.decode_key(info.read_text(encoding="utf-8-sig", errors="replace"))
        out.append(k)
        try:
            import base64
            raw = base64.b64decode(json.loads(info.read_text(encoding="utf-8-sig"))["key"])
            full = pgmm_crypto.cbc_decrypt(pgmm_crypto.Weak, raw[:len(raw) - len(raw) % 16])
            out += [full, full.rstrip(b"\0")]
        except Exception:  # noqa: BLE001
            pass
    out.append(None)                                   # keyless builds: the weak cipher
    seen, uniq = set(), []
    for k in out:
        if repr(k) not in seen:
            seen.add(repr(k))
            uniq.append(k)
    return uniq


def _external():
    """blluv/pgmm_decrypt (MIT), when installed: an independent decoder to cross-check ours against."""
    try:
        import pgmm_decrypt
        return pgmm_decrypt
    except Exception:  # noqa: BLE001
        return None


def cross_check(game, key, raw_project, log=print):
    """Compare with the independent decoder on this real game: the key, project.json, and that a file we encrypt
    decrypts back with it. -> {"checked": bool, "decrypt_ok", "encrypt_ok", "note"}"""
    ext = _external()
    if not ext:
        return {"checked": False, "note": "pgmm_decrypt not installed"}
    out = {"checked": True, "decrypt_ok": None, "encrypt_ok": None}
    try:
        info = json.loads((find_root(game) / "data" / "info.json").read_text(encoding="utf-8-sig"))
        ek = ext.decrypt_pgmm_key(info["key"])
        theirs = ext.decrypt_pgmm_resource(raw_project, ek)
        ours = pgmm_crypto.decrypt(raw_project, key)
        out["decrypt_ok"] = theirs[:len(ours)] == ours and _parses(theirs[:len(ours)])
        sample = b'{"ms_check": "' + bytes(range(48, 122)) * 7 + b'"}'
        back = ext.decrypt_pgmm_resource(pgmm_crypto.encrypt(sample, key), ek)
        out["encrypt_ok"] = back[:len(sample)] == sample
    except Exception as e:  # noqa: BLE001
        out["note"] = f"cross-check failed to run: {str(e)[:160]}"
    if out["decrypt_ok"] and out["encrypt_ok"]:
        log("Cross-checked with the independent decoder (pgmm_decrypt): decryption and re-encryption match.")
    elif out.get("decrypt_ok") is False or out.get("encrypt_ok") is False:
        log("!! The independent decoder disagrees with the studio's "
            + ("decryption" if out.get("decrypt_ok") is False else "re-encryption")
            + ": changed files will be exported PLAIN (unencrypted) to be safe. Tell Claude.")
    return out


def decrypt_game(project_dir, log=print):
    """Decrypt every encrypted file of game/ in place (Qwen, the views, translations and tests all read plain files);
    the encrypted originals move to work/pgmmv/encrypted/ and go back into the export untouched. -> meta."""
    project_dir = Path(project_dir)
    game = project_dir / "game"
    root = find_root(game)
    if not root:
        raise RuntimeError("no data/project.json in the game (is this a Pixel Game Maker MV game?)")
    pj = root / "data" / "project.json"
    raw = pj.read_bytes()
    old = crypto_meta(project_dir)
    if not pgmm_crypto.is_encrypted(raw):
        if old:
            log("The game is already decrypted for modding.")
            return old
        meta = {"encrypted": False, "key_hex": "", "cipher": "none", "files": []}
        _save_meta(project_dir, meta)
        log("The game isn't encrypted.")
        return meta
    key = None
    for cand in _key_candidates(game):
        try:
            if _parses(pgmm_crypto.decrypt(raw, cand)):
                key = cand
                break
        except Exception:  # noqa: BLE001
            continue
    else:
        ext = _external()
        if ext is None:
            raise RuntimeError("couldn't decrypt data/project.json with the game's key (an encryption this studio "
                               "doesn't know yet). Ask Claude to look at the game's data/info.json")
        return _decrypt_external(project_dir, game, root, ext, log)
    cipher = ("weak" if not key or len(key) <= 8 else
              f"twofish-{128 if len(key) <= 16 else 192 if len(key) <= 24 else 256}")
    files = [f for f in root.rglob("*") if f.is_file() and f.name not in SKIP_DECRYPT and f != pj] + [pj]
    store = project_dir / ENC_STORE                  # project.json last: it marks the whole job as done
    done = []
    log(f"Decrypting the game for modding ({cipher}) ...")
    for i, f in enumerate(files):
        with open(f, "rb") as fh:
            head = fh.read(4)
        if head[:3] != pgmm_crypto.HEADER:
            continue
        data = f.read_bytes()
        if not pgmm_crypto.is_encrypted(data):
            continue
        rel = str(f.relative_to(game))
        plain = pgmm_crypto.decrypt(data, key)
        dst = store / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".msplain")
        tmp.write_bytes(plain)
        shutil.move(str(f), str(dst))                    # the encrypted original, kept for the export
        os.replace(tmp, f)
        done.append(rel)
        if len(done) % 200 == 0:
            log(f"  decrypted {i + 1}/{len(files)} files")
    if store.exists():                               # an earlier run that was cut off already moved some
        done = list(set(done) | {str(f.relative_to(store)) for f in store.rglob("*") if f.is_file()})
    meta = {"encrypted": True, "key_hex": (key or b"").hex(), "cipher": cipher, "files": sorted(done),
            "root": root_rel(game), "at": time.strftime("%F %T")}
    chk = cross_check(game, key, raw, log)
    meta["cross_check"] = chk
    if chk.get("encrypt_ok") is False or chk.get("decrypt_ok") is False:
        meta["encrypt_ok"] = False
    _save_meta(project_dir, meta)
    log(f"Decrypted {len(done)} files. They're re-encrypted with the game's own key when you export.")
    return meta


def _decrypt_external(project_dir, game, root, ext, log):
    """Our decoder couldn't read this game but pgmm_decrypt can: decrypt with it; changed files export plain."""
    info = json.loads((root / "data" / "info.json").read_text(encoding="utf-8-sig"))
    ek = ext.decrypt_pgmm_key(info["key"])
    pj = root / "data" / "project.json"
    if not _parses(ext.decrypt_pgmm_resource(pj.read_bytes(), ek).rstrip(b"\0")):
        raise RuntimeError("couldn't decrypt data/project.json (neither the studio's decoder nor pgmm_decrypt)")
    log("!! The studio's decoder couldn't read this game; using pgmm_decrypt instead. Changed files will be "
        "exported plain (unencrypted). Tell Claude so the studio's decoder can learn this variant.")
    store = project_dir / ENC_STORE
    done = []
    for f in [f for f in root.rglob("*") if f.is_file() and f.name not in SKIP_DECRYPT and f != pj] + [pj]:
        data = f.read_bytes()
        if not pgmm_crypto.is_encrypted(data):
            continue
        rel = str(f.relative_to(game))
        plain = ext.decrypt_pgmm_resource(data, ek)[:len(data) - 4 - data[3]]
        dst = store / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".msplain")
        tmp.write_bytes(plain)
        shutil.move(str(f), str(dst))
        os.replace(tmp, f)
        done.append(rel)
    meta = {"encrypted": True, "key_hex": "", "cipher": "external", "files": sorted(done), "encrypt_ok": False,
            "root": root_rel(game), "at": time.strftime("%F %T")}
    _save_meta(project_dir, meta)
    log(f"Decrypted {len(done)} files with pgmm_decrypt.")
    return meta


def _save_meta(project_dir, meta):
    f = Path(project_dir) / "work" / "pgmmv" / "crypto.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(meta, indent=1), encoding="utf-8")


def ensure_plain(project_dir, log=print):
    """game/ restored from the original (after a reboot, Restore original, re-import) is encrypted again: decrypt it
    before anything reads it. Cheap when it's already plain."""
    game = Path(project_dir) / "game"
    rel = project_rel(game)
    if not rel:
        return False
    with open(game / rel, "rb") as fh:
        if fh.read(3) != pgmm_crypto.HEADER:
            return False
    log("The game's files are encrypted again (restored from the original): decrypting them for modding ...")
    decrypt_game(project_dir, log)
    return True


def export_files(project_dir, files, log=print, encrypt=True):
    """files: {rel: Path} of the export (game/, out/, mod/files layers). Files that were encrypted in the original go
    back encrypted: unchanged ones as their original encrypted bytes, changed ones encrypted with the game's key.
    -> {rel: Path | bytes}"""
    project_dir = Path(project_dir)
    meta = crypto_meta(project_dir)
    if not meta.get("encrypted"):
        return files
    game = project_dir / "game"
    key = bytes.fromhex(meta["key_hex"]) or None
    enc = set(meta["files"])
    if meta.get("encrypt_ok") is False and encrypt:
        log("!! Re-encryption isn't verified for this game: changed files are exported plain (the player reads "
            "plain files too).")
        encrypt = False
    out, n_same, n_enc = {}, 0, 0
    for rel, f in files.items():
        if rel not in enc:
            out[rel] = f
            continue
        orig = project_dir / ENC_STORE / rel
        if _same_file(f, game / rel) and orig.exists():
            out[rel] = orig
            n_same += 1
        elif encrypt:
            out[rel] = pgmm_crypto.encrypt(Path(f).read_bytes(), key)
            n_enc += 1
            log(f"  encrypted {rel}")
        else:
            out[rel] = f
    log(f"Encryption: {n_same} files kept as the original encrypted files, {n_enc} changed files encrypted with the "
        "game's key" + ("" if encrypt else " (encryption off: changed files are plain)"))
    return out


def _same_file(a, b):
    try:
        if os.path.samefile(a, b):
            return True
        sa, sb = Path(a).stat(), Path(b).stat()
        return sa.st_size == sb.st_size and Path(a).read_bytes() == Path(b).read_bytes()
    except OSError:
        return False


def encrypt_tree(project_dir, run: Path, log=print):
    """A test copy for the official Windows player: files that are encrypted in the original are put back
    encrypted (it may not read plain files in an encrypted game)."""
    files = {}
    for rel in crypto_meta(project_dir).get("files", []):
        if (run / rel).exists():
            files[rel] = run / rel
    for rel, v in export_files(project_dir, files, log=lambda *_: None).items():
        dst = run / rel
        dst.unlink()
        if isinstance(v, bytes):
            dst.write_bytes(v)
        else:
            try:
                os.link(v, dst)
            except OSError:
                shutil.copy2(v, dst)


# --- project.json ----------------------------------------------------------------------------------------------------
def load_project(project_dir, current=True, game=None):
    """project.json as the mod sees it (mod/files copy + PATCHes) or the original."""
    project_dir = Path(project_dir)
    game = Path(game) if game else project_dir / "game"
    rel = project_rel(game)
    if not rel:
        raise RuntimeError("no data/project.json in this game")
    if current and game == project_dir / "game":
        from . import projects
        try:
            return projects.current_json(project_dir.name, rel)
        except (ValueError, UnicodeDecodeError):
            pass                                          # still encrypted (not prepared yet)
    return json.loads(read_plain(game / rel, project_dir=project_dir).decode("utf-8-sig"))


def walk(nodes, pointer):
    """Yield (pointer, leaf) for every leaf of a {id, name, folder, children} tree."""
    for i, n in enumerate(nodes or []):
        if not isinstance(n, dict):
            continue
        p = f"{pointer}/{i}"
        if n.get("folder"):
            yield from walk(n.get("children"), p + "/children")
        else:
            yield p, n


def leaves(doc, key):
    return list(walk(doc.get(key) or [], "/" + key))


def by_id(doc, key):
    return {n.get("id"): (p, n) for p, n in leaves(doc, key)}


def languages(doc):
    gi = doc.get("gameInformation") or {}
    langs = []
    for x in gi.get("language") or []:
        if isinstance(x, dict):                          # tolerate {"locale": "en_US"} style entries
            x = x.get("locale") or x.get("name") or x.get("language")
        if isinstance(x, str) and x:
            langs.append(x)
    main = gi.get("mainLanguage") or (langs[0] if langs else "en_US")
    return langs or [main], main


def text_of(node, main, langs):
    t = node.get("text")
    if isinstance(t, str):
        return t, None
    if not isinstance(t, dict):
        return "", None
    for loc in [main] + langs + list(t):
        if isinstance(t.get(loc), str) and t[loc].strip():
            return t[loc], loc
    return "", None


def walk_json(o, pointer=""):
    """Every (pointer, key, value) in a JSON document."""
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{pointer}/{str(k).replace('~', '~0').replace('/', '~1')}"
            yield p, k, v
            yield from walk_json(v, p)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            p = f"{pointer}/{i}"
            yield p, i, v
            yield from walk_json(v, p)


def text_uses(doc):
    """textId -> how it's shown: message windows (with their width) and scrolling messages."""
    uses = {}
    for p, k, v in walk_json(doc.get("objectList") or [], "/objectList"):
        if k in ("messageShow", "scrollMessageShow") and isinstance(v, dict) and isinstance(v.get("textId"), int):
            u = uses.setdefault(v["textId"], [])
            if k == "messageShow":
                u.append({"kind": "message", "width": v.get("windowWidth"), "height": v.get("windowHeight"),
                          "font": v.get("fontId"), "margin": v.get("leftRightMargin")})
            else:
                u.append({"kind": "scroll", "width": v.get("backgroundWidth")})
    return uses


def scripts(doc):
    """Every embedded JavaScript in object actions, links, portals... -> [{pointer, key, code, owner}]"""
    out = []
    names = {}
    for p, n in leaves(doc, "objectList"):
        names[p] = n.get("name", "")
    for p, k, v in walk_json(doc):
        if k in SCRIPT_KEYS and isinstance(v, str) and v.strip():
            owner = ""
            for op, nm in names.items():
                if p.startswith(op + "/"):
                    owner = f"object {nm}"
                    break
            out.append({"pointer": p, "key": k, "code": v, "owner": owner})
    return out


# --- views for Qwen ------------------------------------------------------------------------------------------------
def _safe(s):
    return re.sub(r"[^\w.-]+", "_", str(s))[:60] or "x"


def write_views(project_dir, doc=None, log=print):
    project_dir = Path(project_dir)
    doc = doc if doc is not None else load_project(project_dir)
    v = project_dir / VIEWS
    shutil.rmtree(v, ignore_errors=True)
    (v / "objects").mkdir(parents=True)
    (v / "scenes").mkdir()
    langs, main = languages(doc)
    gi = doc.get("gameInformation") or {}
    rel = project_rel(project_dir / "game")
    lines = [f"Pixel Game Maker MV game: {gi.get('title', '')} by {gi.get('author', '')}",
             f"project.json: game/{rel} (PATCH it with JSON pointers, e.g. /textList/3/children/0/text/en_US)",
             f"languages: {', '.join(langs)} (main: {main}); screen {doc.get('screenWidth')}x{doc.get('screenHeight')}, "
             f"tiles {doc.get('tileWidth')}x{doc.get('tileHeight')}, players: {doc.get('playerCount', 1)}", ""]
    for key in TREE_LISTS:
        lv = leaves(doc, key)
        if not lv:
            continue
        lines.append(f"== {key} ({len(lv)})")
        for p, n in lv[:400]:
            extra = ""
            if key in ("imageList", "bgmList", "seList", "voiceList", "movieList", "pluginList"):
                extra = f"  file={n.get('filename', '')}" + (f" grid={n.get('horzDivCount')}x{n.get('vertDivCount')}"
                                                            if key == "imageList" else "")
                if key == "pluginList":
                    extra += f" enabled={n.get('enabled')}"
            elif key == "fontList":
                extra = (f"  {'IMAGE font (only the letters in its letterLayout exist)' if n.get('imageFontFlag') else 'TTF ' + str(n.get('ttfName') or n.get('fontName'))}"
                         f" size={n.get('fontSize')} locales={list((n.get('localeSettings') or {}).keys())}")
            elif key in ("variableList", "switchList"):
                extra = f"  initial={n.get('initialValue')}" + (f" ({n['memo']})" if n.get("memo") else "")
            lines.append(f"  #{n.get('id')} {n.get('name', '')}  @{p}{extra}")
        if len(lv) > 400:
            lines.append(f"  ... {len(lv) - 400} more")
        lines.append("")
    (v / "overview.txt").write_text("\n".join(lines), encoding="utf-8")
    uses = text_uses(doc)
    tl = []
    for p, n in leaves(doc, "textList"):
        t = n.get("text") if isinstance(n.get("text"), dict) else {}
        u = uses.get(n.get("id"), [])
        tl.append(f"#{n.get('id')} {n.get('name', '')}  @{p}  font={n.get('fontId')}" +
                  (f"  shown in {len(u)} message window(s), width {u[0].get('width')}" if u else ""))
        for loc, s in t.items():
            tl.append(f"  [{loc}] " + str(s).replace("\n", "\\n"))
    (v / "texts.txt").write_text("\n".join(tl), encoding="utf-8")
    for key, sub in (("objectList", "objects"), ("sceneList", "scenes")):
        for p, n in leaves(doc, key):
            f = v / sub / f"{n.get('id', 0):04d}_{_safe(n.get('name', ''))}.json"
            f.write_text(f"// {key[:-4]} #{n.get('id')} {n.get('name', '')} = JSON pointer {p}\n" +
                         json.dumps(n, ensure_ascii=False, indent=1), encoding="utf-8")
    sc = scripts(doc)
    (v / "scripts.js").write_text("\n\n".join(f"// ==== {s['owner'] or 'script'} @{s['pointer']}\n{s['code']}"
                                              for s in sc), encoding="utf-8")
    log(f"Views for Qwen: {len(leaves(doc, 'objectList'))} objects, {len(leaves(doc, 'sceneList'))} scenes, "
        f"{len(leaves(doc, 'textList'))} texts, {len(sc)} embedded scripts in {VIEWS}/")
    return v


def summary_block(project_dir):
    """A short block for Qwen's system prompt."""
    try:
        doc = load_project(project_dir)
    except Exception as e:  # noqa: BLE001
        return f"Pixel Game Maker MV project: not readable yet ({str(e)[:120]}); click Prepare."
    langs, main = languages(doc)
    meta = crypto_meta(project_dir)
    pls = plugins(Path(project_dir).name, doc=doc)
    parts = [f"This game's project: {len(leaves(doc, 'objectList'))} objects, {len(leaves(doc, 'sceneList'))} scenes, "
             f"{len(leaves(doc, 'textList'))} texts, languages {', '.join(langs)} (main {main}), screen "
             f"{doc.get('screenWidth')}x{doc.get('screenHeight')}. Files are "
             + ("decrypted for modding (they're re-encrypted on export: just write plain files)."
                if meta.get("encrypted") else "not encrypted.")]
    if pls:
        parts.append("Plugins: " + "; ".join(f"{p['name']} ({'ON' if p['on'] else 'off'}"
                                             + (", file missing" if p["missing"] else "") + ")" for p in pls[:40]))
    imgf = [n for _, n in leaves(doc, "fontList") if n.get("imageFontFlag")]
    if imgf:
        parts.append("IMAGE FONTS (bitmap letters): " + ", ".join(f"#{n.get('id')} {n.get('name')}" for n in imgf[:10])
                     + ". They can only show the letters in their letterLayout: new text in another language needs a "
                       "font that has those letters (switch the font's localeSettings for that locale to a TTF).")
    return "\n".join(parts)


# --- plugins -------------------------------------------------------------------------------------------------------
INFO_JS = r"""
const vm = require('vm'); const fs = require('fs');
const code = fs.readFileSync(process.argv[2], 'utf8');
const stub = new Proxy(function(){}, {get: (t, k) => k === Symbol.toPrimitive ? (() => '') : stub, apply: () => stub});
const ctx = {Agtk: stub, cc: stub, jsb: stub, console: {log(){}}, Math, JSON, Date, Array, Object, String, Number};
let out = {};
try {
  const obj = vm.runInNewContext(code, ctx, {timeout: 2000});
  for (const c of ['name', 'description', 'author', 'help', 'parameter', 'actionCommand', 'linkCondition']) {
    try { const v = obj.getInfo(c); out[c] = (typeof v === 'string' || Array.isArray(v)) ? v : null; } catch (e) {}
  }
  try { if (obj.setLocale) { obj.setLocale('en_US'); for (const c of ['name','description','help']) { const v = obj.getInfo(c); if (typeof v === 'string') out[c + '_en'] = v; } } } catch (e) {}
} catch (e) { out.error = String(e).slice(0, 300); }
process.stdout.write(JSON.stringify(out).slice(0, 200000));
"""


def plugin_info(path: Path):
    """getInfo() of a plugin: run it in a node sandbox (no require/process, 2 s), else read it from the source."""
    from . import review
    node = review._node()
    if node:
        script = Path("/tmp") / "ms_pgmm_info.js"
        script.write_text(INFO_JS, encoding="utf-8")
        # Node's permission model: the plugin can read only itself and this script; no writes, no child
        # processes, no network modules, no workers (vm alone isn't a security boundary)
        allow = [f"--allow-fs-read={script}", f"--allow-fs-read={Path(path).resolve()}"]
        for flags in (["--permission"] + allow, ["--experimental-permission"] + allow):
            try:
                r = subprocess.run([node, "--max-old-space-size=256"] + flags + [str(script), str(Path(path).resolve())],
                                   capture_output=True, text=True, timeout=10, cwd="/tmp",
                                   env={"PATH": "/usr/bin:/bin"})
            except (subprocess.TimeoutExpired, OSError):
                break
            if r.returncode != 0 and re.search(r"bad option|unknown option", r.stderr or "", re.I):
                continue                                  # an older Node: try its flag name
            try:
                info = json.loads(r.stdout or "{}")
            except ValueError:
                info = {}
            if info and not info.get("error"):
                return info
            break
    code = Path(path).read_text(encoding="utf-8", errors="replace")
    info = {}
    for cat in ("name", "description", "author", "help"):
        m = re.search(r"""['"]%s['"]\s*\)?\s*(?:\)|:)?\s*(?:\{?\s*return)\s*(['"`])(.*?)(?<!\\)\1""" % cat, code, re.S)
        if m:
            info[cat] = m.group(2).replace("\\n", "\n")[:20000]
    return info


def _plugin_file(game, root_rel_, filename):
    fn = (filename or "").replace("\\", "/")
    for base in (Path(game) / root_rel_, Path(game)):
        f = base / fn
        if fn and f.exists():
            return f
    return None


def plugins(project, doc=None):
    """The game's plugins in the shape the plugin tools use (same keys as rpgm_plugins.scan)."""
    from . import projects
    p = projects.pdir(project)
    doc = doc if doc is not None else load_project(p)
    game, mod = p / "game", p / "mod" / "files"
    rr = root_rel(game)
    out = []
    orig_ids = set()
    try:
        orig_ids = {n.get("id") for _, n in leaves(load_project(p, current=False), "pluginList")}
    except Exception:  # noqa: BLE001
        pass
    for i, (ptr, n) in enumerate(leaves(doc, "pluginList")):
        fn = n.get("filename", "")
        f = _plugin_file(mod, rr, fn) or _plugin_file(game, rr, fn)
        code = f.read_text(encoding="utf-8", errors="replace") if f else ""
        info = {}
        cache = p / "work" / "pgmmv" / "plugin_info" / f"{_safe(n.get('name') or fn)}.json"
        if f:
            st = f.stat()
            stamp = f"{st.st_size}:{st.st_mtime_ns}"
            if cache.exists():
                c = json.loads(cache.read_text(encoding="utf-8"))
                info = c["info"] if c.get("stamp") == stamp else {}
            if not info:
                info = plugin_info(f)
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"stamp": stamp, "info": info}, ensure_ascii=False), encoding="utf-8")
        name = n.get("name") or Path(fn).stem
        params = n.get("paramValueJson")
        hdr = {"help": info.get("help_en") or info.get("help") or "", "desc": info.get("description_en") or
               info.get("description") or "", "author": info.get("author") or "", "url": "", "target": "PGMMV",
               "params": [{"name": str(x.get("name", x.get("id"))), "text": "", "desc": str(x.get("type", "")),
                           "default": x.get("defaultValue")} for x in info.get("parameter") or [] if isinstance(x, dict)],
               "commands": [{"name": str(x.get("name", "")), "text": "", "desc": str(x.get("description", "")),
                             "args": [{"name": str(a.get("name", ""))} for a in x.get("parameter") or []
                                      if isinstance(a, dict)]}
                            for x in (info.get("actionCommand") or []) + (info.get("linkCondition") or [])
                            if isinstance(x, dict)],
               "base": [], "order_after": [], "order_before": []}
        from . import rpgm_plugins
        out.append({"order": i + 1, "name": name, "id": n.get("id"), "pointer": ptr, "on": bool(n.get("enabled")),
                    "description": hdr["desc"], "params": params if isinstance(params, dict) else {"values": params},
                    "file": str(f.relative_to(p)) if f else "", "missing": f is None,
                    "added_by_mod": n.get("id") not in orig_ids or bool(f and mod in f.parents),
                    "obfuscated": bool(code) and rpgm_plugins.obfuscated(code), "family": "", "family_note": "",
                    "header": hdr, "size": len(code), "filename": fn})
    return out


# --- crash scan ------------------------------------------------------------------------------------------------------
AGTK_NS = {"version", "log", "reset", "settings", "plugins", "objects", "objectInstances", "objectActions",
           "actionCommands", "scenes", "sceneInstances", "layers", "variables", "switches", "texts", "fonts", "images",
           "bgms", "ses", "voices", "movies", "controllers", "constants", "portals", "tilesets", "animations",
           "databases", "playerCharacters", "playerCharacter", "ui", "slopes", "particles", "isFunction"}


def lint(project_dir, log=print):
    """-> list of problems (strings) in what the mod changed."""
    from . import review
    project_dir = Path(project_dir)
    probs = []
    try:
        doc = load_project(project_dir)
    except Exception as e:  # noqa: BLE001
        return [f"project.json doesn't load with the mod's changes: {e}"]
    try:
        orig = load_project(project_dir, current=False)
    except Exception:  # noqa: BLE001
        orig = {}
    name = project_dir.name
    node = review._node()
    # plugins
    for pl in plugins(name, doc):
        if pl["on"] and pl["missing"]:
            probs.append(f"plugin {pl['name']} is enabled in pluginList but its file {pl['filename']} doesn't exist")
        if pl["added_by_mod"] and pl["file"]:
            code = (project_dir / pl["file"]).read_text(encoding="utf-8", errors="replace")
            if "getInfo" not in code:
                probs.append(f"plugin {pl['name']}: no getInfo function (the player discards plugins without it)")
            if not re.match(r"\s*(?://[^\n]*\n|/\*.*?\*/|\s)*\(?\s*function", code, re.S):
                probs.append(f"plugin {pl['name']}: a plugin file must be ONE expression that returns the plugin object, "
                             "like (function(){ var p = {}; ... return p; })()")
            if node:
                r = subprocess.run([node, "--check", str(project_dir / pl["file"])], capture_output=True, text=True)
                if r.returncode:
                    probs.append(f"plugin {pl['name']}: JavaScript syntax error: {r.stderr.strip()[-400:]}")
            probs += _agtk_names(code, f"plugin {pl['name']}")
    # embedded scripts the mod added or changed
    old = {s["pointer"]: s["code"] for s in scripts(orig)} if orig else {}
    tmp = project_dir / "work" / "pgmmv" / "lint"
    tmp.mkdir(parents=True, exist_ok=True)
    for s in scripts(doc):
        if old.get(s["pointer"]) == s["code"]:
            continue
        where = f"script at {s['pointer']}" + (f" ({s['owner']})" if s["owner"] else "")
        if node:
            f = tmp / "s.js"
            f.write_text("(function(objectId, instanceId, actionId, commandId, isCommonAction, sceneId){\n" + s["code"]
                         + "\n});\n", encoding="utf-8")
            r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
            if r.returncode:
                probs.append(f"{where}: JavaScript syntax error: {r.stderr.strip()[-300:]}")
        probs += _agtk_names(s["code"], where)
    # references to things that don't exist
    ids = {k: {n.get("id") for _, n in leaves(doc, k)} for k in ("textList", "fontList", "imageList", "objectList",
                                                                  "sceneList", "seList", "bgmList", "voiceList")}
    refkeys = {"textId": "textList", "fontId": "fontList", "imageId": "imageList", "objectId": "objectList",
               "sceneId": "sceneList", "seId": "seList", "bgmId": "bgmList", "voiceId": "voiceList"}
    old_vals = {p: v for p, k, v in walk_json(orig) if k in refkeys} if orig else {}
    for p, k, v in walk_json(doc):
        if k in refkeys and isinstance(v, int) and v > 0 and old_vals.get(p) != v and v not in ids[refkeys[k]]:
            probs.append(f"{p} = {v}: there is no {refkeys[k][:-4]} with id {v}")
    for key in ("textList", "fontList", "imageList", "objectList", "sceneList", "pluginList", "variableList",
                "switchList"):
        seen = {}
        for p, n in leaves(doc, key):
            i = n.get("id")
            if i in seen:
                probs.append(f"{key}: id {i} is used twice ({seen[i]} and {p}); new entries need a new id")
            seen[i] = p
    # files the mod points at
    rr = root_rel(project_dir / "game")
    for key in ("imageList", "bgmList", "seList", "voiceList", "movieList"):
        old_files = {n.get("id"): n.get("filename") for _, n in leaves(orig, key)} if orig else {}
        for p, n in leaves(doc, key):
            fn = n.get("filename")
            if fn and old_files.get(n.get("id")) != fn:
                if not (_plugin_file(project_dir / "mod" / "files", rr, fn) or _plugin_file(project_dir / "game", rr, fn)):
                    probs.append(f"{key} #{n.get('id')} {n.get('name', '')}: file {fn} doesn't exist (put it in "
                                 f"mod/files/{(rr + '/') if rr else ''}{fn})")
                if key != "imageList" and fn and not fn.lower().endswith(".ogg"):
                    probs.append(f"{key} #{n.get('id')}: {fn}: sounds must be .ogg in Pixel Game Maker MV")
    return probs


def _agtk_names(code, where):
    bad = sorted({m for m in re.findall(r"\bAgtk\.([A-Za-z_]\w*)", code) if m not in AGTK_NS})
    return [f"{where}: Agtk.{m} doesn't exist in the Pixel Game Maker MV API (look it up: DOCS Agtk)"
            for m in bad]


# --- the cloud-test hook -----------------------------------------------------------------------------------------
HOOK_PLUGIN = r"""(function() {
  // Mod Studio test hook (only in the cloud-test copy of the game)
  var P = {};
  var PATHS = __PATHS__, SECS = __SECS__, WALL = __WALL__;
  var S = {t0: Date.now(), frames: 0, marks: [], done: false, fps: 0, steps: [], at: 0, waitUntil: 0, beat: 0,
           errors: [], wrapped: false, keys: 0};
  function write(name, text) {
    for (var i = 0; i < PATHS.length; i++) {
      try { if (jsb.fileUtils.writeStringToFile(text, PATHS[i] + name)) return true; } catch (e) {}
    }
    try { return jsb.fileUtils.writeStringToFile(text, jsb.fileUtils.getWritablePath() + name); } catch (e) {}
    return false;
  }
  function sceneName() {
    try {
      var si = Agtk.sceneInstances.getCurrent();
      if (!si) return "";
      var sc = Agtk.scenes.get(si.sceneId);
      return (sc ? sc.name : "") + " (#" + si.sceneId + ")";
    } catch (e) { return "?"; }
  }
  function body() {
    return "MARKS: " + S.marks.join(" | ") + "\nDRAWS: " + S.frames + "\nFRAME: " + S.frames + "\nFPS: " +
      Math.round(S.fps) + "\nROOM: " + sceneName() + "\n" + (S.errors.length ? "ERRORS: " + S.errors.join(" || ") + "\n" : "");
  }
  function finish(kind, msg) {
    if (S.done) return;
    S.done = true;
    var txt = kind + (msg ? " " + msg : "") + "\n" + body();
    var ok = write("ms_test_result.txt", txt);
    try { Agtk.log("[MS_TEST_RESULT] " + txt.replace(/\n/g, " ||| ")); } catch (e) {}   // a second channel
    return ok;
  }
  function err(where, e) {
    var m = where + ": " + (e && e.stack ? (e.message + " @ " + String(e.stack).split("\n")[0]) : String(e));
    S.errors.push(m);
    finish("CRASH", m);
  }
  function wrapPlugins() {
    S.wrapped = true;
    try {
      for (var i = 0; i < Agtk.plugins.length; i++) {
        (function(pl, idx) {
          if (!pl || pl === P) return;
          var nm = "plugin #" + idx;
          try { nm = "plugin " + pl.getInfo("name"); } catch (e) {}
          ["update", "execActionCommand", "execLinkCondition"].forEach(function(fn) {
            if (typeof pl[fn] !== "function") return;
            var orig = pl[fn];
            pl[fn] = function() {
              try { return orig.apply(pl, arguments); } catch (e) { err(nm + "." + fn, e); throw e; }
            };
          });
        })(Agtk.plugins[i], i);
      }
    } catch (e) {}
  }
  function findId(list, x) { return typeof x === "number" ? x : list.getIdByName(String(x)); }
  var ms = {
    mark: function(s) { S.marks.push(String(s)); },
    wait: function(sec) { S.steps.push({wait: sec}); },
    step: function(fn) { S.steps.push({fn: fn}); },
    key: function(k) { S.steps.push({key: k}); },
    scene: function() { return sceneName(); },
    frames: function() { return S.frames; },
    switchOn: function(x) { var s = Agtk.switches.get(findId(Agtk.switches, x)); return s ? s.getValue() : null; },
    setSwitch: function(x, v) { var s = Agtk.switches.get(findId(Agtk.switches, x)); if (!s) throw new Error("no switch " + x); s.setValue(!!v); },
    variable: function(x) { var s = Agtk.variables.get(findId(Agtk.variables, x)); return s ? s.getValue() : null; },
    setVariable: function(x, v) { var s = Agtk.variables.get(findId(Agtk.variables, x)); if (!s) throw new Error("no variable " + x); s.setValue(v); },
    expect: function(cond, msg) { if (!cond) finish("FAIL", msg || "expectation failed"); },
    pass: function(msg) { if (msg) S.marks.push(String(msg)); finish("OK", ""); },
    fail: function(msg) { finish("FAIL", msg || "failed"); }
  };
  P.getInfo = function(c) {
    if (c === "name") return "MS_Test"; if (c === "description") return "Mod Studio test hook";
    if (c === "author") return "Mod Studio"; if (c === "help") return "";
    if (c === "internal") return {}; if (c === "parameter" || c === "actionCommand" || c === "linkCondition") return [];
    return null;
  };
  P.initialize = function() {
    try {
      (function(ms) {
        __SCENARIO__
      })(ms);
    } catch (e) { err("test script", e); }
  };
  P.finalize = function() {}; P.setParamValue = function() {}; P.setInternal = function() {}; P.call = function() {};
  P.setLocale = function() {};
  P.update = function(dt) {
    if (S.done) return;
    if (!S.wrapped) wrapPlugins();
    S.frames += 1;
    if (dt > 0) S.fps = S.fps ? S.fps * 0.9 + 0.1 / dt : 1 / dt;
    var now = (Date.now() - S.t0) / 1000;
    if (now - S.beat >= 1) { S.beat = now; write("ms_test_beat.txt", body()); }
    if (now > WALL) { finish("SLOW", S.frames + " frames in " + Math.round(now) + " s"); return; }
    if (now < S.waitUntil) return;
    while (S.at < S.steps.length) {
      var st = S.steps[S.at++];
      try {
        if (st.wait) { S.waitUntil = now + st.wait; return; }
        if (st.key) { S.keys += 1; write("ms_test_keys_" + S.keys + ".txt", String(st.key)); S.waitUntil = now + 1.5; return; }
        if (st.fn) { st.fn(ms); if (S.done) return; }
      } catch (e) { err("test step " + S.at, e); return; }
    }
    if (now >= SECS) finish("OK", "");
  };
  return P;
})()
"""


def hook_paths(run: Path):
    p = str(Path(run).resolve()).replace("\\", "/").rstrip("/") + "/"
    return [p, "Z:" + p]


def inject_hook(project_dir, run: Path, scenario_js, seconds, wall=None, log=print):
    """Add the MS_Test plugin to the test copy: its file, and an enabled entry in pluginList."""
    run = Path(run)
    rel = project_rel(run)
    if not rel:
        raise RuntimeError("no data/project.json in the test copy")
    pj = run / rel
    raw = pj.read_bytes()
    doc = json.loads(read_plain(pj, project_dir=project_dir).decode("utf-8-sig"))
    secs = max(5, int(float(seconds)))
    code = (HOOK_PLUGIN.replace("__PATHS__", json.dumps(hook_paths(run))).replace("__SECS__", str(secs))
            .replace("__WALL__", str(int(wall or secs + 50))).replace("__SCENARIO__", scenario_js or "// just run"))
    lv = leaves(doc, "pluginList")
    style = lv[0][1] if lv else {}
    fn_dir = str(Path(style.get("filename", "plugins/x.js")).parent).replace("\\", "/") if style else "plugins"
    fn = (fn_dir + "/" if fn_dir not in ("", ".") else "") + "MS_Test.js"
    rr = root_rel(run)
    f = (run / rr / fn) if rr else run / fn
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        f.unlink()
    f.write_text(code, encoding="utf-8")
    new_id = max([n.get("id", 0) for _, n in walk_json_ids(doc.get("pluginList") or [])] + [0]) + 1
    entry = {"id": new_id, "name": "MS_Test", "folder": False, "filename": fn, "srcFilename": "", "enabled": True,
             "internalJson": style.get("internalJson", {}) if not isinstance(style.get("internalJson"), str) else "{}",
             "paramValueJson": style.get("paramValueJson", []) if not isinstance(style.get("paramValueJson"), str)
             else "[]"}
    if isinstance(style.get("internalJson"), (dict, list)):
        entry["internalJson"] = {}
    if isinstance(style.get("paramValueJson"), (dict, list)):
        entry["paramValueJson"] = [] if isinstance(style.get("paramValueJson"), list) else {}
    doc.setdefault("pluginList", []).append(entry)
    from . import projects
    text = projects.dump_data(doc, raw[:2000].decode("utf-8", errors="replace") if not pgmm_crypto.is_encrypted(raw)
                              else "", rel)
    pj.unlink()
    data = text.encode("utf-8")
    if pgmm_crypto.is_encrypted(raw):
        data = pgmm_crypto.encrypt(data, game_key(project_dir))
    pj.write_bytes(data)
    log(f"added the test hook plugin ({fn}, plugin id {new_id}) to the test copy")
    return f


def walk_json_ids(nodes):
    for n in nodes or []:
        if isinstance(n, dict):
            yield None, n
            if n.get("children"):
                yield from walk_json_ids(n["children"])


def player_path():
    """The open-source Linux player with the decoder (nosini/PGMMV-decrypt), installed by install_testing.sh."""
    from . import config
    cands = [os.environ.get("MODSTUDIO_PGMMV_PLAYER", ""), str(config.TOOLS / "pgmmv-player" / "bin" / "pgmmv-player")]
    cands += [str(p) for p in (config.TOOLS / "pgmmv-player").glob("*/bin/pgmmv-player")] if (config.TOOLS / "pgmmv-player").exists() else []
    for c in cands:
        if c and Path(c).exists() and os.access(c, os.X_OK):
            return c
    return None


def player_exe(run: Path):
    for f in sorted(Path(run).rglob("*.exe"), key=lambda f: len(f.parts)):
        if f.name.lower() in ("player.exe", "game.exe") or (f.parent / "Resources" / "data").exists():
            return f
    return None


# --- fonts: missing letters and pixel widths ----------------------------------------------------------------------
def font_setting(font, locale=None):
    ls = font.get("localeSettings") or {}
    for k in (locale, (locale or "")[:2]):
        if k and isinstance(ls.get(k), dict):
            return dict(font, **ls[k])
    return font


def font_problems(doc, translated):
    """translated: {textId: new text}. Image fonts can only draw the letters in their letterLayout."""
    langs, main = languages(doc)
    fonts = {n.get("id"): n for _, n in leaves(doc, "fontList")}
    texts = {n.get("id"): n for _, n in leaves(doc, "textList")}
    missing = {}
    for tid, t in translated.items():
        n = texts.get(tid)
        f = fonts.get((n or {}).get("fontId"))
        if not f:
            continue
        for loc in langs:
            fs = font_setting(f, loc)
            if not fs.get("imageFontFlag"):
                continue
            have = set((fs.get("letterLayout") or "").replace("\n", "").replace("\r", ""))
            from . import protect
            letters = set(protect.RX.sub("", t)) - {" ", "\n", "\t", "　"}
            miss = letters - have
            if miss:
                m = missing.setdefault((f.get("id"), f.get("name"), loc), [set(), 0])
                m[0] |= miss
                m[1] += 1
    return [f"image font #{fid} {fname} ({loc}) has no letters for {''.join(sorted(m))[:60]!r}, used in {n} "
            f"translated text(s): those letters won't show. Give the font a TTF for {loc} (fontList → localeSettings) "
            "or edit its letter image" for (fid, fname, loc), (m, n) in missing.items()]


def _ttf_path(project_dir, fs):
    """The player loads "fonts/" + fontName (+ .ttf / .ttc) from the game's Resources folder."""
    game = Path(project_dir) / "game"
    root = find_root(game) or game
    for name in (fs.get("fontName"), fs.get("ttfName")):
        if not name:
            continue
        stem = re.sub(r"(?i)\.(ttf|ttc|otf)$", "", name)
        for base in (Path(project_dir) / "out" / root_rel(game), Path(project_dir) / "mod" / "files" / root_rel(game),
                     root):
            for cand in (base / "fonts" / name, base / "fonts" / (stem + ".ttf"), base / "fonts" / (stem + ".ttc")):
                if cand.exists() and cand.is_file():
                    return cand
    return None


def replacement_font(project_dir, settings, texts):
    """The TTF that replaces image fonts: the font chosen on the Translate tab, else a clean default (a CJK one when
    the translation is in Chinese / Japanese / Korean)."""
    from . import fonts
    fs = fonts.settings(settings)
    main, fb = fonts.resolve_font(fs.get("font"), project_dir), fonts.resolve_font(fs.get("fallback"), project_dir)
    dm, dfb = fonts.default_fonts(project_dir)
    if fonts.looks_cjk(texts):
        return fb or (Path(dfb) if dfb else None)
    return main or (Path(dm) if dm else None)


def fix_image_fonts(project_dir, doc, translated, out_root: Path, font_file, log=print):
    """Image (bitmap) fonts without the letters the translation needs get switched to a TTF font, copied into
    Resources/fonts/. The player draws text with a font's main setting and loads "fonts/" + fontName. -> written
    paths (relative to out_root's game folder)."""
    langs, main = languages(doc)
    fonts_ = {n.get("id"): n for _, n in leaves(doc, "fontList")}
    texts = {n.get("id"): n for _, n in leaves(doc, "textList")}
    from . import protect
    need = {}
    for tid, t in translated.items():
        f = fonts_.get((texts.get(tid) or {}).get("fontId"))
        if f and f.get("imageFontFlag"):
            have = set((f.get("letterLayout") or "").replace("\n", "").replace("\r", ""))
            miss = set(protect.RX.sub("", t)) - have - {" ", "\n", "\t", "\u3000"}
            if miss:
                need.setdefault(f.get("id"), set()).update(miss)
    if not need or not font_file:
        return []
    font_file = Path(font_file)
    stem = "MS_" + re.sub(r"[^A-Za-z0-9_-]", "", font_file.stem)[:40]
    dst = out_root / "fonts" / (stem + font_file.suffix.lower())
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(font_file, dst)
    for fid, miss in need.items():
        f = fonts_[fid]
        size = int(f.get("fontSize") or 0) or int(f.get("zenkakuWidth") or 16)
        change = {"imageFontFlag": False, "fontName": stem, "ttfName": stem, "fontSize": size, "fixedWidth": False,
                  "antialiasDisabled": bool(f.get("antialiasDisabled", size <= 16)),
                  "aliasThreshold": int(f.get("aliasThreshold") or 126)}
        f.update(change)
        for loc, setting in (f.get("localeSettings") or {}).items():
            if isinstance(setting, dict) and setting.get("imageFontFlag"):
                setting.update(change)
        log(f"  font #{fid} {f.get('name')}: an image font without {len(miss)} letter(s) the translation uses "
            f"({''.join(sorted(miss))[:30]}...): switched to the TTF {dst.name} at {size} px")
    return [dst]


def measurer(project_dir, font, locale=None, font_file=None):
    """-> fn(text) -> pixel width for this font, or None. font_file: measure with that TTF instead (the font an
    image font is switched to)."""
    from . import protect
    fs = font_setting(font, locale)
    size = int(fs.get("fontSize") or 16)
    if font_file:
        try:
            from PIL import ImageFont
            pf = ImageFont.truetype(str(font_file), size or int(fs.get("zenkakuWidth") or 16),
                                    layout_engine=ImageFont.Layout.BASIC)
            return lambda t: int(round(pf.getlength(protect.RX.sub("", t))))
        except Exception:  # noqa: BLE001
            return None
    if fs.get("imageFontFlag"):
        hw = int(fs.get("hankakuWidth") or max(1, size // 2))
        zw = int(fs.get("zenkakuWidth") or size)

        def m(t):
            t = protect.RX.sub("", t)
            return sum(hw if ord(c) < 0x2E80 or 0xFF61 <= ord(c) <= 0xFF9F else zw for c in t)
        return m
    path = _ttf_path(project_dir, fs)
    try:
        from PIL import ImageFont
        if path:
            pf = ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
            return lambda t: int(round(pf.getlength(protect.RX.sub("", t))))
        from . import fonts as F                    # the font isn't in the game folder: a stand-in of the same size
        main, fb = F.default_fonts(project_dir)
        if not main:
            return None
        pm = ImageFont.truetype(str(main), size, layout_engine=ImageFont.Layout.BASIC)
        pc = ImageFont.truetype(str(fb), size, layout_engine=ImageFont.Layout.BASIC) if fb else None
        cjk = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uff00-\uffef]")

        def m2(t):
            t = protect.RX.sub("", t)
            if pc and cjk.search(t):
                return sum(int(round((pc if cjk.match(c) else pm).getlength(c))) for c in t)
            return int(round(pm.getlength(t)))
        return m2
    except Exception:  # noqa: BLE001
        return None


def wrap_font(project_dir, rows):
    """The font most multi-line texts use, and the narrowest message window those texts appear in."""
    doc = load_project(project_dir, current=False)
    texts = {n.get("id"): n for _, n in leaves(doc, "textList")}
    fonts = {n.get("id"): n for _, n in leaves(doc, "fontList")}
    uses = text_uses(doc)
    count, widths = {}, []
    for r in rows:
        try:
            tid = json.loads(r["id"].partition("::")[2]).get("text")
        except (ValueError, AttributeError):
            continue
        n = texts.get(tid)
        if n and "\n" in (r.get("text") or ""):
            count[n.get("fontId")] = count.get(n.get("fontId"), 0) + 1
            for u in uses.get(tid, []):
                if u["kind"] == "message" and u.get("width"):
                    widths.append(int(u["width"]) - 2 * int(u.get("margin") or 10))
    if not count:
        return None
    fid = max(count, key=count.get)
    if fid not in fonts:
        return None
    langs, main = languages(doc)
    return {"font": fonts[fid], "name": fonts[fid].get("name", f"#{fid}"), "window": min(widths) if widths else None,
            "locale": main}
