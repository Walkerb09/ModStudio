"""Image check tests (no GPU: torch, the pipeline and Qwen are stand-ins). Run: python3 tests/test_artcheck.py"""
import json
import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image  # noqa: E402

torch = types.ModuleType("torch")


class Gen:
    def __init__(self, *_):
        self.seed = None

    def manual_seed(self, s):
        self.seed = s


torch.Generator = Gen
sys.modules["torch"] = torch

from studio import art, artcheck, llm, projects, style  # noqa: E402


class Pipe:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        n = len(self.calls)
        return types.SimpleNamespace(images=[Image.new("RGB", (64, 64), (n * 40 % 255, 100, 100))])


def setup():
    projects.create("G")
    projects.save_settings("G", {"art_model": "noobai", "art_hires": "off"})
    p = projects.pdir("G")
    (p / "game").mkdir(exist_ok=True)
    from PIL import ImageDraw
    for f, c in (("lumi.png", (240, 150, 190)), ("both.png", (10, 10, 10)), ("aria.png", (200, 30, 30))):
        im = Image.new("RGB", (300, 400), (255, 255, 255))
        d = ImageDraw.Draw(im)
        d.ellipse((80, 40, 220, 180), fill=c)
        d.rectangle((90, 180, 210, 390), fill=(60, 70, 140))
        im.save(p / "game" / f)
    style.save_config("G", {"train": [{"path": "game/both.png", "character": "Lumi, Aria"},
                                      {"path": "game/lumi.png", "character": "Lumi"},
                                      {"path": "game/aria.png", "character": "Aria"}],
                            "lora": {"characters": [{"name": "Lumi", "tag": "lumi_g", "look": ["pink hair", "blue dress"]}]}})
    art.downloaded = lambda mid: True
    pipe = Pipe()
    art._load = lambda kind, mid="sdxl": pipe
    art._set_ip_adapter = lambda *a, **k: None
    art._set_loras = lambda *a, **k: None
    return pipe


def test_references():
    refs = artcheck.references("G", ["Lumi", "aria", "Nobody"])
    assert refs == {"Lumi": "game/lumi.png", "aria": "game/aria.png"}, refs         # solo images preferred
    assert artcheck.merge_tags("a, B", "b, c, ", "") == "a, B, c"
    print("  references OK (solo training image per character, tags merged without duplicates)")


def test_blank_refs():
    from PIL import ImageDraw
    p = projects.pdir("G")
    Image.new("RGB", (300, 400), (255, 255, 255)).save(p / "game" / "white.png")          # hit-flash style copy
    Image.new("RGBA", (300, 400), (0, 0, 0, 0)).save(p / "game" / "empty.png")
    real = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(real)
    d.ellipse((40, 20, 160, 140), fill=(250, 220, 200, 255))
    d.rectangle((50, 140, 150, 290), fill=(120, 60, 160, 255))
    d.polygon([(30, 60), (100, 0), (170, 60)], fill=(60, 30, 90, 255))
    real.save(p / "game" / "fate.png")
    assert art.is_blank(Image.open(p / "game" / "white.png")) and art.is_blank(Image.open(p / "game" / "empty.png"))
    assert not art.is_blank(real) and not art.is_blank(Image.open(p / "game" / "lumi.png"))
    cfg = style.config_for("G")
    saved = dict(cfg)
    cfg["train"] = cfg["train"] + [{"path": "game/white.png", "character": "Fate"},
                                   {"path": "game/empty.png", "character": "Fate"},
                                   {"path": "game/fate.png", "character": "Fate"}]
    style.save_config("G", cfg)
    assert artcheck.references("G", ["Fate"]) == {"Fate": "game/fate.png"}               # blank ones skipped
    style.save_config("G", {"char_refs": {"Fate": "game/white.png"}})                    # a blank pick is ignored
    assert artcheck.references("G", ["Fate"]) == {"Fate": "game/fate.png"}
    style.save_config("G", {"char_refs": {"Lumi": "game/both.png"}})                     # a real pick wins
    assert artcheck.references("G", ["Lumi"]) == {"Lumi": "game/both.png"}
    d2, rows = style.prepare_dataset("G", "noobai", lambda *_: None, caption_fn=lambda rel: "1girl")
    assert not any("white" in r["file_name"] for r in rows) and len(rows) == len(cfg["train"]) - 2
    style.save_config("G", {"train": saved["train"], "char_refs": {}})
    print("  blank refs OK (blank/one-colour images skipped for checks and training; your 👤 pick is used)")


def test_retry(pipe):
    seen = []
    verdicts = [
        {"score": 4, "ok": False, "problems": ["Lumi: hair is blonde, should be pink"], "add": "pink hair",
         "avoid": "blonde hair"},
        {"score": 6, "ok": False, "problems": ["Lumi: missing hair ribbon"], "add": "hair ribbon, pink hair",
         "avoid": ""},
        {"score": 9, "ok": True, "problems": [], "add": "", "avoid": ""},
    ]

    def fake_chat(msgs, **kw):
        content = msgs[0]["content"]
        seen.append(content)
        return json.dumps(verdicts[len(seen) - 1])
    llm.chat = fake_chat
    logs = []
    files = art.generate("G", "1girl, smile, waving", style="none", seed=5, count=1, characters=["Lumi"],
                         progress=logs.append)
    assert len(files) == 1 and len(pipe.calls) == 3
    # the 2nd and 3rd tries carry Qwen's fixes, with a new seed each time
    assert "pink hair" in pipe.calls[1]["prompt"] and "blonde hair" in pipe.calls[1]["negative_prompt"]
    assert pipe.calls[2]["prompt"].count("pink hair") == 1 and "hair ribbon" in pipe.calls[2]["prompt"]
    assert "blonde hair" in pipe.calls[2]["negative_prompt"]
    # Qwen saw: instructions, the new image, Lumi's solo reference; her usual look and the request in the text
    c = seen[0]
    assert [x["type"] for x in c] == ["text", "image_url", "image_url"]
    assert "pink hair, blue dress" in c[0]["text"] and "1girl, smile, waving" in c[0]["text"]
    assert "IMAGE 2 is the game's own art of Lumi" in c[0]["text"]
    d = projects.pdir("G") / "art"
    meta = json.loads((d / (files[0] + ".json")).read_text())
    assert meta["check"]["ok"] and meta["tries"] == 3 and meta["seed"] == 5 + 2 * 7919
    assert len(list((d / "rejected").glob("*.png"))) == 2
    assert any("passed (9/10)" in m for m in logs) and any("hair is blonde" in m for m in logs)
    print("  retry OK (failed checks retried with Qwen's fixes and new seeds; passing image kept, 2 rejected)")


def test_best_and_off(pipe):
    pipe.calls.clear()
    scores = iter([5, 6.5, 3])
    llm.chat = lambda msgs, **kw: json.dumps({"score": next(scores), "ok": False, "problems": ["pose wrong"]})
    logs = []
    files = art.generate("G", "1girl, sitting", style="none", seed=1, count=1, characters=["Lumi"],
                         progress=logs.append)
    meta = json.loads((projects.pdir("G") / "art" / (files[0] + ".json")).read_text())
    assert meta["check"]["score"] == 6.5 and meta["seed"] == 1 + 7919                # best of 3 kept
    assert any("keeping the best (6.5/10)" in m for m in logs)
    # checking off: one try, no Qwen call
    pipe.calls.clear()
    llm.chat = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Qwen called"))
    art.generate("G", "1girl", style="none", count=2, check=False)
    assert len(pipe.calls) == 2
    # Qwen unreachable: images still made, unchecked
    pipe.calls.clear()

    def down(*a, **k):
        raise RuntimeError("Model call failed: connection refused")
    llm.chat = down
    logs.clear()
    files = art.generate("G", "1girl", style="none", count=2, progress=logs.append)
    assert len(files) == 2 and len(pipe.calls) == 2 and any("couldn't check" in m for m in logs)
    print("  best/off OK (best try kept when none pass; off = single try; Qwen down = unchecked, no crash)")


def test_prefix_look():
    style.save_config("G", {"use_lora": True, "lora": {"file": str(TMP / "x.safetensors"), "base": "noobai",
                                                       "trigger": "g_style", "characters": [
                                                           {"name": "Lumi", "tag": "lumi_g", "look": ["pink hair", "blue dress"]},
                                                           {"name": "Aria", "tag": "aria_g", "look": ["red armor"]}]}})
    (TMP / "x.safetensors").write_bytes(b"x")
    assert style.prompt_prefix("G", "noobai", ["Lumi"]) == "g_style, lumi_g, pink hair, blue dress"
    assert style.prompt_prefix("G", "noobai", ["Lumi", "Aria"]) == "g_style, lumi_g, aria_g"   # no colour mixing
    pr, dr = style.drop_conflicts("G", "noobai", "1girl, blonde hair, green eyes, smile, beach", ["Lumi"])
    assert pr == "1girl, green eyes, smile, beach" and dr == ["blonde hair"], (pr, dr)   # no eye colour known: kept
    # Aria's hair colour isn't known, so "black hair" might be hers: kept
    assert style.drop_conflicts("G", "noobai", "2girls, pink hair, black hair, hug", ["Lumi", "Aria"])[1] == []
    cfg = style.config_for("G")
    cfg["lora"]["characters"][1]["look"] = ["black hair", "red armor"]
    style.save_config("G", cfg)
    pr, dr = style.drop_conflicts("G", "noobai", "2girls, pink hair, black hair, blonde hair, hug", ["Lumi", "Aria"])
    assert dr == ["blonde hair"] and "pink hair" in pr and "black hair" in pr, (pr, dr)
    assert style.drop_conflicts("G", "noobai", "2girls, blonde hair", ["Lumi", "Mira"])[1] == []   # Mira untrained
    # body type: chest size and height follow the same rule
    cfg = style.config_for("G")
    cfg["lora"]["characters"][0]["look"] = ["pink hair", "blue dress", "small breasts", "petite", "slim"]
    style.save_config("G", cfg)
    pr, dr = style.drop_conflicts("G", "noobai", "1girl, large breasts, tall, smile, small breasts", ["Lumi"])
    assert dr == ["large breasts", "tall"] and pr == "1girl, smile, small breasts", (pr, dr)
    assert style.drop_conflicts("G", "noobai", "1girl, curvy, smile", ["Lumi"])[1] == []   # build words aren't exclusive
    pr, dr = style.drop_conflicts("G", "noobai", "1girl, dark skin, short hair, smile", ["Lumi"])
    assert dr == [] and "dark skin" in pr          # Lumi's skin/hair length unknown: kept
    cfg["lora"]["characters"][0]["look"] += ["pale skin", "long hair"]
    style.save_config("G", cfg)
    pr, dr = style.drop_conflicts("G", "noobai", "1girl, dark skin, short hair, smile", ["Lumi"])
    assert dr == ["dark skin", "short hair"] and pr == "1girl, smile", (pr, dr)
    sysmsg_body = __import__("studio.coder", fromlist=["x"]).system_prompt("G")
    assert "body type (build, height, chest size)" in sysmsg_body
    assert style.drop_conflicts("G", "noobai", "1girl, blonde hair", None) == ("1girl, blonde hair", [])
    assert style.drop_conflicts("G", "sdxl", "1girl, blonde hair", ["Lumi"])[1] == []      # LoRA for another model
    from studio import coder
    sysmsg = coder.system_prompt("G")
    assert "Lumi (pink hair, blue dress, small breasts, petite, slim, pale skin, long hair); Aria (black hair, red armor)" in sysmsg and "Never invent or guess" in sysmsg
    print("  prefix OK (a lone character gets their usual look; several get tags only; wrong hair colours dropped; "
          "Qwen told each look)")


def test_character_test(pipe):
    scores = {"Lumi": 9, "Aria": 4}

    def fake_chat(msgs, **kw):
        t = msgs[0]["content"][0]["text"]
        who = "Aria" if "art of Aria" in t else "Lumi"     # (the prompt's own examples mention Lumi)
        return json.dumps({"score": scores[who], "ok": scores[who] >= 7,
                           "problems": [] if scores[who] >= 7 else [f"{who}: hair is wrong"]})
    llm.chat = fake_chat
    logs = []
    res = style.test_characters("G", logs.append)
    by = {r["name"]: r for r in res}
    assert by["Lumi"]["score"] == 9 and by["Aria"]["score"] == 4 and by["Aria"]["problems"]
    assert any("Weak: Aria" in m for m in logs)
    assert "solo, full body" in pipe.calls[-1]["prompt"]
    print("  character test OK (each trained character drawn and scored; weak ones named)")


def test_hires(pipe):
    """The second pass: the chosen image upscaled 1.5x and refined at strength 0.35 with the same prompt."""
    projects.save_settings("G", {"art_hires": "on", "image_check": False})
    pipe.calls.clear()
    logs = []
    files = art.generate("G", "1girl, smile", style="none", seed=3, count=1, check=False, progress=logs.append)
    assert len(files) == 1 and len(pipe.calls) == 2, len(pipe.calls)
    second = pipe.calls[1]
    assert second["image"].size == (96, 96) and second["strength"] == art.HIRES_STRENGTH
    assert second["prompt"] == pipe.calls[0]["prompt"] and "width" not in second
    assert any("second pass" in m for m in logs)
    projects.save_settings("G", {"art_hires": "off"})
    print("  hires OK (upscaled 1.5x, refined at 0.35 with the same prompt)")


if __name__ == "__main__":
    pipe = setup()
    print("references"); test_references()
    print("blank refs"); test_blank_refs()
    print("retry"); test_retry(pipe)
    print("best"); test_best_and_off(pipe)
    print("prefix"); test_prefix_look()
    print("character test"); test_character_test(pipe)
    print("hires"); test_hires(pipe)
    print("ALL ART CHECK TESTS PASSED")
