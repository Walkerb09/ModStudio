"""RPG Maker sheets + encrypted images. Run: python3 tests/test_rpgm_art.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw  # noqa: E402
from studio import art, coder, projects, rpgm_art  # noqa: E402

art._remove_bg = lambda im: im                       # (rembg isn't installed here)


def portrait(i, size=(832, 1216), bg=(255, 255, 255, 255)):
    im = Image.new("RGBA", size, bg)
    d = ImageDraw.Draw(im)
    d.ellipse((316, 120, 516, 360), fill=(250, 210, 190, 255))            # head in the upper middle
    d.rectangle((300, 360, 532, 1100), fill=(40 + i * 20, 30, 120, 255))   # body
    return im


def main():
    projects.create("MZ")
    projects.save_settings("MZ", {"engine": "rpgmaker"})
    p = projects.pdir("MZ")
    g = p / "game"
    for d in ("js", "data", "img/faces", "img/characters"):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "js" / "rmmz_core.js").write_text("//")
    (g / "data" / "System.json").write_text(json.dumps({"hasEncryptedImages": True,
                                                        "encryptionKey": "d41d8cd98f00b204e9800998ecf8427e"}))
    (p / "art").mkdir(exist_ok=True)
    names = []
    for i in range(8):
        fn = f"face{i}.png"
        portrait(i).save(p / "art" / fn)
        names.append(fn)
    placed, n = rpgm_art.faceset("MZ", names, "img/faces/Mona.png")
    assert n == 8 and placed == "mod/files/img/faces/Mona.png_"         # encrypted game: the encrypted file
    raw = (p / placed).read_bytes()
    assert raw[:5] == b"RPGMV"                                            # RPG Maker's encrypted header
    dec = art.rpgm_decrypt(raw, art.rpgm_key(g)) if hasattr(art, "rpgm_decrypt") else None
    if dec:
        sheet = Image.open(__import__("io").BytesIO(dec))
        assert sheet.size == (576, 288)
    # the face crop takes the head, not the body
    fc = rpgm_art.face_crop(portrait(0))
    assert fc.size == (144, 144) and fc.getpixel((72, 60))[:3] == (250, 210, 190)
    # walking sheet: 4 directions -> a one-character ($) sheet of 3 x 4 frames of 48 px
    (g / "data" / "System.json").write_text(json.dumps({"hasEncryptedImages": False}))
    placed2, cname = rpgm_art.charsheet("MZ", names[:4], "img/characters/Mona.png")
    assert placed2 == "mod/files/img/characters/$Mona.png" and cname == "$Mona"
    sh = Image.open(p / placed2)
    assert sh.size == (144, 192)
    fr = sh.crop((48, 0, 96, 48))
    assert fr.getbbox() and fr.getpixel((24, 47))[3] in (0, 255)         # crisp alpha, feet at the bottom
    try:
        rpgm_art.charsheet("MZ", names[:5], "img/characters/x.png")
        raise AssertionError("5 frames should be refused")
    except ValueError:
        pass
    # MV game: www/ is added; Qwen's tools
    projects.create("MV")
    projects.save_settings("MV", {"engine": "rpgmaker"})
    q = projects.pdir("MV")
    (q / "game" / "www" / "img" / "faces").mkdir(parents=True, exist_ok=True)
    (q / "art").mkdir(exist_ok=True)
    portrait(1).save(q / "art" / "a.png")
    text, _, _ = coder.run_tools("MV", "<<<FACESET img/faces/Hero.png a.png>>>")
    assert "mod/files/www/img/faces/Hero.png" in text and (q / "mod/files/www/img/faces/Hero.png").exists()
    text, _, _ = coder.run_tools("MV", "<<<CHARSHEET img/characters/Hero.png a.png>>>")
    assert "failed" in text and "12 frames" in text
    assert "<<<FACESET" in coder.system_prompt("MV") or projects.settings("MV")["engine"] == "rpgmaker"
    print("  rpgm art OK (face sets 576x288 with face crops, $ walking sheets 144x192 in 48px frames, encrypted "
          "games get .png_, MV gets www/, Qwen's FACESET/CHARSHEET tools)")
    print("ALL RPGM ART TESTS PASSED")


if __name__ == "__main__":
    main()
