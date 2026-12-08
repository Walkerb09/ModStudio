"""Anime quality: long prompts encoded in 75-token chunks (not cut at 77), and the hires second pass rules.
Run: python3 tests/test_art_quality.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=tempfile.mkdtemp(), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import art, projects  # noqa: E402


def main():
    ids = list(range(1, 161))
    rows = art._chunk_rows(ids, 49406, 49407, 0, 3)
    assert len(rows) == 3 and all(len(r) == 77 for r in rows)
    assert rows[0][0] == 49406 and rows[0][1:76] == ids[:75] and rows[0][76] == 49407
    assert rows[2][1:11] == ids[150:160] and rows[2][11] == 49407 and rows[2][12:] == [0] * 65
    empty = art._chunk_rows([], 49406, 49407, 49407, 2)[1]
    assert empty[:2] == [49406, 49407] and len(empty) == 77
    projects.create("H")
    assert art.hires_on("H", "noobai", "anime", None, 832, 1216)
    assert not art.hires_on("H", "noobai", "pixel", None, 1024, 1024)        # pixel art stays crisp pixels
    assert not art.hires_on("H", "sdxl", "anime", None, 1024, 1024)          # auto = anime models only
    assert not art.hires_on("H", "noobai", "anime", b"x", 1024, 1024)        # edits of an existing image: no
    assert not art.hires_on("H", "animagine", "anime", None, 1536, 1536)     # already big
    projects.save_settings("H", {"art_hires": "on"})
    assert art.hires_on("H", "sdxl", "anime", None, 1024, 1024)
    projects.save_settings("H", {"art_hires": "off"})
    assert not art.hires_on("H", "noobai", "anime", None, 832, 1216)
    src = (ROOT / "studio" / "art.py").read_text()
    assert "encode_long(base, ptext, ntext)" in src and "using the normal 77-token prompt" in src
    # the character library's training sets follow the Art tab's last settings
    from studio import charlib
    projects.save_settings("H", {"art_model": "noobai", "art_hires": "auto",
                                 "art_last": {"style": "painted", "width": 1216, "height": 1216, "check": False,
                                              "check_tries": 5}})
    st = charlib.set_settings("H")
    assert st["style"] == "painted" and not st["check"] and st["tries"] == 5
    assert st["square"] == (1216, 1216) and st["tall"] == (960, 1472) and "second pass" not in st["summary"]  # big already
    projects.save_settings("H", {"art_last": {"style": "rpg_portrait", "width": 1024, "height": 1024, "check": True}})
    st = charlib.set_settings("H")
    assert st["style"] == "none" and "rpg_portrait left out" in st["summary"] and st["square"] == (1024, 1024)
    assert st["tall"] == (832, 1216) and st["check"] and st["tries"] == 3 and "second pass" in st["summary"]
    calls = []
    charlib.generate_set("H", "Kaguya", "shinomiya_kaguya", count=2, look="long black hair, red eyes",
                         log=lambda *_: None, generate=lambda *a, **k: calls.append(k) or [])
    assert len(calls) == 2 and all(c["plain"] and c["style"] == "none" and c["check"] and c["check_tries"] == 3
                                   for c in calls)
    assert {(c["width"], c["height"]) for c in calls} <= {(1024, 1024), (832, 1216)}
    print("  art quality OK (long prompts chunked, hires pass rules, training sets follow the Art tab)")
    print("ALL ART QUALITY TESTS PASSED")


def test_oom_retry():
    from studio import art
    calls, said, freed = [], [], []
    art.free_gpu = lambda sound_too=False: freed.append(sound_too)

    class OutOfMemoryError(RuntimeError):
        pass

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OutOfMemoryError("CUDA out of memory. Tried to allocate 120.00 MiB")
        return "img"
    assert art._oom_retry(flaky, said.append) == "img" and len(calls) == 2 and freed == [True]
    assert "freeing unused models" in said[0]
    try:
        art._oom_retry(lambda: (_ for _ in ()).throw(OutOfMemoryError("out of memory")), said.append)
        raise SystemExit("no raise")
    except RuntimeError as e:
        assert "pkill -f studio.server" in str(e)
    try:
        art._oom_retry(lambda: (_ for _ in ()).throw(ValueError("bad size")))
        raise SystemExit("no raise")
    except ValueError:
        pass                                           # other errors pass straight through, no retry
    print("  OOM retry OK (frees memory once, then a clear message; other errors untouched)")


def test_offload():
    from studio import art
    art._pipes.clear(); art._offload["on"] = None
    os.environ["MODSTUDIO_ART_OFFLOAD"] = "auto"
    art._gpu_free_mb = lambda: 25000                     # Qwen holds ~70 of 96 GB
    assert art._decide_offload() is True
    art._offload["on"] = None; art._gpu_free_mb = lambda: 90000
    assert art._decide_offload() is False
    art._offload["on"] = None; os.environ["MODSTUDIO_ART_OFFLOAD"] = "on"
    assert art._decide_offload() is True
    os.environ["MODSTUDIO_ART_OFFLOAD"] = "auto"

    class P:
        def __init__(self, cn=False):
            self.hooks = 0
            self.controlnet = object() if cn else None
            self._exclude_from_cpu_offload = ["safety_checker"]

        def enable_model_cpu_offload(self):
            self.hooks += 1
    base, cn = P(), P(cn=True)
    said = []
    assert art._use(base, said.append) is base and base.hooks == 1 and "memory-saving" in said[0]
    art._use(base); assert base.hooks == 1                 # already active: nothing to redo
    art._use(cn); assert cn.hooks == 1 and "controlnet" in cn._exclude_from_cpu_offload
    art._use(base); assert base.hooks == 2                 # shared parts: re-hook after another pipeline ran
    art._offload["on"] = False; art._pipes.clear()
    fresh = P()
    assert art._use(fresh) is fresh and fresh.hooks == 0   # normal mode: untouched
    art.free_gpu = lambda sound_too=False: None
    n = []

    def oom_once():
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("CUDA out of memory. Tried to allocate 120.00 MiB")
        return "ok"
    said.clear()
    assert art._oom_retry(oom_once, said.append, fresh) == "ok"
    assert art._offload["on"] is True and fresh.hooks == 1 and "memory-saving mode and trying again" in said[0]
    art._offload["on"] = None; art._pipes.clear()
    print("  offload OK (auto when Qwen leaves < 40 GB, hooks re-attached per pipeline, OOM switches it on)")


if __name__ == "__main__":
    main()
    test_oom_retry()
    test_offload()
