"""Game style tests (no GPU: the trainer and pipelines are stand-ins). Run: python3 tests/test_style.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageDraw  # noqa: E402

from studio import art, coder, projects, style  # noqa: E402


def pic(w, h, c=(250, 180, 200, 255)):
    """A test 'character' image: a coloured figure on a darker body, so it isn't blank or one colour."""
    from PIL import ImageDraw
    im = Image.new("RGBA", (w, h), c)
    d = ImageDraw.Draw(im)
    d.ellipse((w // 4, h // 10, w * 3 // 4, h // 2), fill=(255, 225, 205, 255))
    d.rectangle((w // 3, h // 2, w * 2 // 3, h - 2), fill=(60, 70, 140, 255))
    return im


def setup():
    projects.create("Goddess")
    p = projects.pdir("Goddess")
    g = p / "game" / "cg"
    g.mkdir(parents=True)
    for i, (w, h) in enumerate([(663, 928), (800, 600), (1280, 720)]):
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(im).ellipse((w // 4, h // 4, w * 3 // 4, h * 3 // 4), fill=(240, 150, 190, 255))
        ImageDraw.Draw(im).rectangle((w // 3, h // 2, w * 2 // 3, h * 3 // 4), fill=(60, 70, 140, 255))
        im.save(g / f"cg_lumi_{i:02d}.png")
    Image.new("RGB", (16, 16)).save(g / "tiny_icon.png")                        # too small: ignored
    for spr in ("spr_aria_idle", "spr_lumi_talk"):
        d = p / "work" / "sprites" / spr
        d.mkdir(parents=True)
        pic(96, 128, (100, 100, 255, 255)).save(d / "0.png")
        pic(96, 128, (100, 100, 255, 255)).save(d / "1.png")   # only frame 0 is offered
    projects.save_settings("Goddess", {"engine": "gamemaker", "art_model": "animagine"})
    return p


def test_candidates():
    c = style.candidates("Goddess")
    paths = [x["path"] for x in c]
    assert len(c) == 5 and "game/cg/tiny_icon.png" not in paths and not any(p.endswith("/1.png") for p in paths), paths
    assert paths[0] == "game/cg/cg_lumi_02.png"                                 # largest first
    sug = {x["path"]: x["suggest"] for x in c}
    assert sug["work/sprites/spr_aria_idle/0.png"] == "aria" and sug["game/cg/cg_lumi_00.png"] == "lumi", sug
    print("  candidates OK (largest first, one frame per sprite, character guesses)")


def test_dataset():
    style.save_config("Goddess", {"train": [
        {"path": "game/cg/cg_lumi_00.png", "character": "Lumi"}, {"path": "game/cg/cg_lumi_01.png", "character": "Lumi"},
        {"path": "game/cg/cg_lumi_02.png", "character": "Lumi, Aria"}, {"path": "work/sprites/spr_aria_idle/0.png", "character": "Aria"},
        {"path": "work/sprites/spr_lumi_talk/0.png", "character": "Lumi"}], "refs": ["game/cg/cg_lumi_00.png"]})
    caps = {"game/cg/cg_lumi_00.png": "1girl, pink hair, long hair, blue dress, smile, standing, small breasts, petite",
            "game/cg/cg_lumi_01.png": "1girl, Pink Hair, blue dress, sitting, hat",
            "game/cg/cg_lumi_02.png": "2girls, pink hair, blue dress, black hair, red armor, hug",
            "work/sprites/spr_aria_idle/0.png": "1girl, black hair, red armor",
            "work/sprites/spr_lumi_talk/0.png": "1girl, pink hair, long hair, blue dress, open mouth, small breasts, petite"}
    d, rows = style.prepare_dataset("Goddess", "noobai", lambda *_: None, caption_fn=caps.get)
    assert len(rows) == 5
    # Lumi's usual look (pink hair, long hair, blue dress: in >= half of her solo images) is left to her tag;
    # pose/expression and the one-off hat stay promptable
    assert rows[0]["text"] == "goddess_style, lumi_f2, 1girl, smile, standing", rows[0]
    assert rows[1]["text"] == "goddess_style, lumi_f2, 1girl, sitting, hat", rows[1]
    # together: both characters' looks dropped (Aria has only 1 solo image, so nothing is learned for her), and hair/eye
    # colours can't say whose they are, so they're dropped too (they'd teach the colours to mix)
    assert rows[2]["text"] == "goddess_style, lumi_f2, aria_a7, 2girls, red armor, hug", rows[2]
    assert rows[3]["text"] == "goddess_style, aria_a7, 1girl, black hair, red armor"
    looks = json.loads((d / "looks.json").read_text())
    assert looks["Lumi"][:3] == ["pink hair", "blue dress", "long hair"] and "Aria" not in looks, looks
    assert "small breasts" in looks["Lumi"] and "petite" in looks["Lumi"], looks             # body type learned too
    im = Image.open(d / rows[0]["file_name"])
    assert im.size == (1024, 1024) and im.mode == "RGB" and im.getpixel((5, 5)) == (255, 255, 255)
    meta = [json.loads(l) for l in (d / "metadata.jsonl").read_text().splitlines()]
    assert meta == rows and style.characters(style.config_for("Goddess")) == ["Aria", "Lumi"]
    w = style.balance_warnings(style.config_for("Goddess"))
    assert any("Aria has only 1 image(s)" in x for x in w) and any("Lumi has only 3" in x for x in w), w
    assert style.balance_warnings({"train": [{"path": str(i), "character": "A" if i % 2 else "B"} for i in range(10)]}) == []
    uneven = style.balance_warnings({"train": [{"path": str(i), "character": "A"} for i in range(16)] +
                                              [{"path": "x%d" % i, "character": "B"} for i in range(4)]})
    assert any("uneven: A has 16 images, B only 4" in x for x in uneven), uneven
    # expressions, eye states and poses are never saved as a look, even when they're in every image
    lk = style.core_looks([(["Fate"], ["pink hair", "closed eyes", "hand on hips", "horns", "smile"]),
                           (["Fate"], ["pink hair", "closed eyes", "hand on hips", "horns", "looking at viewer"])])
    assert lk["Fate"] == ["pink hair", "horns"], lk
    # names sharing words get only their distinctive part as a tag, and every tag is different
    ns = ["Goddess of Magic", "Goddess of Light", "Lumi"]
    tags = [style.char_tag("Goddess", n, ns) for n in ns]
    assert tags[0].startswith("magic_") and tags[1].startswith("light_") and len(set(tags)) == 3, tags
    assert style.char_tag("Goddess", "Goddess of Magic", ns) == tags[0]                       # stable
    print("  dataset OK (1024 square on white; captions: style tag + character tags + Qwen's tags minus each "
          "character's usual look)")


def test_clean_captions():
    looks = {"Lumi": ["pink hair", "purple eyes", "blue dress", "long hair"]}
    pending = [("0.png", "a.png", ["Lumi"], "1girl, pink hair, blue eyes, smile"),          # one caption mistake
               ("1.png", "b.png", ["Lumi"], "1girl, blonde hair, green eyes, smile"),        # someone else
               ("2.png", "c.png", ["Lumi"], "1girl, pink hair, purple eyes, two-tone hair"),
               ("3.png", "d.png", ["Lumi", "Aria"], "2girls, pink hair, black hair, purple eyes, red eyes, hug")]
    logs = []
    out, ex = style.clean_captions(pending, looks, logs.append)
    assert [o[1] for o in out] == ["a.png", "c.png", "d.png"] and ex[0]["path"] == "b.png", (out, ex)
    assert out[0][3] == "1girl, pink hair, smile"                       # 'blue eyes' was the caption's mistake
    assert out[2][3] == "2girls, hug"                                   # whose colour is whose? not taught
    assert any("blue eyes" in l and "caption mistake" in l for l in logs) and any("left out b.png" in l for l in logs)
    assert style.clean_captions(pending[:1], {}, logs.append)[0][0][3] == pending[0][3]   # no known look: untouched
    print("  caption cleanup OK (a contradicting tag dropped, a different-looking image left out, group colours "
          "dropped)")


def test_train():
    fake = TMP / "fake_train.py"
    fake.write_text(
        "import sys, os, time\n"
        "a = sys.argv\n"
        "out = a[a.index('--output_dir') + 1]\n"
        "assert a[a.index('--rank') + 1] == '32' and '--gradient_checkpointing' in a and a[a.index('--caption_column') + 1] == 'text'\n"
        "assert '--train_text_encoder' in a and '--random_flip' not in a\n"
        "assert a[a.index('--lr_scheduler') + 1] == 'cosine' and a[a.index('--snr_gamma') + 1] == '5.0'\n"
        "ck = int(a[a.index('--checkpointing_steps') + 1])\n"
        "assert a[a.index('--pretrained_model_name_or_path') + 1] == 'cagliostrolab/animagine-xl-4.0'\n"
        "n = int(a[a.index('--max_train_steps') + 1])\n"
        "for i in (1, n // 2, n):\n"
        "    sys.stdout.write(f'Steps:  {100*i//n}%|##  | {i}/{n} [00:01<00:01, 1.5it/s]\\r'); sys.stdout.flush()\n"
        "os.makedirs(out, exist_ok=True)\n"
        "for k in range(ck, n, ck):\n"
        "    os.makedirs(os.path.join(out, f'checkpoint-{k}'), exist_ok=True)\n"
        "    open(os.path.join(out, f'checkpoint-{k}', 'pytorch_lora_weights.safetensors'), 'wb').write(f'lora{k}'.encode())\n"
        "open(os.path.join(out, 'pytorch_lora_weights.safetensors'), 'wb').write(b'lora')\n")
    style._script_path = lambda log=print: fake
    art.downloaded = lambda mid: True
    style.gpu_free_mb = lambda: 60000                                           # plenty: Qwen keeps running
    from studio import llm
    llm.health = lambda: {"ok": True, "models": ["modstudio"]}              # Qwen is up: no waiting
    prog, logs = [], []
    # comparing the versions: the 75% checkpoint draws the characters best (the end is over-trained)
    drawn = []

    def fake_generate(name, prompt, characters=None, seed=-1, **k):
        lora = Path(style.config_for(name)["lora"]["file"]).read_bytes()
        score = {b"lora450": 9.0, b"lora300": 7.5, b"lora": 6.0}.get(lora, 5.0)
        probs = [] if score > 8 else [f"{characters[0]}: face distorted"] if lora == b"lora" else ["hair is blonde"]
        f = f"t{len(drawn)}.png"
        drawn.append((lora, characters[0], seed))
        d = style.projects.pdir(name) / "art"
        d.mkdir(parents=True, exist_ok=True)
        (d / f).write_bytes(b"png")
        (d / (f + ".json")).write_text(json.dumps({"check": {"score": score, "problems": probs}}))
        return [f]
    real_gen = art.generate
    art.generate = fake_generate
    try:
        out = style.train("Goddess", logs.append, None, lambda d, t: prog.append((d, t)))
    finally:
        art.generate = real_gen
    assert out and Path(out).read_bytes() == b"lora450" and Path(out).name == "game_style_animagine.safetensors", \
        (Path(out).read_bytes(), logs[-8:])
    assert {d[0] for d in drawn} == {b"lora300", b"lora450", b"lora"} and len({d[2] for d in drawn}) == 2
    assert any("Best: step 450 (75%)" in l and "over-train" in l for l in logs), logs[-6:]
    assert style.config_for("Goddess")["lora"]["picked"] == "step 450 (75%)"
    assert not any(style.projects.pdir("Goddess").joinpath("art").glob("t*.png"))      # comparison images removed
    assert not list((style.projects.pdir("Goddess") / "style").glob("*_step*.safetensors"))
    assert prog and prog[-1][0] == prog[-1][1] == 600, prog                    # 5 images -> 600 steps minimum
    assert not style.PAUSE_FLAG.exists() and not any("pausing Qwen" in l for l in logs)
    lora = style.config_for("Goddess")["lora"]
    assert lora["base"] == "animagine" and [c["name"] for c in lora["characters"]] == ["Aria", "Lumi"]
    print(f"  training OK ({len(prog)} progress updates, LoRA saved, characters Aria + Lumi)")


def test_pause():
    seq = iter([8000, 9000, 50000])
    style.gpu_free_mb = lambda: next(seq, 50000)
    style.time.sleep = lambda s: None
    logs = []
    assert style.pause_model(logs.append) is True and style.PAUSE_FLAG.exists()
    assert any("pausing Qwen" in l for l in logs)
    style.resume_model()
    assert not style.PAUSE_FLAG.exists()
    print("  pause OK (Qwen paused only when the GPU is too full, resumed after)")


class FakePipe:
    def __init__(self):
        self.calls = []
        self._ms_has_pixel = True

    def __getattr__(self, n):
        def f(*a, **k):
            self.calls.append((n, a, k))
        return f


def test_apply():
    assert style.prompt_prefix("Goddess", "animagine", ["Lumi", "Nobody"]) == "goddess_style, lumi_f2"
    assert style.prompt_prefix("Goddess", "sdxl", ["Lumi"]) == ""                # trained for another model
    f, sc = style.lora_for("Goddess", "animagine")
    assert f.endswith("game_style_animagine.safetensors") and sc == 0.9
    pipe = FakePipe()
    w = art._set_loras(pipe, "pixel", f, 0.9)
    assert w == {"pixel": 0.0, "gamestyle": 0.9}, w                             # the game's style wins over pixel
    assert [c[0] for c in pipe.calls] == ["load_lora_weights", "set_adapters"]
    assert pipe.calls[0][2]["weight_name"] == "game_style_animagine.safetensors"
    pipe.calls.clear()
    w = art._set_loras(pipe, "pixel", None, 0)                                  # style switched off
    assert w == {"pixel": 1.0, "gamestyle": 0.0} and [c[0] for c in pipe.calls] == ["set_adapters"]
    import types
    hub = types.ModuleType("huggingface_hub")
    hub.snapshot_download = lambda *a, **k: None
    sys.modules["huggingface_hub"] = hub
    art._pipes["img"] = "old"
    art._set_ip_adapter(pipe, True)
    assert pipe._ms_ip and "img" not in art._pipes and any(c[0] == "load_ip_adapter" for c in pipe.calls)
    art._set_ip_adapter(pipe, False)
    assert not pipe._ms_ip and any(c[0] == "unload_ip_adapter" for c in pipe.calls)
    assert style.instantstyle_scale(0.6) == {"up": {"block_0": [0.0, 0.6, 0.0]}}
    refs, s = style.ref_images("Goddess")
    assert len(refs) == 1 and refs[0].mode == "RGB" and s == 0.6
    sysmsg = coder.system_prompt("Goddess")
    assert "Trained characters, with the look the training found for them: Aria" in sysmsg and "; Lumi" in sysmsg and '"characters": ["Aria"]' in sysmsg and "interacting" in sysmsg
    assert style.prompt_prefix("Goddess", "animagine", ["Lumi", "Aria"]) == "goddess_style, lumi_f2, aria_a7"
    assert style.split_chars("Lumi, Aria and Mira") == ["Lumi", "Aria", "Mira"]
    assert style.set_look("Goddess", "lumi", "pink hair, horns , pink hair") == ["pink hair", "horns"]
    assert next(c for c in style.config_for("Goddess")["lora"]["characters"] if c["name"] == "Lumi")["look"] == \
        ["pink hair", "horns"]
    print("  apply OK (trigger + character tags, LoRA weights, style references on/off, Qwen told the characters)")


if __name__ == "__main__":
    setup()
    print("candidates"); test_candidates()
    print("dataset"); test_dataset()
    print("captions"); test_clean_captions()
    print("train"); test_train()
    print("pause"); test_pause()
    print("apply"); test_apply()
    print("ALL STYLE TESTS PASSED")
