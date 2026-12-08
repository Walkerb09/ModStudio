"""RPG Maker MV/MZ encrypted assets: images (.rpgmvp / .png_) and audio (.rpgmvo / .ogg_, .m4a_).

The format: a 16-byte "RPGMV" header, then the file with its first 16 bytes XORed with the game's key. The key is in
data/System.json ("encryptionKey") - unless the developer removed it or put a fake one there. Every PNG starts with
the same 16 bytes, so the real key can always be recovered from any encrypted image; it's checked against several
files before it's used.

- key(game): the working key (System.json's if it really decrypts the files, else recovered), cached per project
- status(game): what is encrypted, how many files, where the key came from
- decrypted_zip(project): every asset decrypted (.png / .ogg / .m4a) in one zip, to look at on your PC
- export_files / fix_tree: images and sounds a mod adds as plain .png / .ogg get encrypted, because an encrypted game
  only loads the encrypted files (a plain one would silently not show up)
"""
import io
import json
import time
import zipfile
from collections import Counter
from pathlib import Path

PNG_HEAD = bytes.fromhex("89504E470D0A1A0A0000000D49484452")
OGG_HEAD = b"OggS\x00\x02" + b"\x00" * 8                # capture pattern, version, "first page", granule position 0
IMG_EXT = {".rpgmvp": ".png", ".png_": ".png"}
AUD_EXT = {".rpgmvo": ".ogg", ".ogg_": ".ogg", ".m4a_": ".m4a"}
ENC_EXT = {**IMG_EXT, **AUD_EXT}
FAKE_HEADER = bytes.fromhex("5250474d560000000003010000000000")


def www(game: Path):
    game = Path(game)
    for d in (game / "www", game):
        if (d / "data" / "System.json").exists():
            return d
    hit = next((f for f in game.rglob("System.json") if f.parent.name == "data"), None)
    return hit.parent.parent if hit else None


def system(game):
    root = www(game)
    if not root:
        return {}
    try:
        return json.loads((root / "data" / "System.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def is_mz(game):
    root = www(game)
    return bool(root and (root / "js" / "rmmz_core.js").exists())


def enc_files(game, kinds=None):
    root = www(game) or Path(game)
    exts = set(kinds or ENC_EXT)
    return [f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in exts]


def decrypt(data: bytes, key: bytes) -> bytes:
    body = bytearray(data[16:])
    for i in range(min(16, len(body), len(key))):
        body[i] ^= key[i]
    return bytes(body)


def encrypt(data: bytes, key: bytes, header: bytes = FAKE_HEADER) -> bytes:
    body = bytearray(data)
    for i in range(min(16, len(body), len(key))):
        body[i] ^= key[i]
    return header[:16] + bytes(body)


def _png_ok(data):
    return data[:16] == PNG_HEAD


def recover_key(game, sample=24):
    """The key from encrypted images (every PNG starts with the same 16 bytes). -> (key, files checked) or (None, 0)"""
    imgs = enc_files(game, IMG_EXT)[:sample * 4]
    votes = Counter()
    for f in imgs[:sample]:
        with open(f, "rb") as fh:
            b = fh.read(32)
        if len(b) == 32:
            votes[bytes(x ^ y for x, y in zip(b[16:32], PNG_HEAD))] += 1
    if not votes:
        return None, 0
    key, n = votes.most_common(1)[0]
    ok = sum(1 for f in imgs[:sample] if _png_ok(decrypt(f.read_bytes()[:64], key)))
    return (key, ok) if ok >= max(1, n // 2) else (None, 0)


def _works(key, game):
    imgs = enc_files(game, IMG_EXT)[:8]
    if imgs:
        return all(_png_ok(decrypt(f.read_bytes()[:64], key)) for f in imgs)
    auds = [f for f in enc_files(game, {".rpgmvo", ".ogg_"})][:8]
    return bool(auds) and all(decrypt(f.read_bytes()[:64], key)[:4] == b"OggS" for f in auds)


def key(game, project_dir=None):
    """The key that really decrypts this game's files, or None. Cached in work/rpgm_crypto.json."""
    cache = Path(project_dir) / "work" / "rpgm_crypto.json" if project_dir else None
    if cache and cache.exists():
        try:
            c = json.loads(cache.read_text())
            if c.get("key"):
                return bytes.fromhex(c["key"])
        except (ValueError, OSError):
            pass
    st = status(game)
    if cache and st.get("key"):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"key": st["key"], "source": st["key_source"], "at": time.strftime("%F %T")}))
    return bytes.fromhex(st["key"]) if st.get("key") else None


def status(game):
    """-> {encrypted_images, encrypted_audio, images, audio, key, key_source, system_key_ok, mz, note}"""
    sysd = system(game)
    imgs = enc_files(game, IMG_EXT)
    auds = enc_files(game, AUD_EXT)
    out = {"mz": is_mz(game), "images": len(imgs), "audio": len(auds),
           "encrypted_images": bool(sysd.get("hasEncryptedImages")) or bool(imgs),
           "encrypted_audio": bool(sysd.get("hasEncryptedAudio")) or bool(auds),
           "key": None, "key_source": None, "system_key_ok": None, "note": ""}
    sk = sysd.get("encryptionKey")
    try:
        skb = bytes.fromhex(sk) if sk else None
    except ValueError:
        skb = None
    if not imgs and not auds:
        if skb and (out["encrypted_images"] or out["encrypted_audio"]):
            out["key"], out["key_source"] = skb.hex(), "System.json (no encrypted files yet to check it against)"
        return out
    if skb:
        out["system_key_ok"] = _works(skb, game)
        if out["system_key_ok"]:
            out["key"], out["key_source"] = skb.hex(), "System.json"
    if not out["key"]:
        rk, n = recover_key(game)
        if rk:
            out["key"], out["key_source"] = rk.hex(), f"recovered from {n} encrypted images"
            if skb:
                out["note"] = "System.json has a FAKE key (it doesn't decrypt the files); using the real one."
            elif not sk:
                out["note"] = "System.json has no key (removed by the developer); recovered it from the images."
        elif auds and not imgs:
            out["note"] = "Only audio is encrypted and System.json has no working key: audio can't be read."
    return out


def decrypt_file(path: Path, k: bytes):
    """-> (plain bytes, plain file name)"""
    path = Path(path)
    return decrypt(path.read_bytes(), k), path.stem + ENC_EXT[path.suffix.lower()]


def decrypted_zip(project_dir, log=print):
    """Every encrypted asset of the game, decrypted, in exports/<name>-decrypted-assets.zip (folders kept)."""
    project_dir = Path(project_dir)
    game = project_dir / "game"
    k = key(game, project_dir)
    if not k:
        raise RuntimeError("no working key for this game's encrypted files")
    files = enc_files(game)
    if not files:
        raise RuntimeError("this game has no encrypted files")
    root = www(game) or game
    dst = project_dir / "exports" / f"{project_dir.name}-decrypted-assets-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    dst.parent.mkdir(parents=True, exist_ok=True)
    bad = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as z:
        for i, f in enumerate(files):
            data, nm = decrypt_file(f, k)
            if f.suffix.lower() in IMG_EXT and not _png_ok(data):
                bad += 1
            z.writestr(str(f.parent.relative_to(root) / nm), data)
            if i % 200 == 0:
                log(f"Decrypting {i + 1}/{len(files)}: {f.name}")
    log(f"{len(files)} files decrypted into {dst.name}" + (f" ({bad} images didn't decrypt cleanly)" if bad else ""))
    return dst.name


# --- mods: plain files the game won't load ------------------------------------------------------------------------
def _target(rel: str, st, mz):
    """Where a plain mod file must go in an encrypted game. -> encrypted rel or None"""
    low = rel.replace("\\", "/").lower()
    if st["encrypted_images"] and low.endswith(".png") and "/img/" in "/" + low:
        return rel[:-4] + (".png_" if mz else ".rpgmvp")
    if st["encrypted_audio"] and "/audio/" in "/" + low:
        if low.endswith(".ogg"):
            return rel[:-4] + (".ogg_" if mz else ".rpgmvo")
        if low.endswith(".m4a"):
            return rel[:-4] + ".m4a_"
    return None


def _header(game):
    f = next(iter(enc_files(game)), None)
    if f:
        with open(f, "rb") as fh:
            return fh.read(16)
    return FAKE_HEADER


def export_files(project_dir, files, log=print):
    """{rel: Path|bytes} of an export: plain images/sounds the mod added under img/ or audio/ of an encrypted game
    are encrypted (the game only asks for the encrypted names). -> new mapping"""
    project_dir = Path(project_dir)
    game = project_dir / "game"
    st = status(game)
    if not (st["encrypted_images"] or st["encrypted_audio"]):
        return files
    k = key(game, project_dir)
    if not k:
        return files
    mz, hdr = st["mz"], _header(game)
    out, n = dict(files), 0
    for rel, f in files.items():
        if (game / rel).exists() and not isinstance(f, bytes) and Path(f).resolve() == (game / rel).resolve():
            continue                                   # an original file: leave it
        t = _target(rel, st, mz)
        if not t:
            continue
        data = f if isinstance(f, bytes) else Path(f).read_bytes()
        out.pop(rel)
        out[t] = encrypt(data, k, hdr)
        n += 1
        log(f"  encrypted {rel} -> {Path(t).name} (this game only loads encrypted files)")
    if n:
        log(f"Encryption: {n} new image/sound file(s) encrypted with the game's key")
    return out


def fix_tree(project_dir, run: Path, mod_rels, log=print):
    """The test copy: the same conversion, for the files the mod added (paths relative to the game)."""
    run = Path(run)
    files = {r: run / r for r in mod_rels if (run / r).is_file()}
    new = export_files(project_dir, files, log)
    for rel in files:
        if rel not in new:
            (run / rel).unlink()
    for rel, v in new.items():
        if isinstance(v, bytes):
            d = run / rel
            d.parent.mkdir(parents=True, exist_ok=True)
            if d.exists():
                d.unlink()
            d.write_bytes(v)


def prompt_block(project_dir):
    st = status(Path(project_dir) / "game")
    if not (st["images"] or st["audio"]):
        return ""
    k = "the key works" if st["key"] else "NO working key was found"
    return (f"This game's assets are ENCRYPTED ({st['images']} images, {st['audio']} audio files; {k}"
            + (f", {st['note']}" if st["note"] else "") + "). READ, VIEW and every art tool decrypt them for you. "
            "Add new art and sounds as normal .png / .ogg files at the game's own paths (img/..., audio/...): the "
            "studio encrypts them with the game's key on export and for tests, because the game only loads the "
            "encrypted versions. Never change hasEncryptedImages / hasEncryptedAudio / encryptionKey in System.json.")
