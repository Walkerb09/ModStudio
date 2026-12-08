"""Sound tests (no GPU: torch and the audio pipeline are stand-ins; soundfile is replaced by a small ffmpeg/wave
shim when it isn't installed). Run: python3 tests/test_sound.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k", HF_HOME=str(TMP / "hf"))
sys.path.insert(0, str(ROOT))

try:
    import soundfile  # noqa: F401
except ImportError:                                     # shim: WAV via wave, OGG via ffmpeg
    sf = types.ModuleType("soundfile")

    def _wav_write(path, a, sr):
        a = np.asarray(a, dtype=np.float32)
        if a.ndim == 1:
            a = a[:, None]
        with wave.open(str(path), "wb") as w:
            w.setnchannels(a.shape[1])
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())

    def write(path, a, sr, format=None, subtype=None):
        path = str(path)
        if format == "OGG" or path.endswith(".ogg"):
            tmp = path + ".tmp.wav"
            _wav_write(tmp, a, sr)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", tmp, "-c:a", "libvorbis", path], check=True,
                           stdin=subprocess.DEVNULL)
            os.unlink(tmp)
        else:
            _wav_write(path, a, sr)

    def read(path, always_2d=True, dtype="float32"):
        path = str(path)
        if not path.endswith(".wav"):
            tmp = path + ".dec.wav"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, tmp], check=True, stdin=subprocess.DEVNULL)
            path = tmp
        with wave.open(path) as w:
            n, ch, sr = w.getnframes(), w.getnchannels(), w.getframerate()
            a = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float32).reshape(-1, ch) / 32767
        return a, sr
    sf.write, sf.read = write, read
    sys.modules["soundfile"] = sf

torch = types.ModuleType("torch")


class Gen:
    def __init__(self, *_):
        self.s = 0

    def manual_seed(self, s):
        self.s = s
        return self


torch.Generator = Gen
sys.modules["torch"] = torch

from studio import art, coder, projects, sound  # noqa: E402

SR = 44100


class T:                                                  # a tiny stand-in for a torch tensor
    def __init__(self, a):
        self.a = a

    @property
    def T(self):
        return T(self.a.T)

    def float(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.a


class Pipe:
    vae = types.SimpleNamespace(sampling_rate=SR)

    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        n = int(SR * kw["audio_end_in_s"])
        t = np.arange(n) / SR
        a = np.zeros((2, n), dtype=np.float32)
        on, off = int(SR * 0.3), int(SR * 1.3)              # 0.3 s silence, 1 s tone, silence after
        a[:, on:off] = 0.2 * np.sin(2 * np.pi * 440 * t[on:off])
        return types.SimpleNamespace(audios=[T(a)])


def setup():
    projects.create("snd")
    snap = TMP / "hf" / "hub" / "models--stabilityai--stable-audio-open-1.0" / "snapshots" / "x"
    (snap / "transformer").mkdir(parents=True)
    (snap / "vae").mkdir()
    pipe = Pipe()
    sound._load = lambda say=None: pipe
    return pipe


def test_tidy():
    t = np.arange(SR * 2) / SR
    a = np.zeros((SR * 2, 2), dtype=np.float32)
    a[SR // 2:SR, :] = 0.1 * np.sin(2 * np.pi * 300 * t[SR // 2:SR])[:, None]
    out = sound.tidy(a, SR)
    assert 0.5 * SR < len(out) < 0.65 * SR                             # leading/trailing silence trimmed
    assert abs(np.abs(out).max() - 10 ** (-1 / 20)) < 1e-3              # peak at -1 dBFS
    assert abs(out[0]).max() < 1e-3 and abs(out[-1]).max() < 1e-3     # faded in and out
    noise = np.random.default_rng(1).normal(0, 0.1, (SR * 3, 2)).astype(np.float32)
    lp = sound.tidy(noise, SR, loop=True)
    assert len(lp) == SR * 3 - SR // 2                                 # loop: end crossfaded into the start
    print("  tidy OK (trim, fades, -1 dB peak; loops crossfaded)")


def test_generate(pipe):
    logs = []
    files = sound.generate("snd", "magic healing chime, sparkly", seconds=1.5, count=2, steps=40, seed=7,
                           progress=logs.append)
    d = projects.pdir("snd") / "sound"
    assert len(files) == 2 and all((d / f).exists() and f.endswith(".ogg") for f in files)
    meta = json.loads((d / (files[0] + ".json")).read_text())
    assert meta["prompt"].startswith("magic") and meta["seed"] == 7 and 0.9 < meta["seconds"] < 1.3, meta
    assert pipe.calls[0]["num_inference_steps"] == 40 and abs(pipe.calls[0]["audio_end_in_s"] - 2.1) < 1e-6
    assert "music" in pipe.calls[0]["negative_prompt"]
    lst = sound.listing("snd")
    assert {x["file"] for x in lst} == set(files)
    pipe.calls.clear()
    files2 = sound.generate("snd", "rain on a tent, steady ambience", seconds=4, loop=True, seed=1)
    assert pipe.calls[0]["audio_end_in_s"] == 4
    print("  generate OK (2 clips, trimmed to the sound, metadata saved; loops generated at full length)")
    return files + files2


def test_place(files):
    p = projects.pdir("snd")
    g = p / "game"
    (g / "audio" / "se").mkdir(parents=True)
    (g / "audio" / "se" / "Door1.ogg").write_bytes(b"OggS")
    (g / "audio" / "se" / "Door1.m4a").write_bytes(b"m4a")
    out = sound.place("snd", files[0], "audio/se/Door_creak.ogg")
    assert out[0] == "mod/files/audio/se/Door_creak.ogg" and (p / out[0]).exists()
    if shutil.which("ffmpeg"):
        assert "mod/files/audio/se/Door_creak.m4a" in out                  # MV twin made because the game has m4a
    # encrypted RPG Maker
    (g / "www" / "data").mkdir(parents=True)
    (g / "www" / "data" / "System.json").write_text(json.dumps({"hasEncryptedAudio": True,
                                                                "encryptionKey": "d41d8cd98f00b204e9800998ecf8427e"}))
    out = sound.place("snd", files[0], "www/audio/se/Hit.rpgmvo")
    raw = (p / "mod/files/www/audio/se/Hit.rpgmvo").read_bytes()
    assert raw[:5] == b"RPGMV"
    key = art.rpgm_key(g)
    assert art.rpgm_decrypt(raw, key)[:4] == b"OggS"
    # GameMaker target + "game/" prefix
    assert sound.place("snd", files[0], "sound:snd_door") == ["mod/sounds/snd_door.ogg"]
    assert sound.place("snd", files[0], "game/audio/se/X.ogg")[0] == "mod/files/audio/se/X.ogg"
    print("  place OK (RPG Maker plain + .m4a twin, encrypted .rpgmvo, GameMaker sound:, game/ prefix)")


def test_gamemaker_plan(files):
    p = projects.pdir("snd")
    w = p / "work" / "sounds"
    w.mkdir(parents=True)
    (w / "sounds.json").write_text(json.dumps([
        {"name": "snd_door", "embedded": True, "format": "wav", "group": 0},
        {"name": "snd_music", "embedded": False, "format": None, "group": 1}]))
    sound.place("snd", files[0], "sound:snd_music")
    sound.place("snd", files[1], "sound:snd_new_magic")
    logs = []
    pf = sound.gm_import_plan(p, logs.append)
    plan = json.loads(pf.read_text())
    assert set(plan) == {"snd_door", "snd_new_magic"}, plan                 # audio-group sound skipped
    assert plan["snd_door"]["format"] == "wav" and not plan["snd_door"]["new"]
    assert Path(plan["snd_door"]["file"]).read_bytes()[:4] == b"RIFF"     # converted to the original's WAV
    assert plan["snd_new_magic"]["new"] and plan["snd_new_magic"]["format"] == "wav"
    assert any("audiogroup1.dat" in m for m in logs)
    gs = {x["path"]: x for x in sound.game_sounds("snd")}
    assert "audio/se/Door1.ogg" in gs and gs["sound:snd_door"]["embedded"] and not gs["sound:snd_music"]["embedded"]
    csx = (ROOT / "tools" / "ms_import_sounds.csx").read_text()
    assert "Data.EmbeddedAudio.Add" in csx and "Data.Sounds.Add" in csx
    print("  GameMaker OK (sounds converted to the replaced sound's format; audio-group sounds reported)")


def test_build_tool(pipe):
    pipe.calls.clear()
    reply = ('Adding the sound.\n<<<SOUND\n{"target": "audio/se/Chime.ogg", "prompt": "bright chime", "seconds": 1}\n'
             '>>>END')
    made, note, imgs = coder.run_art("snd", reply)
    assert made[0]["placed"] == ["mod/files/audio/se/Chime.ogg"] or made[0]["placed"][0] == "mod/files/audio/se/Chime.ogg"
    assert "[SOUND audio/se/Chime.ogg] made 1 sound(s)" in note and not imgs
    made, note, _ = coder.run_art("snd", "<<<SOUND\nnot json\n>>>END")
    assert "NO sound was made" in note
    print("  build tool OK (Qwen's SOUND blocks make and place sounds; bad requests reported)")


def test_gamemaker_routing():
    # GameMaker: a file path target becomes a sound asset (loose files are never played by GameMaker)
    projects.create("gmsnd")
    projects.save_settings("gmsnd", {"engine": "gamemaker"})
    p = projects.pdir("gmsnd")
    (p / "sound").mkdir(parents=True, exist_ok=True)
    (p / "sound" / "x.ogg").write_bytes(b"OggS")
    got = sound.place("gmsnd", "x.ogg", "audio/bgm/defeat_sad.ogg")
    assert got == ["mod/sounds/defeat_sad.ogg"] and (p / "mod" / "sounds" / "defeat_sad.ogg").exists()
    assert not list((p / "mod" / "files").rglob("*.ogg"))
    print("  GameMaker routing OK (a file path becomes the sound asset defeat_sad)")


if __name__ == "__main__":
    test_gamemaker_routing()
    pipe = setup()
    print("tidy"); test_tidy()
    print("generate"); files = test_generate(pipe)
    print("place"); test_place(files)
    print("gamemaker"); test_gamemaker_plan(files)
    print("build"); test_build_tool(pipe)
    print("ALL SOUND TESTS PASSED")
