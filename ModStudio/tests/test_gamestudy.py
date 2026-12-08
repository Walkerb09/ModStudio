"""Game study: facts from an RPG Maker game's data, Qwen's area-by-area investigation with read-only tools, the
report + brief, auto-study rules and the server routes. Run: python3 tests/test_gamestudy.py"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ.update(MODSTUDIO_HOME=str(TMP / "home"), MODSTUDIO_KEY="testkey", MODSTUDIO_PORT="17867")
sys.path.insert(0, str(ROOT))
from studio import coder, gamestudy, llm, projects  # noqa: E402


def make_game(name="rpg"):
    projects.create(name)
    p = projects.pdir(name)
    d = p / "game" / "www" / "data"
    d.mkdir(parents=True)
    w = lambda f, o: (d / f).write_text(json.dumps(o), encoding="utf-8")  # noqa: E731
    w("System.json", {"gameTitle": "Hero Quest", "currencyUnit": "G", "locale": "ja_JP", "partyMembers": [1, 2],
                      "switches": ["", "Met the king", "", "Boss beaten"], "variables": ["", "Affection Lumi"],
                      "elements": ["", "Fire", "Ice"], "skillTypes": ["", "Magic"], "startMapId": 1, "optSideView": True})
    w("Actors.json", [None, {"id": 1, "name": "Lumi", "nickname": "Witch", "classId": 1, "initialLevel": 1, "maxLevel": 99,
                             "profile": "A young witch.", "note": "<Portrait:lumi>"},
                      {"id": 2, "name": "Aria", "classId": 1, "initialLevel": 3, "maxLevel": 99, "note": ""}])
    w("Classes.json", [None, {"id": 1, "name": "Mage", "learnings": [{"skillId": 3}], "note": ""}])
    w("Skills.json", [None, {"id": 1, "name": "Attack", "damage": {"type": 1, "formula": "a.atk * 4 - b.def * 2"}, "note": ""},
                      {"id": 2, "name": "Fire", "damage": {"type": 1, "formula": "100 + a.mat * 2 - b.mdf * 2"},
                       "note": "<Cast Animation: 52>"},
                      {"id": 3, "name": "Heal", "damage": {"type": 3, "formula": "200 + a.mat"}, "note": ""}])
    w("Items.json", [None, {"id": 1, "name": "Potion", "price": 50, "itypeId": 1, "note": ""},
                     {"id": 2, "name": "Old Key", "price": 0, "itypeId": 2, "note": ""}])
    w("Weapons.json", [None, {"id": 1, "name": "Wand", "price": 300, "note": "<Ammo: 0>"}])
    w("Armors.json", [None])
    w("Enemies.json", [None, {"id": 1, "name": "Slime", "exp": 5, "gold": 3, "params": [40, 0, 8, 4, 1, 1, 3, 1],
                              "note": "<Boss>"}])
    w("Troops.json", [None, {"id": 1, "name": "Slime*2", "pages": [{"list": [{"code": 101, "parameters": []},
                                                                            {"code": 0}]}]}])
    w("States.json", [None, {"id": 1, "name": "Knockout", "note": ""}, {"id": 4, "name": "Poison", "note": ""}])
    w("CommonEvents.json", [None, {"id": 1, "name": "Affection check", "trigger": 2, "switchId": 1,
                                   "list": [{"code": 122, "parameters": [1, 1, 1, 0, 1]}, {"code": 0}]}])
    w("MapInfos.json", [None, {"id": 1, "name": "Town", "parentId": 0}, {"id": 2, "name": "Cave", "parentId": 1}])
    ev = {"id": 1, "name": "King", "pages": [{"list": [
        {"code": 101, "parameters": ["", 0, 0, 2]}, {"code": 401, "parameters": ["Welcome!"]},
        {"code": 102, "parameters": [["Yes", "No"], 1]}, {"code": 302, "parameters": [0, 1, 0, 0, False]},
        {"code": 356, "parameters": ["ShowGallery open"]}, {"code": 355, "parameters": ["$gameSystem.unlockScene(3)"]},
        {"code": 301, "parameters": [0, 1, False, False]}, {"code": 0}]}]}
    w("Map001.json", {"width": 17, "height": 13, "events": [None, ev], "encounterList": []})
    w("Map002.json", {"width": 30, "height": 30, "events": [None], "encounterList": [{"troopId": 1}]})
    js = p / "game" / "www" / "js" / "plugins"
    js.mkdir(parents=True)
    (js / "SceneGallery.js").write_text("/*:\n * @plugindesc CG gallery with scene replay\n * @author Someone\n */\n"
                                        "(function(){ Scene_Gallery = function(){}; })();\n")
    (p / "game" / "www" / "js" / "plugins.js").write_text(
        'var $plugins =\n[{"name":"SceneGallery","status":true,"description":"","parameters":{}}];\n')
    (p / "game" / "www" / "index.html").write_text("<html></html>")
    projects.save_settings(name, {"engine": "rpgmaker"})
    projects.analyze(name, lambda *_: None)
    return p


def test_facts():
    p = make_game()
    t = gamestudy.facts("rpg", lambda *_: None)
    for want in ("Title: Hero Quest", "Starting party: Lumi, Aria", "elements: Fire, Ice", "1:Met the king",
                 "a.atk * 4 - b.def * 2", "Old Key", "1 key items", "Slime", "1:Affection check [parallel sw1]",
                 "1:Town(0)", "2:Cave(1)", "[1 enc]", "Shop Processing 1", "Battle Processing 1", "Show Choices 1",
                 "ShowGallery x1", "unlockScene(3)", "<Portrait> x1", "<Boss> x1", "ON  SceneGallery - CG gallery",
                 "battle", "File tree"):
        assert want.lower() in t.lower(), want
    assert (p / "work" / "docs" / "game_facts.md").exists()
    print("  facts OK (database, switches, formulas, common events, maps, event commands, plugins, notetags)")


def fake_chat_factory(calls):
    def chat(msgs, think=False, max_tokens=0, temperature=0, **k):
        calls.append(msgs)
        user = " ".join(str(m["content"]) for m in msgs if m["role"] == "user")
        last = str(msgs[-1]["content"])
        if "Here is your study of the game" in user:
            return ("<<<SECTION\n## Summary & modding guide\nA short JRPG. To change damage, edit Skills.json formulas.\n>>>END\n"
                    "<<<BRIEF\nHero Quest: JRPG (MV), side view, CG gallery plugin SceneGallery, affection variable 1.\n>>>END")
        area = next(a for a in gamestudy.AREAS if f"AREA: {a[1]}" in user)
        if "[READ" not in last and "Time's up" not in last:
            # first round: look at files, and (wrongly) try to change one: that must never be written
            return ("<<<READ game/www/data/Actors.json>>>\n<<<SEARCH unlockScene>>>\n"
                    "<<<EDIT game/www/data/System.json\n<<<<<<< SEARCH\nHero\n=======\nHacked\n>>>>>>> REPLACE\n>>>END")
        return f"<<<SECTION\n## {area[1]}\nFound it in Actors.json (Lumi, Aria). unlockScene is in Map001.\n>>>END"
    return chat


def test_study():
    p = projects.pdir("rpg")
    before = (p / "game" / "www" / "data" / "System.json").read_text()
    calls, logs, tool_args = [], [], []
    real_tools = coder.run_tools

    def tools(name, reply):
        tool_args.append(reply)
        return real_tools(name, reply)
    out = gamestudy.study("rpg", logs.append, depth="quick", chat=fake_chat_factory(calls), tools=tools, wait=False)
    assert out == f"{len(gamestudy.AREAS)} areas studied", out
    assert (p / "game" / "www" / "data" / "System.json").read_text() == before            # nothing changed
    assert not (p / "mod").exists() or not any((p / "mod").rglob("System.json"))
    assert all("<<<EDIT" not in a for a in tool_args)                                       # never even offered
    sysmsg = calls[0][0]["content"]
    assert "GAME STUDY MODE" in sysmsg and "change NOTHING" in sysmsg
    assert "Title: Hero Quest" in calls[0][1]["content"]
    second = calls[1]
    assert any("[READ game/www/data/Actors.json]" in str(m["content"]) and "Lumi" in str(m["content"]) for m in second)
    st = gamestudy.load("rpg")
    assert not st["partial"] and st["brief"].startswith("Hero Quest: JRPG")
    assert list(st["sections"])[0] == "summary" and len(st["sections"]) == len(gamestudy.AREAS) + 1
    md = (p / "work" / "docs" / "game_study.md").read_text()
    assert "## Battle & challenge systems" in md and "To change damage" in md
    assert any("round 1: " in l for l in logs) and any("Game study done" in l for l in logs)
    sp = coder.system_prompt("rpg", "anything")
    assert "Game study (your own earlier in-depth analysis" in sp and "SceneGallery" in sp
    assert not gamestudy.needed("rpg")
    a = json.loads((p / "analysis.json").read_text())
    a["files"] += 5
    (p / "analysis.json").write_text(json.dumps(a))
    assert not gamestudy.needed("rpg") and gamestudy.changed_since("rpg")                  # flagged, never auto-redone
    projects.save_settings("rpg", {"auto_study": False})
    assert not gamestudy.needed("rpg")
    projects.save_settings("rpg", {"auto_study": True})
    # a new study keeps the finished one as .prev, and Qwen keeps reading it while the new one runs
    d = gamestudy.docs_dir("rpg")
    st = gamestudy.load("rpg")
    st["partial"] = True
    st["brief"] = "half-done new study"
    (d / "game_study.prev.json").unlink(missing_ok=True)
    gamestudy.study("rpg", lambda *_: None, depth="quick", chat=fake_chat_factory([]), tools=tools, wait=False,
                    areas=["overview"])
    assert (d / "game_study.prev.json").exists() and (d / "game_study.prev.md").exists()
    import json as _j
    (d / "game_study.json").write_text(_j.dumps(st))
    assert "Hero Quest: JRPG" in gamestudy.prompt_block("rpg")                             # the finished one, not half
    print(f"  study OK ({len(gamestudy.AREAS)} areas with real READ/SEARCH, edits ignored, brief in every prompt, "
          "re-study when the game changes)")


def test_round_limit_and_cancel():
    calls = []

    def stubborn(msgs, **k):
        calls.append(msgs[-1]["content"])
        if "Time's up" in str(msgs[-1]["content"]):
            return "<<<SECTION\n## Overview & story\nPartial notes.\n>>>END"
        return "<<<LIST game/www>>>"
    sec = gamestudy.investigate("rpg", "overview", "Overview & story", "x", "facts", 2, lambda *_: None, chat=stubborn)
    assert sec.startswith("## Overview & story") and len(calls) == 3 and "Time's up" in str(calls[-1])
    ev = threading.Event()
    ev.set()
    try:
        gamestudy.investigate("rpg", "overview", "Overview & story", "x", "facts", 2, lambda *_: None, cancel=ev,
                              chat=stubborn)
        raise SystemExit("not cancelled")
    except RuntimeError as e:
        assert "cancelled" in str(e)
    seq = [{"ok": False}, {"ok": True, "models": ["m"]}]
    llm.health = lambda: seq.pop(0)
    logs = []
    gamestudy._wait_model(logs.append, sleep=lambda s: None)
    assert "Waiting for Qwen" in logs[0]
    print("  limits OK (forced write-up at the round limit, cancel, waits for the model)")


def test_japanese_context():
    from studio import llm as L
    jp = "勇者は魔王を倒すために旅に出た。" * 4000                       # 64k CJK characters ~ 67k tokens
    assert L.est_tokens(jp) > 60000 and L.est_tokens("hello world " * 1000) < 4500
    hist = [{"role": "user", "content": "task"}]
    for i in range(6):
        hist += [{"role": "assistant", "content": f"<<<READ Map{i:03d}.json>>>"}, {"role": "user", "content": jp}]
    kept = coder._trim(hist, 50000)
    assert L.msgs_tokens(kept) <= 52000, L.msgs_tokens(kept)
    big = coder._trim([{"role": "user", "content": jp * 3}], 20000)    # one message bigger than everything: cut
    assert L.msgs_tokens(big) <= 21000 and "cut to fit" in big[-1]["content"]
    # the server says "too long": trim harder and retry, then succeed
    sent = []

    def picky(msgs, **k):
        sent.append(L.msgs_tokens(msgs))
        if len(sent) == 1:
            raise RuntimeError("Model call failed: HTTP 400: This model's maximum context length is 131072 tokens. "
                               "Please reduce the length of the input prompt")
        return "<<<SECTION\n## Overview & story\nok\n>>>END"
    logs = []
    sec = gamestudy.investigate("rpg", "overview", "Overview & story", "x", jp, 2, logs.append, chat=picky,
                                tools=lambda n, r: ("", [], []))
    assert sec.startswith("## Overview") and len(sent) == 2 and sent[1] <= sent[0] and sent[0] < 131072
    assert any("too long for Qwen's context" in l for l in logs)
    # one area failing doesn't end the study
    calls = []

    def flaky(msgs, **k):
        calls.append(1)
        u = " ".join(str(m["content"]) for m in msgs if m["role"] == "user")
        if "AREA: Battle" in u:
            raise RuntimeError("Model call failed: HTTP 500: boom")
        if "Here is your study" in u:
            return "<<<SECTION\n## Summary & modding guide\nx\n>>>END\n<<<BRIEF\nb\n>>>END"
        return "<<<SECTION\n## area\nok\n>>>END"
    logs = []
    out = gamestudy.study("rpg", logs.append, depth="quick", chat=flaky, tools=lambda n, r: ("", [], []), wait=False)
    assert out == f"{len(gamestudy.AREAS) - 1} areas studied" and any("failed" in l and "Battle" in l for l in logs)
    print("  Japanese context OK (token-aware trimming, retry smaller on a context error, a failed area is skipped)")


def test_server():
    from studio import server
    ran = []

    def fake_study(name, log=print, cancel=None, depth="thorough", **k):
        ran.append((name, depth))
        gamestudy._save(name, {"overview": "## Overview & story\nok"}, "brief here", depth, time.time())
        return "1 areas studied"
    gamestudy.study = fake_study
    make_game("g2")
    threading.Thread(target=server.main, daemon=True).start()
    time.sleep(1.5)

    def call(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        rq = urllib.request.Request("http://127.0.0.1:17867" + path, data=data,
                                    headers={"X-Key": "testkey", "Content-Type": "application/json"})
        with urllib.request.urlopen(rq, timeout=30) as r:
            return json.loads(r.read())
    g = call("/api/study/get?project=g2")
    assert g["needed"] and g["auto"] and not g["study"]
    j = call("/api/study/auto", {"project": "g2"})["job"]
    assert j
    for _ in range(50):
        if call(f"/api/jobs?id={j}")["done"]:
            break
        time.sleep(0.2)
    g = call("/api/study/get?project=g2")
    assert g["study"]["brief"] == "brief here" and not g["needed"] and not g["running"]
    assert call("/api/study/auto", {"project": "g2"})["job"] is None                       # already studied
    j = call("/api/study/start", {"project": "g2", "depth": "deep"})["job"]
    for _ in range(50):
        if call(f"/api/jobs?id={j}")["done"]:
            break
        time.sleep(0.2)
    assert ran[-1] == ("g2", "deep") and projects.settings("g2")["study_depth"] == "deep"
    call("/api/study/settings", {"project": "g2", "auto": False})
    assert call("/api/study/get?project=g2")["auto"] is False
    print("  server OK (auto-study only when needed, manual re-study with depth, setting saved)")


if __name__ == "__main__":
    test_facts()
    test_study()
    test_round_limit_and_cancel()
    test_japanese_context()
    test_server()
    print("ALL GAME STUDY TESTS PASSED")
