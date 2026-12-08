"""RPG Maker encrypted assets + games packed inside an .exe. Run: python3 tests/test_rpgm_crypto.py"""
import io
import json
import os
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402
from studio import art, exe_unpack, playtest, projects, rpgm_crypto  # noqa: E402

KEY = bytes.fromhex("d41d8cd98f00b204e9800998ecf8427e")


def png(color, size=(48, 48)):
    b = io.BytesIO()
    Image.new("RGBA", size, color).save(b, "PNG")
    return b.getvalue()


OGG = b"OggS\x00\x02" + b"\x00" * 8 + b"serial-and-the-rest-of-a-page" * 20


def make_game(d: Path, mz=False, sys_key="real", base="www"):
    w = d / base if base else d
    (w / "data").mkdir(parents=True)
    (w / "js").mkdir()
    (w / "js" / ("rmmz_core.js" if mz else "rpg_core.js")).write_text("// core")
    (w / "js" / "plugins.js").write_text("var $plugins = [];")
    sysd = {"gameTitle": "T", "hasEncryptedImages": True, "hasEncryptedAudio": True}
    if sys_key == "real":
        sysd["encryptionKey"] = KEY.hex()
    elif sys_key == "fake":
        sysd["encryptionKey"] = "00112233445566778899aabbccddeeff"
    (w / "data" / "System.json").write_text(json.dumps(sysd))
    for n in ("Actors", "Map001", "CommonEvents"):
        (w / "data" / f"{n}.json").write_text("[null]")
    ie, ae = (".png_", ".ogg_") if mz else (".rpgmvp", ".rpgmvo")
    for i, c in enumerate([(200, 0, 0, 255), (0, 200, 0, 255), (0, 0, 200, 255)]):
        (w / "img" / "faces").mkdir(parents=True, exist_ok=True)
        (w / "img" / "faces" / f"Actor{i + 1}{ie}").write_bytes(rpgm_crypto.encrypt(png(c), KEY))
    (w / "audio" / "se").mkdir(parents=True)
    (w / "audio" / "se" / f"Cursor1{ae}").write_bytes(rpgm_crypto.encrypt(OGG, KEY))
    return w


def pe(sections, size=1_200_000, tail=b""):
    """A minimal Windows exe with these section names (big enough to count as a packed game)."""
    h = bytearray(0x200)
    h[:2] = b"MZ"
    struct.pack_into("<I", h, 0x3C, 0x80)
    h[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", h, 0x84, 0x14C, len(sections))
    struct.pack_into("<H", h, 0x84 + 16, 0)                    # no optional header
    for i, s in enumerate(sections):
        h[0x98 + 40 * i:0x98 + 40 * i + 8] = s.encode().ljust(8, b"\0")
    return bytes(h) + b"\0" * (size - len(h)) + tail


def main():
    # --- keys: from System.json, a fake one, a missing one ---------------------------------------------------
    for mode, src in (("real", "System.json"), ("fake", "recovered"), ("none", "recovered")):
        g = TMP / f"g_{mode}"
        make_game(g, sys_key=mode)
        st = rpgm_crypto.status(g)
        assert st["images"] == 3 and st["audio"] == 1 and st["key"] == KEY.hex(), st
        assert st["key_source"].startswith(src), st
        if mode == "fake":
            assert st["system_key_ok"] is False and "FAKE" in st["note"]
        if mode == "none":
            assert "no key" in st["note"]
    # --- a project: Qwen's image reading, the decrypted download, export + test encryption ---------------------
    projects.create("R")
    p = projects.pdir("R")
    make_game(p / "game", sys_key="fake")
    projects.save_settings("R", {"engine": "rpgmaker", "target": "English"})
    an = projects.analyze("R", log=lambda *_: None)
    assert an["engine"] == "rpgmaker" and an["encryption"]["ok"] and an["encryption"]["images"] == 3, an
    assert "FAKE" in an["encryption"]["note"]
    im = Image.open(io.BytesIO(art.read_game_image("R", "game/www/img/faces/Actor2.rpgmvp")))
    assert im.getpixel((5, 5)) == (0, 200, 0, 255)
    assert art.rpgm_key(p / "game") == KEY
    logs = []
    projects.prepare("R", log=logs.append)
    assert any("Encrypted assets: 3 images, 1 audio" in l and "recovered" in l for l in logs), logs
    zn = rpgm_crypto.decrypted_zip(p, lambda *_: None)
    with zipfile.ZipFile(p / "exports" / zn) as z:
        names = set(z.namelist())
        assert {"img/faces/Actor1.png", "audio/se/Cursor1.ogg"} <= names, names
        assert Image.open(io.BytesIO(z.read("img/faces/Actor3.png"))).getpixel((1, 1)) == (0, 0, 200, 255)
        assert z.read("audio/se/Cursor1.ogg") == OGG
    # a mod adds a plain picture and sound: the export and the test copy encrypt them
    mf = p / "mod" / "files" / "www"
    (mf / "img" / "pictures").mkdir(parents=True)
    (mf / "img" / "pictures" / "Mona.png").write_bytes(png((10, 20, 30, 255)))
    (mf / "audio" / "se").mkdir(parents=True)
    (mf / "audio" / "se" / "Sigh.ogg").write_bytes(OGG)
    (mf / "js" / "plugins").mkdir(parents=True)
    (mf / "js" / "plugins" / "Mod.js").write_text("// plain js stays plain")
    elog = []
    zname = projects.export_zip("R", elog.append)
    with zipfile.ZipFile(p / "exports" / zname) as z:
        names = set(z.namelist())
        assert "www/img/pictures/Mona.rpgmvp" in names and "www/img/pictures/Mona.png" not in names, names
        assert "www/audio/se/Sigh.rpgmvo" in names and "www/js/plugins/Mod.js" in names
        assert rpgm_crypto.decrypt(z.read("www/img/pictures/Mona.rpgmvp"), KEY) == png((10, 20, 30, 255))
        assert z.read("www/img/faces/Actor1.rpgmvp") == (p / "game/www/img/faces/Actor1.rpgmvp").read_bytes()
        hdr = (p / "game/www/img/faces/Actor1.rpgmvp").read_bytes()[:16]
        assert z.read("www/img/pictures/Mona.rpgmvp")[:16] == hdr          # same header as the game's own files
    assert any("only loads encrypted files" in l for l in elog), elog
    run = playtest.assemble("R", lambda *_: None, modded=True)
    assert (run / "www/img/pictures/Mona.rpgmvp").exists() and not (run / "www/img/pictures/Mona.png").exists()
    assert (p / "mod/files/www/img/pictures/Mona.png").exists()              # the mod's own file is untouched
    # MZ uses .png_ / .ogg_
    gz = TMP / "g_mz"
    make_game(gz, mz=True, base="")
    stz = rpgm_crypto.status(gz)
    assert stz["mz"] and stz["key_source"] == "System.json" and rpgm_crypto._target("img/a.png", stz, True) == "img/a.png_"
    assert rpgm_crypto._target("audio/bgm/x.ogg", stz, True) == "audio/bgm/x.ogg_"
    assert "ENCRYPTED" in rpgm_crypto.prompt_block(p)
    # --- packed exes ------------------------------------------------------------------------------------------
    # NW.js single exe: the game zipped onto the end of nw.exe
    src = TMP / "nwsrc"
    make_game(src, base="www")
    (src / "package.json").write_text(json.dumps({"name": "game", "main": "www/index.html"}))
    (src / "www" / "index.html").write_text("<html></html>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in src.rglob("*"):
            if f.is_file():
                z.write(f, str(f.relative_to(src)))
    projects.create("N")
    pn = projects.pdir("N")
    nw_head = pe([".text", ".rdata"])
    (pn / "game").mkdir(exist_ok=True)
    (pn / "game" / "Game.exe").write_bytes(nw_head + buf.getvalue())
    (pn / "game" / "nw.dll").write_bytes(b"x" * 100)
    assert exe_unpack.kind(pn / "game" / "Game.exe") == "nwjs-zip"
    ul = []
    an = projects.analyze("N", log=ul.append)
    assert an["engine"] == "rpgmaker", (an, ul)
    assert an["unpacked"][0]["kind"] == "nwjs-zip" and an["unpacked"][0]["replaced_exe"]
    assert (pn / "game/www/data/System.json").exists() and (pn / "game/package.json").exists()
    assert (pn / "game/Game.exe").read_bytes() == nw_head                  # plain nw.exe: loads the loose files
    assert (pn / "work/unpacked/originals/Game.exe").stat().st_size > len(nw_head)
    assert exe_unpack.unpack_game(pn, lambda *_: None) == []                 # nothing left to unpack
    # Enigma Virtual Box: detected by its sections; a stand-in evbunpack writes the virtual files + restored exe
    projects.create("E")
    pe_ = projects.pdir("E")
    (pe_ / "game").mkdir(exist_ok=True)
    (pe_ / "game" / "Game.exe").write_bytes(pe([".text", ".enigma1", ".enigma2"]))
    assert exe_unpack.kind(pe_ / "game" / "Game.exe") == "enigma"
    stub = TMP / "stub" / "evbunpack"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    (stub / "__main__.py").write_text(f'''
import sys, os, shutil
from pathlib import Path
a = sys.argv[1:]
out_pe = a[a.index("--out-pe") + 1] if "--out-pe" in a else None
exe, out = Path(a[-2]), Path(a[-1])
root = out / "%DEFAULT FOLDER%"
src = Path({str(src)!r})
for f in src.rglob("*"):
    if f.is_file():
        d = root / f.relative_to(src); d.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(f, d)
if out_pe: Path(out_pe).write_bytes(b"MZrestored" + b"0" * 5000)
''')
    sys.path.insert(0, str(stub.parent))
    os.environ["PYTHONPATH"] = str(stub.parent) + os.pathsep + os.environ.get("PYTHONPATH", "")
    el = []
    an = projects.analyze("E", log=el.append)
    assert an["engine"] == "rpgmaker", (an, el)
    assert (pe_ / "game/www/data/System.json").exists() and not (pe_ / "game/%DEFAULT FOLDER%").exists()
    assert (pe_ / "game/Game.exe").read_bytes().startswith(b"MZrestored")
    assert an["encryption"]["ok"]
    sys.path.remove(str(stub.parent))
    del sys.modules["evbunpack"]
    # without the unpacker / installer tools: a clear message, nothing broken
    projects.create("F")
    pf = projects.pdir("F")
    (pf / "game").mkdir(exist_ok=True)
    (pf / "game" / "Setup.exe").write_bytes(pe([".text"], tail=b"Inno Setup Setup Data (6.2.0)"))
    assert exe_unpack.kind(pf / "game" / "Setup.exe") == "inno"
    fl = []
    os.environ["PATH"] = "/nonexistent"
    try:
        projects.analyze("F", log=fl.append)
    finally:
        os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    assert any("innoextract" in l for l in fl), fl
    assert (pf / "game/Setup.exe").exists()
    # a normal (unpacked) game's exe is left alone
    assert exe_unpack.kind(pe_ / "game/Game.exe") is None
    print("  rpgm crypto OK (key from System.json / fake key / no key recovered from images, Qwen reads encrypted "
          "images, decrypted-assets zip, new plain images+sounds encrypted on export and in the test copy, MZ "
          "names, NW.js single-exe unpacked with a plain exe, Enigma unpacked with the restored exe, clear message "
          "when an unpacker is missing)")
    print("ALL RPGM CRYPTO TESTS PASSED")


if __name__ == "__main__":
    main()
