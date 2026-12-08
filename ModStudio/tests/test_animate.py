"""Animate tests (no GPU: torch and the Wan pipeline are stand-ins). Run: python3 tests/test_animate.py"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k", HF_HOME=str(TMP / "hf"))
sys.path.insert(0, str(ROOT))

torch = types.ModuleType("torch")


class Gen:
    def __init__(self, *_):
        self.s = 0

    def manual_seed(self, s):
        self.s = s
        return self


torch.Generator = Gen
sys.modules.setdefault("torch", torch)

from PIL import Image, ImageDraw  # noqa: E402
from studio import animate, projects, style  # noqa: E402


def pic(color, alpha=False, size=(512, 768)):
    im = Image.new("RGBA" if alpha else "RGB", size, (0, 0, 0, 0) if alpha else (30, 60, 90))
    d = ImageDraw.Draw(im)
    d.ellipse((150, 200, 360, 560), fill=color + ((255,) if alpha else ()))
    return im


class Pipe:
    """Makes frames that fade from the first picture to the last one."""
    _ms_lightning = True

    def __init__(self):
        self.calls, self.adapters, self.lora = [], None, True

    def set_adapters(self, names, adapter_weights=None):
        self.adapters = (names, adapter_weights)

    def enable_lora(self):
        self.lora = True

    def disable_lora(self):
        self.lora = False

    def __call__(self, **kw):
        self.calls.append(kw)
        a, b, n = kw["image"], kw["last_image"], kw["num_frames"]
        assert a.size == (kw["width"], kw["height"]) and b.size == a.size
        for s in range(kw["num_inference_steps"]):
            kw["callback_on_step_end"](self, s, 0, {})
        return types.SimpleNamespace(frames=[[Image.blend(a, b, i / (n - 1)) for i in range(n)]])


def setup():
    projects.create("an")
    p = projects.pdir("an")
    (p / "art").mkdir(exist_ok=True)
    pic((250, 80, 80)).save(p / "art" / "start.png")
    pic((80, 250, 80)).save(p / "art" / "end.png")
    pic((250, 200, 60), alpha=True, size=(256, 256)).save(p / "art" / "sprite.png")
    (p / "game" / "movies").mkdir(parents=True, exist_ok=True)
    (p / "game" / "img" / "pictures").mkdir(parents=True, exist_ok=True)
    hub = TMP / "hf" / "hub"
    for repo, parts in ((animate.BASE_REPO, ["model_index.json", "vae", "text_encoder", "tokenizer", "scheduler"]),
                        (animate.BF16_REPO, ["transformer", "transformer_2"]),
                        (animate.LIGHTNING_REPO, animate.LIGHTNING_FILES)):
        snap = hub / ("models--" + repo.replace("/", "--")) / "snapshots" / "x"
        for part in parts:
            q = snap / part
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text("{}") if "." in part else q.mkdir(exist_ok=True)
    pipe = Pipe()
    animate._load = lambda say=None: pipe
    events = []
    style.pause_model = lambda log=print, need_mb=0, wait_s=0: events.append("pause") or True
    style.resume_model = lambda: events.append("resume")
    return pipe, events


def test_helpers():
    assert animate.frames_for(2) == 33 and animate.frames_for(0.1) == 17 and animate.frames_for(30) == 81
    assert all((animate.frames_for(s) - 1) % 4 == 0 for s in (1, 1.3, 2.7, 4.9))
    w, h = animate.video_size(512, 768, animate.SIZES["small"])
    assert w % 16 == 0 and h % 16 == 0 and abs(w * h - 480 * 832) < 40000 and h > w
    assert animate.pick(32, 8, loop=True) == [0, 4, 8, 12, 16, 20, 24, 28]
    assert animate.pick(33, 5, loop=False) == [0, 8, 16, 24, 32]
    flat, had = animate.flatten(pic((1, 2, 3), alpha=True))
    assert had and flat.mode == "RGB" and flat.getpixel((0, 0)) == (127, 127, 127)
    assert animate.flatten(pic((1, 2, 3)))[1] is False
    assert animate.cover(Image.new("RGB", (100, 300)), 64, 64).size == (64, 64)
    fr = [Image.new("RGBA", (10, 20), (i * 30, 0, 0, 255)) for i in range(6)]
    assert animate.sheet(fr).size == (60, 20) and animate.sheet(fr, 4).size == (40, 40)
    print("  helpers OK (4k+1 frames, 16-px sizes, even frame picks, flatten, sheets)")


def test_make(pipe, events):
    logs, prog = [], []
    made = animate.make("an", "art:start.png", "art:end.png", prompt="the ball turns green", seconds=2,
                        formats=["webm", "sheet", "gif", "webp"], sprite_frames=6, sprite_w=96, sprite_h=128,
                        sheet_cols=3, seed=5, progress=lambda a, b: prog.append((a, b)), say=logs.append)
    kw = pipe.calls[-1]
    assert kw["num_frames"] == 33 and kw["num_inference_steps"] == 4 and kw["guidance_scale"] == 1.0
    assert pipe.adapters[0] == ["fast_high", "fast_low"] and pipe.lora
    assert events == ["pause", "resume"], events                     # Qwen paused and always started again
    assert prog[0] == (0, 4) and prog[-1] == (4, 4)
    d = projects.pdir("an") / "anim"
    for k in ("webm", "sheet", "gif", "webp"):
        assert (d / made[k]).exists(), k
    assert len(made["frames"]) == 6 and made["sheet_grid"] == [3, 2]
    sh = Image.open(d / made["sheet"])
    assert sh.size == (96 * 3, 128 * 2)
    first, last = Image.open(d / made["frames"][0]).convert("RGB"), Image.open(d / made["frames"][-1]).convert("RGB")
    assert first.getpixel((48, 64))[0] > 200 and last.getpixel((48, 64))[1] > 200      # starts red, ends green
    gif = Image.open(d / made["gif"])
    assert gif.n_frames == 6 and gif.info.get("loop") == 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                            "stream=codec_name,nb_read_frames,width,height", "-of", "json", str(d / made["webm"])],
                           capture_output=True, text=True)
    st = json.loads(probe.stdout)["streams"][0]
    assert st["codec_name"] == "vp9" and int(st["nb_read_frames"]) == 33
    assert (projects.pdir("an") / "art" / made["sheet"]).exists()                    # in the Art gallery too
    meta = animate.listing("an")[0]
    assert meta["stem"] == made["stem"] and meta["files"]["sheet"] == made["sheet"] and meta["seed"] == 5
    print(f"  make OK (33 frames, Lightning 4 steps, Qwen paused+resumed, webm/sheet/gif/webp, {made['sprite_fps']} fps)")
    return made


def test_loop_and_alpha(pipe, events):
    events.clear()
    made = animate.make("an", "art:sprite.png", None, prompt="idle bounce", seconds=1, quality="best",
                        formats=["sheet", "webm"], sprite_frames=4, say=lambda *_: None)
    kw = pipe.calls[-1]
    assert kw["last_image"].tobytes() == kw["image"].tobytes()             # loop: back to the start
    assert kw["num_inference_steps"] == 40 and not pipe.lora
    assert "loops seamlessly" in kw["prompt"]
    assert made["frames_made"] == 16                                                   # 17 made, repeated last dropped
    d = projects.pdir("an") / "anim"
    f0 = Image.open(d / made["frames"][0])
    assert f0.mode == "RGBA" and f0.getpixel((2, 2))[3] == 0                          # transparent start: bg removed
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name:stream_tags=alpha_mode",
                            "-of", "json", str(d / made["webm"])], capture_output=True, text=True)
    assert "vp9" in probe.stdout
    print("  loop OK (end = start, last frame dropped, transparent sprite keeps its transparency, best = 40 steps)")
    return made


def test_errors_resume(pipe, events):
    events.clear()

    def boom(**kw):
        raise RuntimeError("CUDA out of memory")
    old = Pipe.__call__
    Pipe.__call__ = lambda self, **kw: boom(**kw)
    try:
        animate.make("an", "art:start.png", "art:end.png", say=lambda *_: None)
        raise AssertionError("should fail")
    except RuntimeError as e:
        assert "out of memory" in str(e)
    finally:
        Pipe.__call__ = old
    assert events == ["pause", "resume"]                                               # Qwen comes back after a failure
    assert animate._run_lock.acquire(blocking=False)
    animate._run_lock.release()
    c = threading.Event()
    c.set()
    try:
        animate.make("an", "art:start.png", "art:end.png", say=lambda *_: None, cancel=c)
        raise AssertionError("should be cancelled")
    except RuntimeError as e:
        assert "cancelled" in str(e)
    print("  errors OK (Qwen resumes after a failure; Stop cancels)")


def test_place(made, loopmade):
    p = projects.pdir("an")
    assert animate.place("an", made["stem"], "movies/Intro.webm") == "mod/files/movies/Intro.webm"
    assert (p / "mod" / "files" / "movies" / "Intro.webm").read_bytes()[:4] == b"\x1a\x45\xdf\xa3"
    assert animate.place("an", made["stem"], "movies/Intro.mp4").endswith("movies/Intro.webm")
    assert animate.place("an", made["stem"], "img/pictures/Turn.png") == "mod/files/img/pictures/Turn.png"
    assert Image.open(p / "mod" / "files" / "img" / "pictures" / "Turn.png").size == (288, 256)
    got = animate.place("an", loopmade["stem"], "sprite:spr_ball")
    assert got.startswith("mod/sprites/spr_ball") and len(list((p / "mod" / "sprites" / "spr_ball").glob("*.png"))) == 4
    try:
        animate.file_path("an", "../art/start.png")
        raise AssertionError("path escape allowed")
    except ValueError:
        pass
    animate.delete("an", loopmade["stem"])
    assert not list((p / "anim").glob(loopmade["stem"] + "*"))
    print("  place OK (webm into movies/, sheet into img/, GameMaker sprite frames, no path escapes, delete)")


def test_status_and_ui():
    st = animate.status()
    assert st["downloaded"] and st["lightning"] and st["fps"] == 16
    html = (ROOT / "studio" / "static" / "index.html").read_text()
    for s in ('id="t-animate"', '["animate","Animate"]', "/api/anim/make", "/api/anim/place", "anEndFromStart"):
        assert s in html, s
    src = (ROOT / "studio" / "server.py").read_text()
    for s in ("def api_anim_make", "def api_anim_status", "def api_anim_download", "def api_anim_list",
              "def api_anim_file", "def api_anim_place", "def api_anim_delete", 'startswith("art:")'):
        assert s in src, s
    fr = [Image.new("RGB", (32, 32), (i, i, i)) for i in range(33)]
    auto = animate.finish("an", fr, {"prompt": "auto", "loop": False}, formats=["sheet"])
    assert len(auto["frames"]) == 17 and auto["sprite_fps"] == 8.0                   # auto: 8 frames a second
    print("  status/UI OK (auto sprite count = 8 a second)")


def wait_queue(name, secs=60):
    import time as _t
    t0 = _t.time()
    while _t.time() - t0 < secs:
        if not [x for x in animate.queue(name) if x["status"] in ("queued", "running")] and not (
                animate._worker["thread"] and animate._worker["thread"].is_alive()):
            return
        _t.sleep(0.5)
    raise AssertionError("queue didn't finish: " + json.dumps(animate.queue(name))[:500])


def test_queue(pipe, events):
    from studio import coder, llm
    animate.IDLE_SECONDS = 0
    llm.LAST[0] = 0
    p = projects.pdir("an")
    (p / "mod" / "files" / "img" / "pictures").mkdir(parents=True, exist_ok=True)
    pic((200, 200, 40)).save(p / "mod" / "files" / "img" / "pictures" / "Placed.png")
    kw, pl = animate.normalise({"start": "art/start.png", "target": ["movies/A.webm", "img/pictures/A.png"],
                                "width": 64, "height": 96, "frames": 4, "transparent": True})
    assert pl == {"webm": "movies/A.webm", "sheet": "img/pictures/A.png"} and set(kw["formats"]) >= {"webm", "sheet"}
    assert kw["sprite_w"] == 64 and kw["sprite_frames"] == 4 and kw["remove_bg"] is True
    assert animate.normalise({"start": "x", "target": "sprite:spr_a"})[1] == {"sprite": "sprite:spr_a"}
    assert animate.ref_path("an", "img/pictures/Placed.png").parts[-4:] == ("files", "img", "pictures", "Placed.png")
    try:
        animate.enqueue("an", {"start": "art/nope.png"})
        raise AssertionError("missing picture accepted")
    except RuntimeError as e:
        assert "not found" in str(e)

    # Qwen's reply: two ANIMATE blocks (one bad) -> queued, told it runs after the reply
    busy = []
    orig_busy = animate.qwen_busy
    reply = ('<<<ANIMATE\n{"start": "art/start.png", "end": "art/end.png", "prompt": "turns green", "seconds": 1,'
             ' "target": ["movies/Turn.webm", "img/pictures/Turn.png"], "width": 48, "height": 64}\n>>>END\n'
             '<<<ANIMATE\n{"start": "img/pictures/Placed.png", "prompt": "bob", "seconds": 1, "target": "sprite:spr_bob",'
             ' "frames": 3}\n>>>END\n<<<ANIMATE\n{"start": "art/missing.png"}\n>>>END')
    coder.TURNS[0] += 1                                      # Qwen is still in its reply: nothing may start
    made, note, imgs = coder.run_art("an", reply)
    assert note.count("QUEUED as") == 2 and "AFTER this reply ends" in note and "NOTHING was queued" in note
    assert len([x for x in animate.queue("an") if x["status"] == "queued"]) == 2
    assert animate.qwen_busy() == "Qwen is in the middle of a reply"
    events.clear()
    animate.kick()
    import time as _t
    _t.sleep(1.5)
    assert events == [] and animate._worker["waiting"].startswith("Qwen is in the middle")   # waits for the reply
    coder.TURNS[0] -= 1
    llm.ACTIVE[0] += 1
    assert animate.qwen_busy() == "Qwen is answering"
    llm.ACTIVE[0] -= 1
    j = projects.Job("plan_build", "an")
    projects.JOBS[j.id] = j
    assert animate.qwen_busy().startswith("waiting for")      # a plan build is running
    j.done = True
    wait_queue("an")
    assert events == ["pause", "resume"], events                # both made in ONE session: Qwen paused once
    q = animate.queue("an")
    done = [x for x in q if x["status"] == "done"]
    assert len(done) == 2, q
    assert (p / "mod" / "files" / "movies" / "Turn.webm").exists()
    assert (p / "mod" / "files" / "img" / "pictures" / "Turn.png").exists()
    assert len(list((p / "mod" / "sprites" / "spr_bob").glob("*.png"))) == 3

    # the next turn hears about it (once), and the reply's end starts the queue again
    seen = {}

    def fake_turn(name, user_text, attach, images, think, extra_system, *a):
        seen["sys"] = extra_system
        yield {"t": "done"}
    kicks = []
    old_turn, old_kick = coder._turn, animate.kick
    coder._turn, animate.kick = fake_turn, lambda: kicks.append(1)
    try:
        list(coder.turn("an", "next"))
        assert "ANIMATIONS made since your last reply" in seen["sys"] and "movies/Turn.webm" in seen["sys"]
        assert "spr_bob" in seen["sys"] and kicks == [1] and coder.TURNS[0] == 0
        list(coder.turn("an", "again"))
        assert "ANIMATIONS made" not in (seen["sys"] or "")    # told only once
    finally:
        coder._turn, animate.kick = old_turn, old_kick

    # a failure is reported too, and a broken session doesn't loop
    events.clear()
    animate.enqueue("an", {"start": "art/start.png", "prompt": "fail"})
    old = Pipe.__call__
    Pipe.__call__ = lambda self, **kw: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
    try:
        animate.kick()
        wait_queue("an")
    finally:
        Pipe.__call__ = old
    fx = [x for x in animate.queue("an") if x["status"] == "failed"]
    assert fx and "out of memory" in fx[-1]["note"] and events == ["pause", "resume"]
    assert "NOT made" in animate.take_reports("an")
    print("  queue OK (Qwen's ANIMATE queued, waits for the reply/answer/plan build, one session for all, placed, "
          "reported once at the next turn, failures reported)")


if __name__ == "__main__":
    pipe, events = setup()
    print("helpers"); test_helpers()
    print("make"); made = test_make(pipe, events)
    print("loop"); loopmade = test_loop_and_alpha(pipe, events)
    print("errors"); test_errors_resume(pipe, events)
    print("place"); test_place(made, loopmade)
    print("status"); test_status_and_ui()
    print("queue"); test_queue(pipe, events)
    print("ALL ANIMATE TESTS PASSED")
