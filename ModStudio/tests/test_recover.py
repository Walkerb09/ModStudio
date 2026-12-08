"""Recover translations from a translated build + safe re-import. Run: python3 tests/test_recover.py"""
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import adapters, config, projects  # noqa: E402

ORIG = ["おはよう、女神さま。", "今日はいい天気ですね。", "メニュー", "spr_title", "まだ訳されていない文。"]
MOD = ["Good morning, goddess.", "The weather is nice\ntoday, isn't it?", "Menu", "spr_title", "まだ訳されていない文。",
       "New line added by the mod"]


def fake_prepare(self, game, project, log):
    data = (game / "data.win").read_text(encoding="utf-8").split("|")
    w = Path(project) / "work" / "gamemaker"
    w.mkdir(parents=True, exist_ok=True)
    (w / "strings.json").write_text(json.dumps([{"i": i, "s": t} for i, t in enumerate(data)], ensure_ascii=False))


def zip_game(path, strings):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Goddess/data.win", "|".join(strings))
        z.writestr("Goddess/Goddess.exe", "MZ")


def main():
    gm = adapters.get("gamemaker")
    type(gm).prepare = fake_prepare
    config.HF_SYNC_REPO, config.HF_TOKEN = "", ""
    projects.create("G")
    projects.save_settings("G", {"engine": "gamemaker"})
    p = projects.pdir("G")
    zo = TMP / "orig.zip"
    zip_game(zo, ORIG)
    projects.import_source("G", zo, lambda *_: None, keep_upload=True)
    projects.save_settings("G", {"engine": "gamemaker"})
    gm.prepare(p / "game", p, print)
    projects.extract_strings("G", lambda *_: None)
    rows = projects.load_strings("G")
    assert len(rows) >= 3
    # one translation the user already had stays as it is
    for r in rows:
        if r["text"] == "メニュー":
            r["out"] = "Main menu"
    projects.save_strings("G", rows)
    zm = TMP / "modded.zip"
    zip_game(zm, MOD)
    logs = []
    n = projects.recover_translations("G", zm, logs.append)
    got = {r["text"]: r.get("out") for r in projects.load_strings("G")}
    assert got["おはよう、女神さま。"] == "Good morning, goddess."
    assert got["今日はいい天気ですね。"] == "The weather is nice today, isn't it?"     # old wrapping undone
    assert got["メニュー"] == "Main menu"                                              # kept
    assert not got.get("まだ訳されていない文。")                                       # still Japanese there
    assert n == 2 and "Recovered 2" in logs[-1]
    # re-importing the same game keeps every translation (and keeps a copy first)
    projects.import_source("G", zo, lambda *_: None, keep_upload=True)
    assert list((p / "work" / "strings_backups").glob("strings-*.json"))
    gm.prepare(p / "game", p, print)
    projects.extract_strings("G", lambda *_: None)
    got2 = {r["text"]: r.get("out") for r in projects.load_strings("G")}
    assert got2["おはよう、女神さま。"] == "Good morning, goddess." and got2["メニュー"] == "Main menu"
    # a different game's build doesn't match: refused, nothing changed
    zx = TMP / "other.zip"
    with zipfile.ZipFile(zx, "w") as z:
        z.writestr("x/readme.txt", "hi")
    try:
        projects.recover_translations("G", zx, lambda *_: None)
        raise AssertionError("should refuse")
    except RuntimeError:
        pass
    # an existing original backup is never replaced by a later upload
    pushed = []
    projects.hf_push = lambda *a, **k: pushed.append(a)
    config.HF_SYNC_REPO, config.HF_TOKEN = "me/b", "t"
    s = projects.settings("G")
    s["original_backup"] = {"path": "originals/G/G-original.zip", "at": "earlier"}
    projects.save_settings("G", s)
    lg = []
    projects.import_source("G", zm, lg.append, keep_upload=True)
    import time
    time.sleep(0.3)
    assert not pushed and any("was NOT replaced" in x for x in lg)
    print("  recover OK (translations from a translated build matched by line, old wraps undone, kept existing; "
          "re-import keeps translations; wrong game refused; original backup protected)")
    print("ALL RECOVER TESTS PASSED")


if __name__ == "__main__":
    main()
