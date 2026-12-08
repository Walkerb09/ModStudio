"""Qwen's art pipeline tools and the visual library: Civitai search (SFW, SDXL family), approval before any download,
training sets, style picks, training, character tests, notes, and a full chat turn using them.
Run: python3 tests/test_artpipe.py"""
import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from PIL import Image  # noqa: E402
from studio import artpipe, charlib, charlora, coder, llm, projects, style, vislib, web  # noqa: E402
from test_charlora import Resp, sdxl_lora  # noqa: E402

os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey")


def png(color=(200, 30, 30), size=(64, 64)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


CIVITAI = {"items": [
    {"id": 1, "name": "Spicy Kaguya", "nsfw": True, "stats": {"downloadCount": 9},
     "modelVersions": [{"id": 11, "baseModel": "Illustrious", "files": [{"name": "k.safetensors", "sizeKB": 1000}]}]},
    {"id": 2, "name": "Kaguya SD15", "nsfw": False, "stats": {"downloadCount": 500},
     "modelVersions": [{"id": 21, "baseModel": "SD 1.5", "files": [{"name": "k15.safetensors", "sizeKB": 1000}]}]},
    {"id": 3, "name": "Kaguya Shinomiya (Love is War)", "nsfw": False, "nsfwLevel": 1, "stats": {"downloadCount": 40000},
     "modelVersions": [{"id": 31, "name": "v2 Illustrious", "baseModel": "Illustrious", "trainedWords": ["shinomiya kaguya", "hair ribbon"],
                        "files": [{"name": "kaguya_ill.safetensors", "sizeKB": 223000}],
                        "images": [{"url": "https://image.civitai.com/x/racy.jpeg", "nsfwLevel": 4},
                                   {"url": "https://image.civitai.com/x/ok.jpeg", "nsfwLevel": 1}]}]},
    {"id": 4, "name": "Kaguya pickle", "nsfw": False,
     "modelVersions": [{"id": 41, "baseModel": "Pony", "files": [{"name": "k.ckpt", "sizeKB": 1000}]}]},
    {"id": 5, "name": "Kaguya Pony", "nsfw": False, "stats": {"downloadCount": 700},
     "modelVersions": [{"id": 51, "name": "v1", "baseModel": "Pony", "trainedWords": [],
                        "files": [{"name": "kp.safetensors", "sizeKB": 50000}], "images": []}]}]}
FETCHED = []


def fake_get(url, limit=0):
    FETCHED.append(url)
    if "api/v1/models?" in url:
        assert "nsfw=false" in url and "types=LORA" in url
        return json.dumps(CIVITAI).encode()
    assert "racy" not in url, "fetched an NSFW preview"
    return png((10, 10, 10), (600, 900))


def make_project():
    projects.create("swap")
    p = projects.pdir("swap")
    pics = p / "game" / "www" / "img" / "pictures"
    pics.mkdir(parents=True)
    for i in range(4):
        Image.new("RGB", (816, 624), (40 * i, 80, 120)).save(pics / f"cg_{i:02d}.png")
    (p / "game" / "www" / "data").mkdir(parents=True)
    (p / "game" / "www" / "data" / "Actors.json").write_text(json.dumps([None, {"id": 1, "name": "Mona", "faceName": ""}]))
    projects.save_settings("swap", {"engine": "rpgmaker"})
    return p


def ctx_run(reply, **opts):
    statuses, out = [], None
    for ev in artpipe.run("swap", reply, None, **opts):
        if ev[0] == "status":
            statuses.append(ev[1])
        else:
            out = ev[1]
    return out[0], out[1], statuses


def test_search():
    res = artpipe.search_civitai("kaguya", get=fake_get)
    assert [r["name"] for r in res] == ["Kaguya Shinomiya (Love is War)", "Kaguya Pony"], res
    assert res[0]["url"] == "https://civitai.com/models/3?modelVersionId=31" and res[0]["file_mb"] == 218
    assert res[0]["preview"].endswith("ok.jpeg") and res[1]["preview"] is None
    web.enabled = lambda: False
    note, imgs, _ = ctx_run("<<<LORASEARCH kaguya>>>", get=fake_get)
    assert "needs web access" in note and not imgs
    web.enabled = lambda: True
    FETCHED.clear()
    note, imgs, _ = ctx_run("<<<LORASEARCH kaguya shinomiya>>>", get=fake_get)
    assert "1. Kaguya Shinomiya (Love is War) [v2 Illustrious] base Illustrious, 40000 downloads" in note
    assert "triggers: shinomiya kaguya, hair ribbon" in note and len(imgs) == 1 and imgs[0].startswith("data:image/jpeg")
    assert not any("racy" in u for u in FETCHED)
    print("  search OK (SFW only, SDXL family, .safetensors only, previews shown to Qwen)")


def test_propose():
    web.check_url = lambda u: u
    data = sdxl_lora(TMP / "kag.safetensors", {"shinomiya kaguya": 5}).read_bytes()

    class Opener:
        def open(self, req, timeout=None):
            return Resp(data, {"Content-Disposition": 'attachment; filename="kaguya_ill.safetensors"'}, req.full_url)

    def approve_soon(approve, note=""):
        def go():
            for _ in range(200):
                pend = artpipe.proposals("pending")
                if pend:
                    artpipe.decide(pend[0]["id"], approve, note)
                    return
                time.sleep(0.02)
        threading.Thread(target=go, daemon=True).start()
    # nothing is downloaded before the answer, and the answer is waited for
    approve_soon(True)
    note, _, st = ctx_run('<<<LORAPROPOSE {"pick": 1, "name": "Kaguya", "look": "black hair, red eyes", "weight": 0.75,'
                          ' "why": "previews match"}>>>', get=fake_get, opener=Opener(), sleep=lambda s: time.sleep(0.01))
    assert "Approved and imported Kaguya" in note and "weight 0.75" in note, note
    assert any("Waiting for your approval" in s for s in st)
    m = charlora.get("kaguya")
    assert m["source"] == "https://civitai.com/models/3?modelVersionId=31" and m["triggers"] == ["shinomiya kaguya", "hair ribbon"]
    assert [x["name"] for x in charlora.enabled("swap")] == ["Kaguya"]
    done = [p for p in artpipe.proposals() if p["status"] == "approved"]
    assert done and artpipe.preview_file(done[0]["id"]).exists()
    # rejected: nothing imported, Qwen told why
    approve_soon(False, "wrong outfit")
    note, _, _ = ctx_run('<<<LORAPROPOSE {"pick": 2, "name": "KaguyaP"}>>>', get=fake_get, opener=Opener(),
                         sleep=lambda s: time.sleep(0.01))
    assert "REJECTED" in note and "wrong outfit" in note
    try:
        charlora.get("kaguyap")
        raise SystemExit("imported a rejected LoRA")
    except FileNotFoundError:
        pass
    # nobody answers: it gives up waiting, still nothing downloaded
    note, _, _ = ctx_run('<<<LORAPROPOSE {"url": "https://civitai.com/models/5?modelVersionId=51", "name": "Late"}>>>',
                         get=fake_get, opener=Opener(), approval_wait=0, sleep=lambda s: None)
    assert "hasn't answered" in note and artpipe.proposals("pending")
    for p in artpipe.proposals("pending"):
        artpipe.decide(p["id"], False)
    note, _, _ = ctx_run('<<<LORAPROPOSE {"url": "https://evil.example/x.safetensors", "name": "Bad"}>>>')
    assert "failed" in note and not artpipe.proposals("pending")
    print("  proposals OK (waits for approval, approve imports + enables, reject/timeout import nothing, bad hosts refused)")


def test_charset_and_style():
    def fake_download(name, tag, count, log=print, check=False, extra="", **k):
        d = charlib.cdir(name) / "images"
        d.mkdir(parents=True, exist_ok=True)
        for i in range(3):
            (d / f"{i}.png").write_bytes(png((0, 0, 30 * i)))
        (charlib.cdir(name) / "meta.json").write_text(json.dumps({"name": name, "tag": tag}))
        log(f"downloaded {count} of {tag}")
        return 3
    note, imgs, st = ctx_run('<<<CHARSET {"name": "Kaguya", "tag": "shinomiya_kaguya", "count": 30}>>>',
                             charlib_download=fake_download)
    assert "3 new images" in note and "3 selected" in note and len(imgs) == 3 and "downloaded 30 of shinomiya_kaguya" in st
    note, _, _ = ctx_run("<<<STYLEIMAGES pictures>>>")
    assert "game/www/img/pictures/cg_00.png" in note and "[ ]" in note
    note, _, _ = ctx_run('<<<STYLEPICK {"add": [["game/www/img/pictures/cg_00.png", "Mona"], ["game/www/img/pictures/cg_01.png", ""],'
                         ' ["game/www/data/Actors.json", "x"]]}>>>')
    assert "5 selected" in note and "Kaguya 3" in note and "Mona 1" in note and "Actors.json" in note, note
    cfg = style.config_for("swap")
    assert {t["path"] for t in cfg["train"]} >= {"game/www/img/pictures/cg_00.png", "game/www/img/pictures/cg_01.png"}
    note, _, _ = ctx_run('<<<STYLEPICK {"remove": ["game/www/img/pictures/cg_01.png"]}>>>')
    assert "4 selected" in note

    def fake_train(name, log=print, cancel=None, **k):
        log("step 100/1000")
        style.save_config(name, {"use_lora": True, "lora": {"base": "noobai", "file": "/x", "trigger": "swap_style",
                                                             "characters": [{"name": "Mona", "count": 1}, {"name": "Kaguya", "count": 3}]}})
        return "trained in 41 min"
    note, _, st = ctx_run("<<<TRAINSTYLE>>>", train=fake_train, wait_model=False)
    assert "trained in 41 min" in note and "Kaguya (3 images)" in note and "step 100/1000" in st
    print("  CHARSET / STYLEIMAGES / STYLEPICK / TRAINSTYLE OK")


def test_testchars_and_library():
    from studio import art
    p = projects.pdir("swap")
    (p / "art").mkdir(exist_ok=True)

    def fake_generate(name, prompt, **k):
        f = f"test_{k['characters'][0].lower()}.png"
        (p / "art" / f).write_bytes(png((90, 0, 0), (832, 1216)))
        (p / "art" / (f + ".json")).write_text(json.dumps({"check": {"score": 6 if "kag" in f else 9, "ok": True,
                                                                     "problems": ["ribbon missing"] if "kag" in f else []}}))
        return [f]
    art.generate = fake_generate
    art.model_id = lambda name: "noobai"
    note, imgs, _ = ctx_run("<<<TESTCHARS Kaguya>>>")
    assert "Kaguya: score 6 - ribbon missing" in note and len(imgs) == 1, note
    rec = vislib.get("Kaguya")
    assert rec["tests"][-1]["score"] == 6 and rec["tests"][-1]["setup"]["lora"] == "imported:kaguya"
    assert rec["tests"][-1]["setup"]["weight"] == 0.75 and rec["best"]["score"] == 6
    note, _, _ = ctx_run("<<<VISNOTE Kaguya: 'red hair ribbon' in the prompt brings the ribbon back at weight 0.75>>>\n"
                         "<<<VISNOTE style swap: soft cel shading, thin dark outlines>>>")
    assert "saved for character Kaguya" in note and "saved for style swap" in note
    blk = vislib.prompt_block("swap", "draw kaguya in the classroom")
    assert "Character Kaguya:" in blk and "best test so far: score 6" in blk and "red hair ribbon" in blk
    assert "Style swap:" in blk and "thin dark outlines" in blk
    projects.create("other")
    assert "Kaguya" in vislib.prompt_block("other", "swap the hero for Kaguya")       # other projects learn too
    assert vislib.prompt_block("other", "translate the menus") == ""
    sp = coder.system_prompt("swap", "kaguya")
    assert "ART PIPELINE tools" in sp and "Visual library" in sp
    print("  TESTCHARS + visual library OK (tests recorded with their setup, notes shared across projects)")


def test_turn():
    """A chat turn: Qwen calls a pipeline tool, sees the result, then finishes."""
    seen = []

    def fake_stream(msgs, think=False, timeout=None, extra=None):
        seen.append(msgs)
        last = msgs[-1]["content"]
        text = last if isinstance(last, str) else " ".join(x.get("text", "") for x in last if x.get("type") == "text")
        if "VISNOTE saved" in text:
            reply = "Noted the shading for next time."
        else:
            reply = "Let me remember the style.\n<<<VISNOTE style swap: backgrounds are watercolor>>>"
        yield ("text", reply)
        yield ("finish", "stop")
    llm.chat_stream = fake_stream
    evs = list(coder.turn("swap", "remember how the backgrounds look", think=False, check=False))
    assert any(e["t"] == "tools" and "art pipeline: VISNOTE" in str(e["v"]) for e in evs)
    assert len(seen) == 2 and "watercolor" in json.dumps(vislib.get("swap", "style"))
    print("  chat turn OK (tool runs mid-turn, Qwen sees the result and continues)")


if __name__ == "__main__":
    make_project()
    test_search()
    test_propose()
    test_charset_and_style()
    test_testchars_and_library()
    test_turn()
    print("ALL ART PIPELINE TESTS PASSED")
