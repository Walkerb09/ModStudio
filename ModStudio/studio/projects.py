"""Projects: import a game zip, analyze it, keep strings and mod files, build the full modded game zip.

Layout of projects/<name>/
  game/        unpacked game (working copy from your zip)
  uploads/     raw uploads (deleted after a successful import unless keep_upload)
  work/        tool dumps (decompiled code, string dumps)
  strings.json extracted text + translations (editable in the grid)
  mod/files/   new or replaced files, mirrored onto the game root on export (highest priority)
  mod/gml/     GameMaker code entries compiled into data.win on export
  mod/src/     source code for plugins (e.g. BepInEx C# projects)
  out/         patched files produced by the engine adapter
  exports/     finished game zips
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from collections import Counter
from pathlib import Path

from . import adapters, config

NAME_RX = re.compile(r"[^A-Za-z0-9_.-]+")
STORED_EXT = {".png", ".jpg", ".jpeg", ".ogg", ".mp3", ".m4a", ".webm", ".mp4", ".zip", ".rpa", ".pak",
              ".bik", ".bk2", ".ba2", ".bsa", ".assets", ".bundle", ".wem", ".bnk", ".7z", ".gz", ".webp"}
TEXT_EXT = {".json", ".rpy", ".txt", ".csv", ".po", ".xml", ".gml", ".yy", ".yyp", ".js", ".cs", ".lua", ".ini",
            ".psc", ".yml", ".yaml", ".tsv", ".md"}
CODE_EXT = {".js", ".cs", ".gml", ".rpy", ".lua", ".psc", ".py", ".gd", ".cpp", ".h"}
ART_EXT = {".png", ".jpg", ".jpeg", ".webp", ".dds", ".tga", ".bmp", ".psd", ".rpgmvp", ".png_", ".ktx"}


def safe_name(s):
    s = NAME_RX.sub("_", s).strip("._")
    return s[:64] or "project"


def pdir(name) -> Path:
    p = config.PROJECTS / safe_name(name)
    if not p.exists():
        raise FileNotFoundError(f"project {name} not found")
    return p


def create(name):
    p = config.PROJECTS / safe_name(name)
    for sub in ("game", "uploads", "work", "mod/files", "mod/gml", "mod/src", "mod/sprites", "out", "exports", "art", "sound"):
        (p / sub).mkdir(parents=True, exist_ok=True)
    if not (p / "project.json").exists():
        save_settings(p.name, {"name": p.name, "engine": None, "source": "", "target": "English",
                               "glossary": {}, "notes": "", "created": time.time()})
    return p.name


def list_projects():
    out = []
    for p in sorted(config.PROJECTS.iterdir()):
        if (p / "project.json").exists():
            s = settings(p.name)
            out.append({"name": p.name, "engine": s.get("engine"), "has_game": any((p / "game").iterdir())})
    return out


def settings(name):
    return json.loads((pdir(name) / "project.json").read_text())


def save_settings(name, data):
    p = config.PROJECTS / safe_name(name)
    cur = json.loads((p / "project.json").read_text()) if (p / "project.json").exists() else {}
    cur.update(data)
    (p / "project.json").write_text(json.dumps(cur, indent=2, ensure_ascii=False))
    return cur


# --- uploads (resumable, any size) -----------------------------------------
def upload_path(name, filename):
    p = pdir(name) / "uploads"
    p.mkdir(exist_ok=True)
    return p / safe_name(filename)


def upload_status(name, filename):
    f = upload_path(name, filename)
    return f.stat().st_size if f.exists() else 0


def reset_upload(name, filename):
    upload_path(name, filename).unlink(missing_ok=True)


LINK_MAX = 60 * 1024 ** 3


def link_url(url):
    """A share link -> (direct download url, headers). Google Drive, Dropbox, Hugging Face, or any public https file."""
    import urllib.parse
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("https", "http"):
        raise ValueError("paste an http(s) link")
    host = (u.hostname or "").lower()
    q = urllib.parse.parse_qs(u.query)
    hdr = {"User-Agent": "Mozilla/5.0 ModStudio"}
    if host in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        m = re.search(r"/d/([\w-]{10,})", u.path)
        fid = m.group(1) if m else (q.get("id") or [""])[0]
        if not fid:
            raise ValueError("couldn't find the file id in that Google Drive link (use the file's Share link)")
        return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", hdr
    if host.endswith("dropbox.com"):
        q["dl"] = ["1"]
        return urllib.parse.urlunparse(u._replace(query=urllib.parse.urlencode(q, doseq=True))), hdr
    if host == "huggingface.co":
        if "/blob/" in u.path:
            url = url.replace("/blob/", "/resolve/", 1)
        if config.HF_TOKEN:
            hdr["Authorization"] = f"Bearer {config.HF_TOKEN}"     # only ever sent to huggingface.co itself
        return url, hdr
    return url, hdr


def _drive_confirm(html):
    """Google Drive's "download anyway" page has a form with the real link (id, export, confirm, uuid)."""
    import html as _h
    import urllib.parse
    m = re.search(r'<form[^>]*id="download-form"[^>]*action="([^"]+)"(.*?)</form>', html, re.S) or \
        re.search(r'<form[^>]*action="(https://drive\.usercontent\.google\.com/download[^"]*)"(.*?)</form>', html, re.S)
    if not m:
        m2 = re.search(r'href="(/uc\?export=download[^"]+)"', html)
        return "https://drive.google.com" + _h.unescape(m2.group(1)) if m2 else None
    action = _h.unescape(m.group(1))
    fields = dict(re.findall(r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', m.group(2)))
    if not fields:
        fields = {k: v for v, k in re.findall(r'<input[^>]*value="([^"]*)"[^>]*name="([^"]+)"', m.group(2))}
    if not action.startswith("https://") or not fields.get("id"):
        return None
    return action + ("&" if "?" in action else "?") + urllib.parse.urlencode({k: _h.unescape(v) for k, v in fields.items()})


def _gdown(url, dest, log, cancel=None):
    """Google Drive via gdown (kept up to date with Drive's download pages). -> path or None if gdown isn't there."""
    import sys
    exe = Path(sys.executable).with_name("gdown")
    if not exe.exists():
        log("Installing gdown (Google Drive downloader) ...")
        subprocess.run(["uv", "pip", "install", "--python", sys.executable, "-q", "gdown"], capture_output=True)
        if not exe.exists():
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "gdown"], capture_output=True)
    if not exe.exists():
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    # gdown < 5.2 needs --fuzzy for share links; newer versions understand them by themselves and reject the flag
    help_txt = subprocess.run([str(exe), "--help"], capture_output=True, text=True, errors="replace").stdout
    args = [str(exe)] + (["--fuzzy"] if "--fuzzy" in help_txt else []) + [url, "-O", str(dest)]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    last, tail = 0, []
    buf = ""
    while True:
        ch = proc.stdout.read(256)
        if not ch:
            break
        buf += ch
        parts = re.split(r"[\r\n]", buf)
        buf = parts.pop()
        for line in parts:
            line = line.strip()
            if line:
                tail = (tail + [line])[-6:]
                if time.time() - last > 3 and ("%" in line or "Downloading" in line or "To:" in line):
                    log("  " + line[-120:])
                    last = time.time()
        if cancel is not None and cancel.is_set():
            proc.kill()
            raise RuntimeError("cancelled")
    if proc.wait() != 0 or not dest.exists() or dest.stat().st_size == 0:
        raise RuntimeError("Google Drive download failed: " + " | ".join(tail)[-400:] + " (check the file's sharing is "
                           "'Anyone with the link')")
    return dest


def download_link(name, url, log=print, cancel=None, opener=None):
    """Download a game archive from a share link straight onto the instance (datacenter speed), then import it."""
    import urllib.parse
    import urllib.request
    from . import web
    direct, hdr = link_url(url)
    web.check_url(direct)
    if opener is None and "google.com" in (urllib.parse.urlparse(direct).hostname or ""):
        dst = upload_path(name, "gdrive_download.zip")
        log("Downloading from Google Drive (with gdown) ...")
        t0 = time.time()
        got = _gdown(url, dst, log, cancel)
        if got:
            n = got.stat().st_size
            log(f"Downloaded {n / 1e9:.2f} GB in {int(time.time() - t0)} s")
            return import_source(name, got, log)
        log("gdown isn't available; trying a direct download ...")
    req = urllib.request.Request(direct)
    for k, v in hdr.items():
        if k == "Authorization":
            req.add_unredirected_header(k, v)     # never forwarded to a redirect's host
        else:
            req.add_header(k, v)
    log(f"Downloading from {urllib.parse.urlparse(direct).hostname} ...")
    op = opener or urllib.request.build_opener(web._SafeRedirect)
    r = op.open(req, timeout=60)
    ctype = (r.headers.get("Content-Type") or "").lower()
    host = (urllib.parse.urlparse(direct).hostname or "")
    if "text/html" in ctype and ("google.com" in host or "googleusercontent" in host):
        nxt = _drive_confirm(r.read(400_000).decode("utf-8", "replace"))   # big files: "can't scan for viruses" page
        r.close()
        if nxt:
            log("Google Drive asked to confirm the download of a large file; confirming ...")
            web.check_url(nxt)
            r = op.open(urllib.request.Request(nxt, headers={"User-Agent": hdr["User-Agent"]}), timeout=60)
            ctype = (r.headers.get("Content-Type") or "").lower()
        else:
            raise RuntimeError("Google Drive sent a page instead of the file. Check the file's sharing is 'Anyone "
                               "with the link' (not Restricted), and that the link is to the zip file, not a folder")
    cd = r.headers.get("Content-Disposition") or ""
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', cd)
    fname = urllib.parse.unquote(m.group(1)) if m else Path(urllib.parse.urlparse(r.geturl()).path).name
    if "text/html" in ctype:
        r.close()
        raise RuntimeError("the link opened a web page, not the file. For Google Drive set sharing to 'Anyone with "
                           "the link'; for Dropbox use the file's share link; for other sites use the direct download link")
    fname = safe_name(fname or "game.zip")
    if not fname.lower().endswith((".zip", ".7z", ".rar")):
        fname += ".zip"
    total = int(r.headers.get("Content-Length") or 0)
    dst = upload_path(name, fname)
    tmp = dst.with_name(dst.name + ".part")
    n, t0, last = 0, time.time(), 0
    with r, open(tmp, "wb") as f:
        while True:
            if cancel is not None and cancel.is_set():
                raise RuntimeError("cancelled")
            b = r.read(8 << 20)
            if not b:
                break
            n += len(b)
            if n > LINK_MAX:
                raise RuntimeError("that download is over 60 GB")
            f.write(b)
            if time.time() - last > 3:
                last = time.time()
                rate = n / 1e6 / max(0.1, time.time() - t0)
                log(f"  {n / 1e9:.2f}" + (f" / {total / 1e9:.2f}" if total else "") + f" GB · {rate:.0f} MB/s")
    if total and n != total:
        raise RuntimeError(f"the download stopped early ({n} of {total} bytes); try again")
    os.replace(tmp, dst)
    log(f"Downloaded {fname} ({n / 1e9:.2f} GB in {int(time.time() - t0)} s)")
    return import_source(name, dst, log)


def write_chunk(name, filename, offset, stream, length):
    f = upload_path(name, filename)
    mode = "r+b" if f.exists() else "wb"
    with open(f, mode) as fh:              # chunks arrive in parallel: never truncate here (reset_upload starts over)
        fh.seek(offset)
        left = length
        while left > 0:
            buf = stream.read(min(8 << 20, left))
            if not buf:
                break
            fh.write(buf)
            left -= len(buf)
        fh.flush()                         # a chunk cut off mid-way is found and re-sent by the checksum pass
        os.fsync(fh.fileno())              # on disk before we say "ok", so a restart can't lose an acknowledged chunk
    return f.stat().st_size


# --- import ----------------------------------------------------------------
def _strip_single_root(game: Path):
    """If the zip had one top folder (MyGame/...), lift its contents up so game/ is the game root."""
    for _ in range(4):                     # zips often wrap the game in several folders (Project/EmptyProject/...)
        items = [i for i in game.iterdir() if i.name not in ("__MACOSX", ".DS_Store")]
        if not (len(items) == 1 and items[0].is_dir()):
            return
        top = items[0]
        tmp = game.parent / "_lift"
        shutil.rmtree(tmp, ignore_errors=True)
        top.rename(tmp)
        shutil.rmtree(game)
        tmp.rename(game)


def extract_7z(src, dest, log=print):
    """Extract with 7-Zip into dest; anything that would land outside dest, and every symlink, is removed."""
    exe = next((shutil.which(x) for x in ("7z", "7zz", "7za") if shutil.which(x)), None)
    if not exe:
        raise RuntimeError("this archive needs 7-Zip and it isn't installed (apt-get install -y p7zip-full)")
    r = subprocess.run([exe, "x", "-y", "-bd", "-bb0", f"-o{dest}", str(src)], capture_output=True, text=True,
                       errors="replace")
    root = Path(dest).resolve()
    removed = 0
    for f in list(Path(dest).rglob("*")):
        if f.is_symlink() or not str(f.resolve()).startswith(str(root)):
            f.unlink(missing_ok=True)
            removed += 1
    if removed:
        log(f"  removed {removed} link(s) that pointed outside the game folder")
    if r.returncode not in (0, 1):                  # 1 = warnings (e.g. a few skipped files)
        tail = " ".join((r.stdout + r.stderr).strip().splitlines()[-4:])[:400]
        raise RuntimeError(f"7-Zip couldn't extract it: {tail}. If it says 'Data Error' or 'CRC Failed', the upload "
                           "is damaged: delete it and upload again")
    n = sum(1 for _ in Path(dest).rglob("*"))
    log(f"  7-Zip extracted {n} files/folders" + (" (with warnings)" if r.returncode == 1 else ""))


def import_source(name, src: Path, log, keep_upload=False, restoring=False):
    """src: a .zip file or a folder already on the machine. A new upload's original zip is also kept in the private
    backup repo (originals/<project>/), so a new instance can restore the untouched game."""
    p = pdir(name)
    final = p / "game"
    game = p / "game.importing"       # extract beside the current game and swap only when it all worked:
    shutil.rmtree(game, ignore_errors=True)   # a failed import must never leave the project empty
    game.mkdir()
    try:
        if src.is_dir():
            log(f"Copying folder {src} ...")
            shutil.copytree(src, game, dirs_exist_ok=True)
        else:
            log(f"Unzipping {src.name} ({src.stat().st_size / 1e9:.2f} GB) ...")
            try:
                if src.suffix.lower() in (".7z", ".rar"):
                    raise zipfile.BadZipFile("not a zip")
                with zipfile.ZipFile(src) as z:
                    members = z.infolist()
                    root = game.resolve()
                    for i, m in enumerate(members):
                        target = (game / m.filename).resolve()
                        if not str(target).startswith(str(root)):  # zip-slip guard
                            continue
                        z.extract(m, game)
                        if i % 2000 == 0:
                            log(f"  {i}/{len(members)} files")
            except (zipfile.BadZipFile, NotImplementedError, zipfile.LargeZipFile) as e:
                log(f"Python's unzip can't read this archive ({str(e)[:120]}); using 7-Zip instead "
                    "(handles Deflate64, big Windows zips, .7z and .rar)")
                shutil.rmtree(game)
                game.mkdir()
                extract_7z(src, game, log)
    except BaseException:
        shutil.rmtree(game, ignore_errors=True)
        log("The import failed: the game that was there before is unchanged and the upload is kept.")
        raise
    shutil.rmtree(final, ignore_errors=True)
    game.rename(final)
    game = final
    if not src.is_dir():
        had = settings(name).get("original_backup")
        if not restoring and had and config.HF_SYNC_REPO and config.HF_TOKEN:
            log(f"Note: this project already has an original game backed up ({had.get('at', '')}). It was NOT "
                "replaced. If this upload is the real untouched game, click 'Back up the original' to replace it.")
        if not restoring and not had and config.HF_SYNC_REPO and config.HF_TOKEN:
            keep = p / "work" / "original_upload.zip"   # kept until it's safely in the backup repo
            keep.parent.mkdir(parents=True, exist_ok=True)
            if src.parent == p / "uploads" and not keep_upload:
                shutil.move(str(src), keep)
            else:
                shutil.copy2(src, keep)
            start_job("original_backup", name, lambda j: backup_original(name, j.log, keep, delete_after=True))
        elif not keep_upload and src.parent == p / "uploads":
            src.unlink()
    _strip_single_root(game)
    for sub in ("out",):
        shutil.rmtree(p / sub, ignore_errors=True)
        (p / sub).mkdir()
    sj = p / "strings.json"
    if sj.exists():
        # translations are never thrown away on import: a copy is kept, and the next Extract keeps every
        # translation whose original line is unchanged (a re-import of the same game keeps them all)
        bk = p / "work" / "strings_backups"
        bk.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sj, bk / f"strings-{time.strftime('%Y%m%d-%H%M%S')}.json")
        for old_f in sorted(bk.glob("strings-*.json"))[:-10]:
            old_f.unlink()
    log("Imported. Analyzing ...")
    return analyze(name, log)


# --- analysis --------------------------------------------------------------
ENGINE_HINTS = [
    ("*.uproject", "Unreal Engine project"), ("*.pak", "Unreal Engine (pak). Export .locres to CSV with UnrealLocres, then use Generic"),
    ("*.pck", "Godot (pck). Extract with gdsdecomp/GDRE, then use Generic for .csv/.po"),
    ("project.godot", "Godot project (use Generic for .csv/.po translations)"),
    ("*.rvdata2", "RPG Maker VX Ace (convert to JSON first, e.g. with rvpacker)"),
    ("*.rgss3a", "RPG Maker VX Ace archive"), ("UnityPlayer.dll", "Unity"),
    ("*.esp", "Bethesda plugin"), ("*.ba2", "Bethesda archive (Fallout 4/Starfield)"),
    ("*.bsa", "Bethesda archive (Skyrim/Oblivion)"), ("data.win", "GameMaker compiled"), ("*.yyp", "GameMaker Studio 2 project"),
    ("*.rpa", "Ren'Py archive"), ("package.nw", "NW.js (often RPG Maker MV)"), ("*.love", "LÖVE (Lua)"),
]


def analyze(name, log=print):
    p = pdir(name)
    game = p / "game"
    by_ext, sizes = Counter(), Counter()
    total, nfiles = 0, 0
    for f in game.rglob("*"):
        if f.is_file():
            ext = f.suffix.lower() or "(none)"
            sz = f.stat().st_size
            by_ext[ext] += 1
            sizes[ext] += sz
            total += sz
            nfiles += 1
    try:                                       # a game packed inside its .exe (Enigma Virtual Box, NW.js, installers)
        from . import exe_unpack
        if exe_unpack.unpack_game(p, log):
            by_ext, sizes, total, nfiles = Counter(), Counter(), 0, 0
            for f in game.rglob("*"):
                if f.is_file():
                    ext = f.suffix.lower() or "(none)"
                    sz = f.stat().st_size
                    by_ext[ext] += 1
                    sizes[ext] += sz
                    total += sz
                    nfiles += 1
    except Exception as e:  # noqa: BLE001
        log(f"(couldn't check the exe for a packed game: {e})")
    hints = []
    for pat, label in ENGINE_HINTS:
        if next(game.rglob(pat), None) is not None:
            hints.append(label)
    detected = adapters.detect(game)
    s = settings(name)
    if detected and not s.get("engine"):
        s = save_settings(name, {"engine": detected[0]["engine"]})
    engine = s.get("engine")
    text_count = None
    text_error = None
    if engine:
        try:
            text_count = len(adapters.get(engine).extract(game, p, s))
        except Exception as e:  # noqa: BLE001
            text_error = str(e)
    top = sorted(((sizes[e], by_ext[e], e) for e in by_ext), reverse=True)[:15]
    result = {
        "files": nfiles, "bytes": total,
        "engines": detected, "hints": hints, "engine": engine,
        "engine_notes": adapters.get(engine).notes if engine else "",
        "text_entries": text_count, "text_error": text_error,
        "code_files": sum(by_ext[e] for e in CODE_EXT),
        "art_files": sum(by_ext[e] for e in ART_EXT),
        "top_types": [{"ext": e, "count": c, "bytes": b} for b, c, e in top],
        "folders": sorted(d.name for d in game.iterdir() if d.is_dir())[:40],
    }
    if engine == "rpgmaker":
        try:
            from . import rpgm_crypto
            st = rpgm_crypto.status(game)
            if st["images"] or st["audio"]:
                result["encryption"] = {k: st[k] for k in ("images", "audio", "key_source", "note")}
                result["encryption"]["ok"] = bool(st["key"])
        except Exception:  # noqa: BLE001
            pass
    unp = p / "work" / "unpacked" / "unpacked.json"
    if unp.exists():
        result["unpacked"] = json.loads(unp.read_text())
    (p / "analysis.json").write_text(json.dumps(result, indent=2))
    log(f"Engine: {detected[0]['label'] if detected else 'unknown'}; {nfiles} files; "
        f"{text_count if text_count is not None else '?'} text entries")
    return result


def tree(name, sub="", depth=2, limit=400):
    """Compact file tree for the UI and for the AI's context."""
    base = pdir(name)
    root = (base / sub).resolve()
    if not str(root).startswith(str(base.resolve())):
        raise PermissionError("path outside project")
    out = []

    def walk(d, lvl):
        if len(out) >= limit:
            return
        try:
            items = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except OSError:
            return
        for it in items:
            if len(out) >= limit:
                return
            rel = str(it.relative_to(base))
            if it.is_dir():
                out.append({"path": rel, "dir": True})
                if lvl < depth:
                    walk(it, lvl + 1)
            else:
                out.append({"path": rel, "dir": False, "size": it.stat().st_size})
    walk(root, 0)
    return out


def resolve(name, rel) -> Path:
    base = pdir(name).resolve()
    f = (base / rel).resolve()
    if not str(f).startswith(str(base)):
        raise PermissionError("path outside project")
    return f


# --- strings ---------------------------------------------------------------
def load_strings(name):
    f = pdir(name) / "strings.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def save_strings(name, rows):
    f = pdir(name) / "strings.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    tmp.replace(f)


def extract_strings(name, log):
    p = pdir(name)
    s = settings(name)
    ad = adapters.get(s["engine"])
    old = {r["id"]: r for r in load_strings(name)}
    rows = []
    for e in ad.extract(p / "game", p, s):
        prev = old.get(e["id"])
        if prev and prev.get("text") == e["text"]:
            e["out"] = prev.get("out")
            e["edited"] = prev.get("edited", False)
        rows.append(e)
    save_strings(name, rows)
    log(f"Extracted {len(rows)} entries")
    return len(rows)


CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def recover_translations(name, src, log):
    """Take the translated text out of an already-translated build (the exported modded zip) and match it, line by
    line, to this project's original strings. Nothing is re-translated; existing translations are kept."""
    p = pdir(name)
    s = settings(name)
    eng = s.get("engine")
    ad = adapters.get(eng)
    rows = load_strings(name)
    if not rows:
        log("No original strings yet: extracting them from the imported game first ...")
        extract_strings(name, log)
        rows = load_strings(name)
    if not rows:
        raise RuntimeError("import the clean original game and click Prepare first")
    tmp = p / "work" / "recover"
    shutil.rmtree(tmp, ignore_errors=True)
    game, proj = tmp / "game", tmp / "proj"
    game.mkdir(parents=True)
    (proj / "work").mkdir(parents=True)
    try:
        log(f"Unzipping the translated build {Path(src).name} ...")
        with zipfile.ZipFile(src) as z:
            root = game.resolve()
            for m in z.infolist():
                t = (game / m.filename).resolve()
                if str(t).startswith(str(root)):
                    z.extract(m, game)
        _strip_single_root(game)
        log("Reading its text (same steps as Prepare) ...")
        try:
            ad.prepare(game, proj, log)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"couldn't read that zip as a {eng} game ({e}): is it a build of the same game?")
        modded = {}
        raw = proj / "work" / "gamemaker" / "strings.json"
        if eng == "gamemaker" and raw.exists():
            from .adapters.gamemaker import find_data
            data = find_data(game)
            rel = str(data.relative_to(game)) if data else ""
            orig_rel = next((r["file"] for r in rows if r.get("file")), rel)
            for r in json.loads(raw.read_text(encoding="utf-8")):
                modded[f"{orig_rel}::{r['i']}"] = r["s"]           # same string slot = same line
        else:
            for e in ad.extract(game, proj, s):
                modded[e["id"]] = e["text"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    got = kept = same = missing = 0
    cjk_rows = sum(1 for r in rows if CJK.search(r.get("text", "")))
    for r in rows:
        mt = modded.get(r["id"])
        if mt is None:
            missing += 1
            continue
        if r.get("out"):
            kept += 1
            continue
        if mt == r["text"]:
            same += 1
            continue
        if CJK.search(r["text"]) and CJK.search(mt) and len(CJK.findall(mt)) > len(mt) * 0.3:
            same += 1                                    # still Japanese there: not translated in that build
            continue
        nl = "\n" if "\n" in mt else ("#" if "#" in mt and eng == "gamemaker" else "")
        if nl and nl not in r["text"]:
            mt = " ".join(x.strip() for x in mt.split(nl))  # undo the old line wrapping; export wraps again
        r["out"], r["recovered"] = mt, True
        got += 1
    if got == 0 and missing > len(rows) * 0.5:
        raise RuntimeError(f"the lines don't match this game ({missing} of {len(rows)} not found in that build): "
                           "is it a build of the same game?")
    save_strings(name, rows)
    left = sum(1 for r in rows if not r.get("out"))
    log(f"Recovered {got} translations from the translated build (kept {kept} you already had; {same} lines were "
        f"untranslated there; {missing} not found). {left} lines still need translating"
        + (f" (of {cjk_rows} Japanese lines)." if cjk_rows else "."))
    return got


# --- export ----------------------------------------------------------------
def build_out(name, log):
    p = pdir(name)
    s = settings(name)
    if s.get("engine") == "pgmmv":
        from . import pgmmv
        pgmmv.ensure_plain(p, log)
    out = p / "out"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    from . import fonts
    rows = load_strings(name)
    results = {r["id"]: r["out"] for r in rows if r.get("out")}
    if results and s.get("engine"):
        fitted = fonts.fit_results(results, {r["id"]: r for r in rows}, s, s["engine"], p, log)
        changed = sum(1 for k in results if fitted[k] != results[k])
        if changed:
            log(f"Text fit: adjusted {changed} lines (punctuation / line breaks)")
        results = fitted
    ad = adapters.get(s["engine"]) if s.get("engine") else None
    written = []
    has_gml = any((p / "mod" / "gml").glob("*.gml"))
    has_spr = (p / "mod" / "sprites").exists() and any((p / "mod" / "sprites").rglob("*.png"))
    if ad and (results or (ad.name == "gamemaker" and (has_gml or has_spr))):
        written = ad.apply(p / "game", p, out, results, s, log)
    for pf in sorted((p / "mod" / "patches").rglob("*.json")) if (p / "mod" / "patches").exists() else []:
        rel = str(pf.relative_to(p / "mod" / "patches"))[:-5]
        modf = p / "mod" / "files" / rel
        base = modf if modf.exists() else (out / rel if (out / rel).exists() else p / "game" / rel)
        raw = base.read_text(encoding="utf-8-sig")
        doc = json_patch(load_data(raw, rel), json.loads(pf.read_text(encoding="utf-8")))
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(dump_data(doc, raw, rel), encoding="utf-8")
        written.append(rel)
    overrides = []
    try:
        overrides = fonts.apply(p, s, results, rows, log)
    except Exception as e:  # noqa: BLE001
        log(f"Fonts: failed ({e}); exporting without the font swap")
    (p / "work").mkdir(exist_ok=True)
    (p / "work" / "font_overrides.json").write_text(json.dumps(overrides))
    written += overrides
    log(f"Patched {len(written)} game files")
    return written


PLUGINS_RX = re.compile(r"(\$plugins\s*=\s*)(\[.*\])(\s*;?)", re.S)


def load_data(raw, rel):
    """A game data file as JSON. RPG Maker's js/plugins.js is JavaScript around a JSON list ($plugins = [...];)."""
    if rel.replace("\\", "/").endswith("js/plugins.js"):
        m = PLUGINS_RX.search(raw)
        if not m:
            raise ValueError("js/plugins.js doesn't contain a $plugins = [...] list")
        return json.loads(m.group(2))
    return json.loads(raw)


def dump_data(doc, raw, rel):
    """Write it back in the file's own format (plugins.js: one plugin per line, like the RPG Maker editor)."""
    if rel.replace("\\", "/").endswith("js/plugins.js"):
        body = "[\n" + ",\n".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) for x in doc) + "\n]"
        m = PLUGINS_RX.search(raw)
        return raw[:m.start(2)] + body + raw[m.end(2):] if m else "var $plugins =\n" + body + ";\n"
    compact = "\n" not in raw[:2000]
    return (json.dumps(doc, ensure_ascii=False, separators=(",", ":")) if compact
            else json.dumps(doc, ensure_ascii=False, indent=2))


def json_patch(doc, ops):
    """RFC 6902 subset: add / replace / remove, with "/-" to append to arrays."""
    for op in ops:
        parts = [x.replace("~1", "/").replace("~0", "~") for x in op["path"].split("/")[1:]]
        parent = doc
        for k in parts[:-1]:
            parent = parent[int(k)] if isinstance(parent, list) else parent[k]
        last, kind = parts[-1], op["op"]
        if isinstance(parent, list):
            if kind == "add":
                parent.append(op["value"]) if last == "-" else parent.insert(int(last), op["value"])
            elif kind == "replace":
                parent[int(last)] = op["value"]
            elif kind == "remove":
                parent.pop(int(last))
        elif kind in ("add", "replace"):
            parent[last] = op["value"]
        elif kind == "remove":
            parent.pop(last, None)
    return doc


def current_json(name, game_rel):
    """A game JSON file as the mod currently sees it: mod/files copy or original, plus stored patches."""
    p = pdir(name)
    f = p / "mod" / "files" / game_rel
    if not f.exists() and settings(name).get("engine") == "pgmmv":
        from . import pgmmv
        pgmmv.ensure_plain(p, lambda *_: None)
    doc = load_data((f if f.exists() else p / "game" / game_rel).read_text(encoding="utf-8-sig"), game_rel)
    pf = p / "mod" / "patches" / (game_rel + ".json")
    if pf.exists():
        doc = json_patch(doc, json.loads(pf.read_text(encoding="utf-8")))
    return doc


def add_patch(name, game_rel, ops):
    pf = resolve(name, "mod/patches/" + game_rel + ".json")
    pf.parent.mkdir(parents=True, exist_ok=True)
    cur = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else []
    pf.write_text(json.dumps(cur + ops, ensure_ascii=False, indent=1), encoding="utf-8")


SKIP_EXPORT = (".rpa.unpacked",)


def export_zip(name, log):
    p = pdir(name)
    build_out(name, log)
    game, out, extra = p / "game", p / "out", p / "mod" / "files"
    patched = set(changed_files(name)["json_patches"])  # already merged into out/
    fo = p / "work" / "font_overrides.json"
    if fo.exists():
        patched |= set(json.loads(fo.read_text()))       # font changes were built on top of mod/files
    files = {}
    for base in (game, out, extra):  # later layers win
        for f in base.rglob("*"):
            rel = str(f.relative_to(base))
            if f.is_file() and not f.name.endswith(SKIP_EXPORT) and not (base == extra and rel in patched):
                files[rel] = f
    if settings(name).get("engine") == "pgmmv":
        from . import pgmmv
        files = pgmmv.export_files(p, files, log, encrypt=settings(name).get("pgmmv_encrypt", True))
    if settings(name).get("engine") == "rpgmaker":
        from . import rpgm_crypto
        files = rpgm_crypto.export_files(p, files, log)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = p / "exports" / f"{p.name}-modded-{stamp}.zip"
    log(f"Building {dst.name} with {len(files)} files ...")
    with zipfile.ZipFile(dst, "w", allowZip64=True) as z:
        for i, (rel, f) in enumerate(sorted(files.items())):
            if isinstance(f, bytes):                       # made in memory (re-encrypted files)
                z.writestr(rel, f, compress_type=zipfile.ZIP_DEFLATED, compresslevel=3)
                continue
            ct = zipfile.ZIP_STORED if f.suffix.lower() in STORED_EXT or f.stat().st_size > 512 << 20 \
                else zipfile.ZIP_DEFLATED
            z.write(f, rel, compress_type=ct, compresslevel=3 if ct == zipfile.ZIP_DEFLATED else None)
            if i % 2000 == 0 and i:
                log(f"  {i}/{len(files)}")
    log(f"Done: {dst.stat().st_size / 1e9:.2f} GB")
    return dst.name


def changed_files(name):
    p = pdir(name)
    return {
        "patched": [str(f.relative_to(p / "out")) for f in (p / "out").rglob("*") if f.is_file()],
        "added": [str(f.relative_to(p / "mod" / "files")) for f in (p / "mod" / "files").rglob("*") if f.is_file()],
        "gml": [f.name for f in (p / "mod" / "gml").glob("*.gml")],
        "sprites": sorted(d.name for d in (p / "mod" / "sprites").iterdir() if d.is_dir())
        if (p / "mod" / "sprites").exists() else [],
        "json_patches": [str(f.relative_to(p / "mod" / "patches"))[:-5] for f in (p / "mod" / "patches").rglob("*.json")]
        if (p / "mod" / "patches").exists() else [],
    }


# --- Hugging Face sync (private dataset repo) ------------------------------
def _hf():
    try:
        from huggingface_hub import HfApi  # noqa: WPS433
    except ImportError as e:
        raise RuntimeError("huggingface_hub not installed (pip install huggingface_hub)") from e
    if not config.HF_TOKEN:
        raise RuntimeError("HF_TOKEN is not set on this machine (add it to the Vast template env).")
    return HfApi(token=config.HF_TOKEN)


def hf_list(repo):
    api = _hf()
    return sorted(api.list_repo_files(repo, repo_type="dataset"))


def hf_pull(name, repo, path_in_repo, log):
    from huggingface_hub import hf_hub_download
    _hf()
    log(f"Downloading {repo}/{path_in_repo} ...")
    local = hf_hub_download(repo, path_in_repo, repo_type="dataset", token=config.HF_TOKEN,
                            local_dir=str(pdir(name) / "uploads"))
    return Path(local)


def hf_push(name, repo, local: Path, path_in_repo, log):
    api = _hf()
    api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)
    log(f"Uploading {local.name} to {repo}/{path_in_repo} ...")
    api.upload_file(path_or_fileobj=str(local), path_in_repo=path_in_repo, repo_id=repo, repo_type="dataset")
    log("Uploaded.")


def original_path(name):
    return f"originals/{safe_name(name)}/{safe_name(name)}-original.zip"


def backup_original(name, log, zip_path=None, delete_after=False):
    """Put the untouched game in the private backup repo once (a new instance restores it from there)."""
    if not (config.HF_SYNC_REPO and config.HF_TOKEN):
        raise RuntimeError("no backup repo set (MODSTUDIO_BACKUP_REPO / HF_TOKEN)")
    p = pdir(name)
    made = False
    if zip_path is None:
        game = p / "game"
        files = [f for f in game.rglob("*") if f.is_file()] if game.exists() else []
        if len(files) < 5 or sum(f.stat().st_size for f in files) < 1_000_000:
            raise RuntimeError(f"the game folder is (nearly) empty ({len(files)} files): import the game first. "
                               "Backing this up would replace the original backup with nothing")
        zip_path = p / "work" / "original_upload.zip"
        log("Zipping the original game ...")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for f in sorted(game.rglob("*")):
                if f.is_file():
                    z.write(f, str(f.relative_to(game)))
        made = True
    size = Path(zip_path).stat().st_size
    prev = (settings(name).get("original_backup") or {}).get("size") or 0
    if prev and size < prev * 0.2:
        Path(zip_path).unlink(missing_ok=True) if made else None
        raise RuntimeError(f"refusing to replace the backed-up original ({prev / 1e9:.2f} GB) with a much smaller one "
                           f"({size / 1e9:.2f} GB): the game folder looks incomplete. Import the full game first")
    log(f"Backing up the original game ({size / 1e9:.2f} GB) to the private repo, once ...")
    hf_push(name, config.HF_SYNC_REPO, Path(zip_path), original_path(name), log)
    save_settings(name, {"original_backup": {"path": original_path(name), "size": size, "at": time.strftime("%F %T")}})
    if delete_after or made:
        Path(zip_path).unlink(missing_ok=True)
    log("The original game is backed up: a new instance will restore it automatically.")
    return original_path(name)


def prepare(name, log=print):
    """Engine prepare (GameMaker: strings, fonts, sprites, sounds, code) + analysis."""
    from . import adapters
    p = pdir(name)
    s = settings(name)
    try:                                        # restored originals can be packed again: unpack before preparing
        from . import exe_unpack
        exe_unpack.unpack_game(p, log)
    except Exception as e:  # noqa: BLE001
        log(f"(couldn't check the exe for a packed game: {e})")
    if s.get("engine"):
        adapters.get(s["engine"]).prepare(p / "game", p, log)
        if s["engine"] == "rpgmaker":
            try:
                from . import rpgm_crypto
                st = rpgm_crypto.status(p / "game")
                if st["images"] or st["audio"]:
                    (p / "work" / "rpgm_crypto.json").unlink(missing_ok=True)      # re-check the key each Prepare
                    rpgm_crypto.key(p / "game", p)
                    log(f"Encrypted assets: {st['images']} images, {st['audio']} audio files. Key: "
                        + (st["key_source"] or "NOT FOUND") + (f". {st['note']}" if st["note"] else ""))
            except Exception as e:  # noqa: BLE001
                log(f"(couldn't check the encryption: {e})")
            try:
                from . import docs
                docs.rpgm_index(p, log)
            except Exception as e:  # noqa: BLE001
                log(f"(engine code not indexed: {e})")
        if s["engine"] == "pgmmv":
            try:
                from . import docs
                docs.pgmm_index(p, log)
                if not docs.pgmm_spec_available() and not any(j.kind == "docs_download" and not j.done
                                                              for j in JOBS.values()):
                    log("Getting the official Pixel Game Maker MV plug-in / script API spec for Qwen in the "
                        "background ...")

                    def _spec(j, p=p):
                        try:
                            n = docs.pgmm_spec_download(j.log)
                        except Exception as e:  # noqa: BLE001
                            j.log(f"The official spec couldn't be downloaded ({str(e)[:120]}). Qwen uses the built-in "
                                  "API reference; try again later with the Memory tab's index button.")
                            return "the built-in API reference (spec not downloaded)"
                        docs.pgmm_index(p, j.log)
                        return f"{n} spec pages"
                    start_job("docs_download", name, _spec)
            except Exception as e:  # noqa: BLE001
                log(f"(Pixel Game Maker MV docs not indexed: {e})")
        try:
            from . import docs
            if s["engine"] in docs.SOURCES and not docs.available(s["engine"]) and not any(
                    j.kind == "docs_download" and not j.done for j in JOBS.values()):
                log(f"Getting the {docs.SOURCES[s['engine']]['label']} for Qwen in the background ...")
                start_job("docs_download", name, lambda j: docs.download(s["engine"], j.log))
        except Exception as e:  # noqa: BLE001
            log(f"(manual download not started: {e})")
    return analyze(name, log)


def restore_original(name, log=print, files=None):
    """New instance: bring the untouched game back from the backup repo and Prepare it (keeps translations/mods)."""
    files = files if files is not None else hf_list(config.HF_SYNC_REPO)
    path = original_path(name)
    if path not in files:
        return False
    log(f"Restoring the original game for {name} ...")
    z = hf_pull(name, config.HF_SYNC_REPO, path, log)
    import_source(name, z, log, restoring=True)
    Path(z).unlink(missing_ok=True)
    log("Preparing it (pulling code, sprites and sounds out again) ...")
    prepare(name, log)
    log(f"Original game restored for {name}.")
    return True


def backup_project(name, repo, log):
    """Small backup: settings, strings, analysis and mod/ (not the game itself)."""
    p = pdir(name)
    dst = p / "work" / f"{p.name}-backup.zip"
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("project.json", "strings.json", "analysis.json", "chat.json", "plan.json", "memory.json",
                  "work/docs/game_study.json", "work/docs/game_study.md", "work/docs/game_facts.md",
                  "work/docs/game_study.prev.json", "work/docs/game_study.prev.md"):
            if (p / f).exists():
                z.write(p / f, f)
        for f in list((p / "mod").rglob("*")) + list((p / "known_good").rglob("*")):
            if f.is_file():
                z.write(f, str(f.relative_to(p)))
        for f in list((p / "art").rglob("*")) + list((p / "style").rglob("*")) + list((p / "sound").rglob("*")):
            if f.is_file() and "rejected" not in f.relative_to(p).parts:
                z.write(f, str(f.relative_to(p)))
    hf_push(name, repo, dst, f"backups/{p.name}/{dst.name}", log)


def restore_backup(name, zip_path: Path, log):
    """Unpack a backup made by backup_project into this project (settings, text, chat, mod files, art)."""
    p = pdir(name)
    root = p.resolve()
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            target = (p / m.filename).resolve()
            if str(target).startswith(str(root)) and (m.filename in ("project.json", "strings.json", "analysis.json",
                                                                       "chat.json", "plan.json", "memory.json")
                                                    or m.filename.startswith("work/docs/game_")
                                                    or m.filename.startswith(("mod/", "art/", "style/", "sound/", "known_good/"))):
                z.extract(m, p)
    save_settings(name, {"name": p.name})
    st = settings(name).get("art_style") or {}
    if st.get("lora") and st["lora"].get("file"):
        st["lora"]["file"] = str(p / "style" / Path(st["lora"]["file"]).name)
        save_settings(name, {"art_style": st})
    log("Restored project work from backup. Import the game zip too if this machine doesn't have it.")
    return analyze(name, log) if any((p / "game").iterdir()) else None


# --- background jobs -------------------------------------------------------
def where(e):
    """' (in coder.py:123)' - the deepest studio frame of an exception, so error messages say where they came from."""
    import traceback
    try:
        frames = [f for f in traceback.extract_tb(e.__traceback__) if "/studio/" in f.filename.replace("\\", "/")]
        if frames:
            f = frames[-1]
            return f" (in {Path(f.filename).name}:{f.lineno})"
    except Exception:  # noqa: BLE001
        pass
    return ""


def log_exc(e):
    import sys
    import traceback
    traceback.print_exception(type(e), e, e.__traceback__, file=sys.stdout)
    sys.stdout.flush()


PROGRESS_RX = re.compile(r"\b(\d+)\s*(?:/|of)\s*(\d+)\b|\b(\d{1,3})%")
JOB_LABELS = {
    "translate": "Translating", "extract": "Extracting text", "prepare": "Preparing the game", "import": "Importing the game",
    "export": "Exporting", "art": "Making art", "style_train": "Training the LoRA", "style_prepare": "Captioning training images",
    "style_test": "Testing the characters", "characters": "Finding characters", "effects": "Manga effects",
    "sound": "Making sounds", "animate": "Animating (Qwen paused)", "animate_queue": "Making the animations Qwen asked for (Qwen paused)", "anim_download": "Downloading the animation model", "sound_download": "Downloading the sound model", "art_download": "Downloading the image model",
    "docs_download": "Getting the engine manual", "docs_study": "Studying the manual", "playtest_probe": "Checking the test screen",
    "original_backup": "Backing up the original game", "restore_original": "Restoring the original game",
    "backup": "Backing up the project", "restore": "Restoring the project", "memory_learn": "Learning from corrections",
    "memory_sync": "Saving memory to the repo", "build_plugins": "Building plugins", "plan_build": "Building the plan",
    "qwen": "Qwen is working", "analyze": "Analyzing the game", "analyze_ai": "Qwen is summarizing the game",
    "build": "Building plugins", "recover": "Recovering translations", "charlib": "Downloading character images", "charlib_gen": "Making a training set", "plugins_study": "Studying the game's plugins", "hf_pull": "Downloading from the repo", "hf_push": "Uploading to the repo",
}


class Job:
    def __init__(self, kind, project):
        self.id = f"{int(time.time() * 1000)}"
        self.kind, self.project = kind, project
        self.log_lines, self.done, self.error, self.result = [], False, None, None
        self.progress = [0, 0]
        self.auto_progress = [0, 0]           # read from log lines like "3/14" when the job doesn't set progress
        self.last_log = time.time()
        self.total_lines = 0
        self.cancel = threading.Event()
        self.events = []                    # streamed jobs (plan builds): every event, for live view + reconnect
        self.cond = threading.Condition()
        self.started = time.time()
        self.cancel.skip = threading.Event()   # plan builds: skip just the current step
        now = time.time()
        self.state = {"phase": "starting", "since": now, "last": now, "step": 0, "steps": 0, "nth": 0, "todo": 0,
                      "title": "", "round": 0, "rounds": 0, "chars": 0, "done_steps": 0, "detail": ""}

    PHASES = {"think": "thinking", "text": "writing", "tools": "reading / running tools", "art": "making art/sound",
              "changes": "saving files", "check": "checking files", "memory": "saving notes"}

    def track(self, ev):
        """Keep a small live summary of a streamed build for the progress bar (works after reconnects too)."""
        st, t, v, now = self.state, ev.get("t"), ev.get("v"), time.time()
        st["last"] = now

        def phase(p, detail=None):
            if st["phase"] != p:
                st["phase"], st["since"] = p, now
            if detail is not None:
                st["detail"] = detail
        if t == "build_start":
            st["title"] = ""
            st["steps"], st["todo"] = v.get("steps", 0), v.get("todo", 0)
        elif t == "step":
            st.update(step=v["index"] + 1, title=v["title"], nth=v.get("nth", 0), todo=v.get("todo", st["todo"]),
                      steps=v.get("of", st["steps"]), round=0, chars=0)
            phase("starting step", "")
        elif t == "round_start":
            st.update(round=v["round"], rounds=v["of"], chars=0)
            phase("waiting for Qwen", "")
        elif t in ("think", "text"):
            st["chars"] += len(v or "")
            phase(self.PHASES[t])
        elif t == "tools":
            phase("making art/sound" if any("art" in str(x) or "sound" in str(x) for x in v or [])
                  else self.PHASES["tools"], " · ".join(str(x) for x in (v or []))[:160])
        elif t == "status":
            txt = str(v)
            if txt.startswith("art:"):
                phase("making art/sound", txt[4:].strip()[:160])
            elif "checking the files" in txt:
                phase("checking files", "")
            else:
                st["detail"] = txt[:200]
        elif t in self.PHASES:
            phase(self.PHASES[t])
        elif t == "step_done":
            st["done_steps"] += 1
            phase("step finished", f"step {v['index'] + 1}: {v['status']}")
        elif t in ("done", "job_end"):
            phase("finished", "")

    def log(self, msg):
        self.total_lines += 1
        self.log_lines.append(time.strftime("%H:%M:%S ") + str(msg))
        self.log_lines = self.log_lines[-400:]
        self.last_log = time.time()
        m = PROGRESS_RX.search(str(msg))          # "Studying 3/14", "image 1/2", "step 120 of 1000", "45%"
        if m:
            if m.group(3):
                self.auto_progress = [int(m.group(3)), 100]
            else:
                a, b = int(m.group(1)), int(m.group(2))
                if 1 < b and 0 <= a <= b:
                    self.auto_progress = [a, b]

    def view(self):
        return {"id": self.id, "kind": self.kind, "project": self.project, "log": self.log_lines[-60:],
                "events": len(self.events), "started": self.started,
                "n": self.total_lines,
                "done": self.done, "error": self.error, "result": self.result, "progress": self.progress,
                "auto": self.auto_progress, "last_log": self.last_log, "label": JOB_LABELS.get(self.kind, self.kind),
                "ended": getattr(self, "ended", 0), "state": self.state, "now": time.time()}


JOBS = {}


def start_stream_job(kind, project, gen_fn, label=""):
    """Run a generator of events in the background (not tied to a browser connection). gen_fn(cancel_event).
    label: what the progress box says while no plan step is running (e.g. "Chat: add a shop")."""
    j = Job(kind, project)
    j.state["title"] = label
    JOBS[j.id] = j

    def push(ev):
        with j.cond:
            j.events.append(ev)
            j.track(ev)
            j.cond.notify_all()

    def run():
        from . import llm
        try:
            with llm.for_project(project):
                for ev in gen_fn(j.cancel):
                    push(ev)
                    if ev.get("t") in ("step", "step_done", "error", "status", "limit"):
                        j.log(json.dumps(ev.get("v"), ensure_ascii=False)[:300])
        except Exception as e:  # noqa: BLE001
            j.error = str(e) + where(e)
            log_exc(e)
            push({"t": "error", "v": str(e)})
        finally:
            j.done = True
            j.ended = time.time()
            push({"t": "job_end"})
    threading.Thread(target=run, daemon=True).start()
    return j.id


BUILDER_KINDS = ("plan_build", "qwen")


def active_job(project, kind):
    """kind: a job kind, or "builder" for any Qwen job in the Build tab (plan build, chat, plan, review...)."""
    kinds = BUILDER_KINDS if kind == "builder" else (kind,)
    for j in reversed(list(JOBS.values())):
        if j.project == project and j.kind in kinds and not j.done:
            return j
    return None


def start_job(kind, project, fn):
    j = Job(kind, project)
    JOBS[j.id] = j

    def run():
        from . import llm
        try:
            with llm.for_project(project):
                j.result = fn(j)
        except Exception as e:  # noqa: BLE001
            j.error = str(e) + where(e)
            log_exc(e)
            j.log("ERROR: " + str(e))
        finally:
            j.done = True
            j.ended = time.time()
    threading.Thread(target=run, daemon=True).start()
    return j.id


def auto_restore(log=print):
    """Fresh instance: bring back every project's work from the backup repo once (game zips are pulled separately)."""
    if not (config.HF_SYNC_REPO and config.HF_TOKEN):
        return
    try:
        from . import memory
        memory.sync_down(config.HF_SYNC_REPO, log)      # habits + training log, every start (merged, never lost)
    except Exception as e:  # noqa: BLE001
        log(f"memory restore skipped: {e}")
    try:
        from . import charlib
        charlib.restore_missing(log)                     # the character library, every start (only what's missing)
    except Exception as e:  # noqa: BLE001
        log(f"character library restore skipped: {e}")
    marker = config.DATA / ".restored"
    if marker.exists():
        return
    try:
        files = [f for f in hf_list(config.HF_SYNC_REPO) if f.startswith("backups/") and f.endswith("-backup.zip")]
    except Exception as e:  # noqa: BLE001
        log(f"auto-restore skipped: {e}")
        return
    try:
        all_files = hf_list(config.HF_SYNC_REPO)
    except Exception:  # noqa: BLE001
        all_files = []
    have = {p["name"] for p in list_projects()}
    for f in files:
        name = f.split("/")[1]
        if name in have:
            continue
        try:
            create(name)
            restore_backup(name, hf_pull(name, config.HF_SYNC_REPO, f, log), log)
            log(f"restored project {name}")
        except Exception as e:  # noqa: BLE001
            log(f"could not restore {name}: {e}")
    marker.write_text(time.strftime("%F %T"))
    restore_missing_games(log, all_files)


def restore_missing_games(log=print, files=None):
    """Projects whose game folder is empty get their original back from the repo (in the background)."""
    files = files if files is not None else hf_list(config.HF_SYNC_REPO)
    for pr in list_projects():
        name = pr["name"]
        g = pdir(name) / "game"
        if (not g.exists() or not any(g.iterdir())) and original_path(name) in files:
            start_job("restore_original", name, lambda j, n=name: restore_original(n, j.log, files))


def auto_backup_loop():
    """If MODSTUDIO_BACKUP_REPO is set, back up every project's work every 30 minutes."""
    if not (config.HF_SYNC_REPO and config.HF_TOKEN):
        return
    def loop():
        while True:
            time.sleep(int(os.environ.get("MODSTUDIO_BACKUP_MIN", "30")) * 60)
            for pr in list_projects():
                try:
                    backup_project(pr["name"], config.HF_SYNC_REPO, lambda *_: None)
                except Exception:  # noqa: BLE001
                    pass
            try:
                from . import memory
                memory.sync_up(config.HF_SYNC_REPO, lambda *_: None)
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=loop, daemon=True).start()
