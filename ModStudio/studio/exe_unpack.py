"""Games packed inside an .exe: find the real game files so the studio can read and mod them.

- NW.js "single exe" (RPG Maker MV/MZ): the game is a zip appended to nw.exe. Python reads it directly; the export
  gets a plain nw.exe (the zip cut off), since a packed exe would keep loading its own copy and ignore the mod.
- Enigma Virtual Box (very common for RPG Maker MV/MZ and others): files are hidden in the exe's virtual file system.
  Unpacked with evbunpack (Apache-2.0); the export gets the restored original exe for the same reason.
- Installers: Inno Setup (innoextract), NSIS and 7-Zip self-extractors (7z).
The packed originals are kept in work/unpacked/originals/ (and the original upload backup is untouched).
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

GAME_MARKERS = ("www/data/System.json", "data/System.json", "package.json", "index.html", "data.win", "game.exe",
                "Resources/data/project.json", "data/project.json", "renpy", "game/script.rpy")
MIN_EXE = 1_000_000


def pe_sections(path):
    """Section names of a Windows .exe (no pefile needed)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            if head[:2] != b"MZ":
                return []
            off = struct.unpack_from("<I", head, 0x3C)[0]
            f.seek(off)
            pe = f.read(24)
            if pe[:4] != b"PE\0\0":
                return []
            nsec = struct.unpack_from("<H", pe, 6)[0]
            optsize = struct.unpack_from("<H", pe, 20)[0]
            f.seek(off + 24 + optsize)
            out = []
            for _ in range(min(nsec, 96)):
                s = f.read(40)
                if len(s) < 40:
                    break
                out.append(s[:8].rstrip(b"\0").decode("latin-1"))
            return out
    except (OSError, struct.error):
        return []


def _scan(path, needles, limit=64 << 20):
    """Which byte signatures appear in the file (the first 64 MB and the last 8 MB)."""
    found = set()
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            chunks = [f.read(min(size, limit))]
            if size > limit:
                f.seek(max(limit, size - (8 << 20)))
                chunks.append(f.read())
        for c in chunks:
            for n in needles:
                if n in c:
                    found.add(n)
    except OSError:
        pass
    return found


def kind(path):
    """-> 'nwjs-zip' | 'enigma' | 'inno' | 'nsis' | '7z-sfx' | None"""
    path = Path(path)
    if path.suffix.lower() != ".exe" or path.stat().st_size < MIN_EXE:
        return None
    secs = [s.lower() for s in pe_sections(path)]
    if any(s.startswith(".enigma") for s in secs):
        return "enigma"
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
            if any(n.endswith("package.json") or n.endswith("index.html") or "www/" in n for n in names[:5000]):
                return "nwjs-zip"
    except (zipfile.BadZipFile, OSError):
        pass
    sig = _scan(path, (b"Inno Setup Setup Data", b"NullsoftInst", b"7z\xbc\xaf\x27\x1c", b"EVB\0"))
    if b"Inno Setup Setup Data" in sig:
        return "inno"
    if b"NullsoftInst" in sig:
        return "nsis"
    if b"EVB\0" in sig and any("enigma" in s for s in secs):
        return "enigma"
    if b"7z\xbc\xaf\x27\x1c" in sig:
        return "7z-sfx"
    return None


def has_game(folder: Path):
    folder = Path(folder)
    for m in GAME_MARKERS:
        if (folder / m).exists():
            return True
    return any(folder.rglob("System.json")) or any(folder.rglob("project.json")) or any(folder.rglob("*.rpy"))


def candidates(game: Path):
    exes = [f for f in Path(game).rglob("*.exe") if f.stat().st_size >= MIN_EXE and "work" not in f.parts]
    return sorted(exes, key=lambda f: (len(f.parts), -f.stat().st_size))


def _run(cmd, log, timeout=3600):
    log("  $ " + " ".join(str(c) for c in cmd[:6]))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout or "").strip()[-500:] or f"exit code {r.returncode}")
    return r


def _evbunpack(exe, out, restored_pe, log):
    """evbunpack's options changed between versions: try the new flags, then the older ones."""
    py = sys.executable
    tries = [[py, "-m", "evbunpack", "--out-pe", str(restored_pe), str(exe), str(out)],
             [py, "-m", "evbunpack", "--legacy-fs", "--legacy-pe", "--out-pe", str(restored_pe), str(exe), str(out)],
             [py, "-m", "evbunpack", "-pe", "10_70", "--out-pe", str(restored_pe), str(exe), str(out)],
             [py, "-m", "evbunpack", "-pe", "7_80", "--legacy-fs", "--out-pe", str(restored_pe), str(exe), str(out)],
             [py, "-m", "evbunpack", str(exe), str(out)],
             [py, "-m", "evbunpack", "--legacy", str(exe), str(out)]]
    last = None
    for cmd in tries:
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        try:
            _run(cmd, log)
            if any(out.rglob("*")):
                return
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"evbunpack couldn't unpack it ({str(last)[:300]})")


def _safe_extract_zip(z, dest):
    dest = Path(dest).resolve()
    for info in z.infolist():
        target = (dest / info.filename).resolve()
        if dest not in target.parents and target != dest:
            raise RuntimeError(f"unsafe path in the packed game: {info.filename!r}")
    z.extractall(dest)


def _game_root(folder: Path):
    """Where the game's files start inside an unpacked tree (EVB writes them under %DEFAULT FOLDER% etc.)."""
    best = None
    for m in ("www/data/System.json", "data/System.json", "package.json", "Resources/data/project.json",
              "data/project.json", "index.html"):
        for f in folder.rglob(Path(m).name):
            root = f
            for _ in Path(m).parts:
                root = root.parent
            if str(f).endswith(m.replace("/", os.sep)) and (best is None or len(root.parts) < len(best.parts)):
                best = root
    if best:
        return best
    kids = [d for d in folder.iterdir()] if folder.exists() else []
    return kids[0] if len(kids) == 1 and kids[0].is_dir() else folder


def unpack_exe(project_dir, exe: Path, log=print):
    """Unpack one packed exe into game/. -> dict with what was done, or None if it isn't packed."""
    project_dir = Path(project_dir)
    game = project_dir / "game"
    exe = Path(exe)
    k = kind(exe)
    if not k:
        return None
    rel = str(exe.relative_to(game))
    keep = project_dir / "work" / "unpacked" / "originals" / rel
    tmp = Path(tempfile.mkdtemp(prefix="msunpack_", dir=str(project_dir / "work")))
    log(f"{rel} is a packed game ({k}): unpacking it so the studio can read and mod its files ...")
    replaced_exe = None
    try:
        out = tmp / "out"
        out.mkdir()
        if k == "nwjs-zip":
            with zipfile.ZipFile(exe) as z:
                _safe_extract_zip(z, out)
                start = min(i.header_offset for i in z.infolist()) if z.infolist() else 0
            # the plain nw.exe is everything before the appended zip
            with open(exe, "rb") as f:
                head = f.read(start)
            replaced_exe = tmp / "plain.exe"
            replaced_exe.write_bytes(head)
        elif k == "enigma":
            try:
                import evbunpack  # noqa: F401
            except ImportError:
                raise RuntimeError("this game is packed with Enigma Virtual Box and the unpacker isn't installed: "
                                   "run the latest Mod Studio patch (it installs evbunpack), then import again")
            restored = tmp / "restored.exe"
            _evbunpack(exe, out, restored, log)
            replaced_exe = restored if restored.exists() and restored.stat().st_size > 1000 else None
        elif k == "inno":
            if not shutil.which("innoextract"):
                raise RuntimeError("this is an Inno Setup installer and innoextract isn't installed "
                                   "(apt-get install innoextract)")
            _run(["innoextract", "-s", "-d", str(out), str(exe)], log)
        else:                                            # NSIS / 7-Zip self-extractor
            z7 = shutil.which("7z") or shutil.which("7za")
            if not z7:
                raise RuntimeError("this is an installer / self-extracting archive and 7-Zip isn't installed "
                                   "(apt-get install p7zip-full)")
            _run([z7, "x", "-y", f"-o{out}", str(exe)], log)
        root = _game_root(out)
        files = [f for f in root.rglob("*") if f.is_file()]
        if not files:
            raise RuntimeError("the packed exe had no files inside")
        if not has_game(root):
            log("  (unpacked, but no known game files inside: they're added anyway)")
        # move the unpacked files next to the exe (without replacing files that were already there)
        dest = exe.parent
        added = 0
        for f in files:
            d = dest / f.relative_to(root)
            if d.exists():
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(d))
            added += 1
        keep.parent.mkdir(parents=True, exist_ok=True)
        if replaced_exe is not None or k in ("inno", "nsis", "7z-sfx"):
            shutil.move(str(exe), str(keep))                # the packed original, kept
            if replaced_exe is not None:
                shutil.move(str(replaced_exe), str(exe))    # a plain exe that loads the loose (modded) files
        info = {"exe": rel, "kind": k, "files": added, "replaced_exe": replaced_exe is not None,
                "kept": str(keep.relative_to(project_dir)) if keep.exists() else None, "at": time.strftime("%F %T")}
        log(f"  unpacked {added} files" + (" and replaced the exe with a plain one (the packed original is kept in "
                                          f"{info['kept']})" if info["replaced_exe"] else ""))
        return info
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def unpack_game(project_dir, log=print, force=False):
    """Unpack every packed exe in game/ when the game's files aren't visible (or force). -> list of infos."""
    project_dir = Path(project_dir)
    game = project_dir / "game"
    if not force and has_game(game):
        exes = [e for e in candidates(game) if kind(e) in ("enigma", "nwjs-zip")]
        if not exes:
            return []
        log("Some game files may be inside the exe: unpacking it too.")
    done = []
    for exe in candidates(game)[:4]:
        try:
            info = unpack_exe(project_dir, exe, log)
        except Exception as e:  # noqa: BLE001
            log(f"!! {exe.name}: {e}")
            continue
        if info:
            done.append(info)
    if done:
        f = project_dir / "work" / "unpacked" / "unpacked.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        old = json.loads(f.read_text()) if f.exists() else []
        f.write_text(json.dumps(old + done, indent=1))
    return done
