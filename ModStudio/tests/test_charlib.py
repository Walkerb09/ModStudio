"""Character library (the image board is a stand-in). Run: python3 tests/test_charlib.py"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw  # noqa: E402
from studio import charlib, config, projects, style  # noqa: E402

charlib.time.sleep = lambda s: None


def picture(seed, size=(800, 1000)):
    import random
    r = random.Random(seed)
    im = Image.new("RGB", size, tuple(r.randrange(256) for _ in range(3)))
    d = ImageDraw.Draw(im)
    for _ in range(12):
        x, y = r.randrange(800), r.randrange(1000)
        d.rectangle((x, y, x + r.randrange(100, 400), y + r.randrange(100, 400)), fill=tuple(r.randrange(256) for _ in range(3)))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


POSTS = ([{"id": i, "directory": "ab", "image": f"{i}.jpg", "width": 800, "height": 1000, "rating": "safe"}
          for i in range(1, 9)]
         + [{"id": 50, "directory": "ab", "image": "50.jpg", "width": 300, "height": 300, "rating": "safe"},   # small
            {"id": 51, "directory": "ab", "image": "51.jpg", "width": 900, "height": 900, "rating": "questionable"},
            {"id": 52, "directory": "ab", "image": "52.jpg", "width": 800, "height": 1000, "rating": "safe"}])  # dup
asked = []


def fetch(url):
    asked.append(url)
    if "dapi" in url:
        return json.dumps(POSTS if "pid=0" in url else []).encode()
    n = int(url.rsplit("/", 1)[1].split(".")[0])
    return picture(3 if n == 52 else n)        # 52 is a re-upload of 3


def main():
    n = charlib.download("Mona", "mona (genshin impact)", 6, log=lambda *_: None, fetch=fetch)
    imgs = sorted(f.name for f in (charlib.cdir("Mona") / "images").glob("*"))
    assert n == 6 and len(imgs) == 6 and "50.jpg" not in imgs and "51.jpg" not in imgs
    q = asked[0]
    assert "mona_%28genshin_impact%29" in q and "solo" in q and "-comic" in q and "-monochrome" in q
    # more: keeps what it has, skips the duplicate, the small one and the questionable one
    n2 = charlib.download("Mona", "mona_(genshin_impact)", 20, log=lambda *_: None, fetch=fetch)
    imgs2 = sorted(f.name for f in (charlib.cdir("Mona") / "images").glob("*"))
    assert n2 == 8 and "52.jpg" not in imgs2, imgs2
    charlib.remove_image("Mona", imgs2[0])
    assert len(list((charlib.cdir("Mona") / "images").glob("*"))) == 7
    meta = json.loads((charlib.cdir("Mona") / "meta.json").read_text())
    assert Path(imgs2[0]).stem in meta["removed"]
    ls = charlib.listing()
    assert ls[0]["name"] == "Mona" and ls[0]["images"] == 7 and ls[0]["tag"] == "mona_(genshin_impact)"
    # a project uses it: training/Mona, shown first in the LoRA picker, labelled Mona
    projects.create("RPG")
    r = charlib.use_in_project("Mona", "RPG")
    assert r["copied"] == 7 and r["selected"] == 7 and r["total"] == 7
    tr = style.config_for("RPG")["train"]
    assert all(t["character"] == "Mona" and t["path"].startswith("training/Mona/") for t in tr)
    assert charlib.use_in_project("Mona", "RPG")["selected"] == 0                # already selected: not doubled
    c = style.candidates("RPG")
    assert c and all(x["path"].startswith("training/Mona/") and x["suggest"] == "Mona" for x in c[:7])
    # backup repo round trip
    pushed = {}
    projects.hf_push = lambda name, repo, local, path, log: pushed.setdefault(path, Path(local).read_bytes())
    config.HF_SYNC_REPO, config.HF_TOKEN = "me/b", "t"
    assert charlib.push("Mona")
    import shutil
    shutil.rmtree(charlib.cdir("Mona"))
    zp = Path(tempfile.mkdtemp()) / "m.zip"
    zp.write_bytes(pushed["charlib/mona.zip"])
    projects.hf_pull = lambda name, repo, path, log: zp
    assert charlib.restore_missing(lambda *_: None, files=["charlib/mona.zip", "backups/x.zip"]) == 1
    assert len(list((charlib.cdir("Mona") / "images").glob("*"))) == 7
    assert charlib.restore_missing(lambda *_: None, files=["charlib/mona.zip"]) == 0       # already here
    # a board that returns nothing for the filtered search: falls back to fewer filters; uses file_url when given
    seen_urls = []

    def picky(url):
        seen_urls.append(url)
        if "dapi" in url:
            if "comic" in url:
                return b"[]"
            if "pid=0" not in url:
                return b"[]"
            return json.dumps([{"id": 900 + i, "file_url": f"https://cdn.example/x{i}.jpg", "directory": 1,
                                "image": "wrong.jpg", "width": 900, "height": 900, "rating": "general",
                                "tags": "1girl solo" + (" comic" if i == 0 else "")} for i in range(3)]).encode()
        return picture(int(url.rsplit("x", 1)[1].split(".")[0]) + 40)
    logs = []
    n3 = charlib.download("Klee", "klee_(genshin_impact)", 5, log=logs.append, fetch=picky)
    assert n3 == 2, logs                                   # the "comic"-tagged post is dropped here
    assert any("fewer filters" in x for x in logs) and any("cdn.example/x1.jpg" in u for u in seen_urls)
    assert not any("wrong.jpg" in u for u in seen_urls)
    logs.clear()
    assert charlib.download("Nobody", "nobody_(x)", 5, log=logs.append, fetch=lambda u: b"[]") == 0
    assert any("found no new images" in x for x in logs) and any("No images saved" in x for x in logs)
    # "More" adds NEW images even when the set already has the asked number, and skips ones already used
    before = len(list((charlib.cdir("Mona") / "images").glob("*")))
    extra_posts = [{"id": 200 + i, "directory": "ab", "image": f"{200 + i}.jpg", "width": 900, "height": 1100,
                    "rating": "safe"} for i in range(5)]
    POSTS.extend(extra_posts)
    n4 = charlib.download("Mona", "mona_(genshin_impact)", 3, log=lambda *_: None, fetch=fetch)
    assert n4 == before + 3, (n4, before)
    # extra tags go into every search
    asked.clear()
    charlib.download("Mona", "mona_(genshin_impact)", 1, log=lambda *_: None, fetch=fetch, extra="official_art, score:>=50")
    assert "official_art" in asked[0] and "score%3A%3E%3D50" in asked[0]
    # a set made by the image model: varied shots, plain model, checked, into the library
    vs = {charlib.variety(i) for i in range(30)}
    assert len(vs) == 30                                       # every image a different combination
    made = []
    projects.create("GEN")

    def fake_gen(project, prompt, **kw):
        made.append((prompt, kw))
        fn = f"g{len(made)}.png"
        (projects.pdir(project) / "art").mkdir(exist_ok=True)
        Image.new("RGB", (64, 64)).save(projects.pdir(project) / "art" / fn)
        return [fn] if len(made) != 3 else []                  # the 3rd fails its check: nothing kept
    k = charlib.generate_set("GEN", "Mona", "mona_(genshin_impact)", 6, look="witch hat, purple twintails",
                             log=lambda *_: None, generate=fake_gen)
    assert k == 5 and len(made) == 6
    pr, kw = made[0]
    assert pr.startswith("mona (genshin impact), 1girl, solo, witch hat, purple twintails, full body")
    assert kw["plain"] is True and kw["style"] == "none" and kw["check"] is True and kw["height"] == 1216
    assert len([f for f in (charlib.cdir("Mona") / "images").glob("gen_*")]) == 5
    # reset: everything gone (here, the project's training copies, the repo file); it can be downloaded again
    deleted = []

    class FakeApi:
        def delete_file(self, path, **kw):
            deleted.append(path)
    projects._hf = lambda: FakeApi()
    charlib.use_in_project("Mona", "RPG")
    assert (projects.pdir("RPG") / "training" / "Mona").exists()
    n5 = charlib.reset("Mona", "RPG", log=lambda *_: None)
    assert n5 > 0 and not charlib.cdir("Mona").exists() and not (projects.pdir("RPG") / "training" / "Mona").exists()
    assert deleted == ["charlib/mona.zip"] and not [c for c in charlib.listing() if c["name"] == "Mona"]
    assert charlib.download("Mona", "mona_(genshin_impact)", 3, log=lambda *_: None, fetch=fetch) == 3   # fresh again
    print("  charlib OK (safe solo images by tag, small/duplicate/unsafe skipped, more keeps the set, removals stick, "
          "used by a project with labels, synced to the backup repo)")
    print("ALL CHARLIB TESTS PASSED")


def test_off_model():
    """Posts tagged as another outfit/colour/cosplay are skipped, and so are colour outliers (by the board's tags)."""
    def tagged(i, t):
        return {"id": 700 + i, "directory": "ab", "image": f"{700 + i}.jpg", "width": 900, "height": 1100,
                "rating": "safe", "tags": "1girl solo " + t}
    posts = [tagged(0, "purple_hair purple_eyes witch_hat"), tagged(1, "purple_hair purple_eyes"),
             tagged(2, "purple_hair purple_eyes twintails"), tagged(3, "purple_hair purple_eyes streaked_hair"),
             tagged(4, "purple_hair purple_eyes alternate_costume swimsuit"),   # another outfit
             tagged(5, "blonde_hair purple_eyes"),                              # a recolour nobody tagged as one
             tagged(6, "purple_hair blue_eyes"),                                # eyes wrong
             tagged(7, "purple_hair purple_eyes cosplay"),
             tagged(8, "smile")]                                                # no colours: kept
    logs = []
    got = charlib.search("mona", 3, logs.append, lambda u: json.dumps(posts if "pid=0" in u else []).encode())
    ids = sorted(p["id"] for p in got)
    assert ids == [700, 701, 702, 703, 708], (ids, logs)
    assert any("skipped 2 image(s) tagged as another outfit" in l for l in logs)
    assert any("skipped 2 image(s) whose hair or eye colour" in l and "purple hair" in l for l in logs), logs
    # asking for variants on purpose keeps them
    got = charlib.search("mona", 3, logs.append, lambda u: json.dumps(posts if "pid=0" in u else []).encode(),
                         keep_variants=True)
    assert 704 in [p["id"] for p in got]
    print("  off-model filter OK (alternate outfits/colours/cosplay skipped, colour outliers dropped by the board's "
          "own tags)")


if __name__ == "__main__":
    main()
    test_off_model()
