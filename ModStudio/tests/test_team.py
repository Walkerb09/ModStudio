"""Team mode: the lead's waves, parallel coders with file locks and their own chats, the reviewer sending problems
back, the lead's summary. Run: python3 tests/test_team.py"""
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
from studio import coder, projects, team  # noqa: E402

PLAN = {"id": "pl1", "goal": "a shop, a HUD and a quest log", "steps": [
    {"title": "Shop scene", "detail": "a shop", "files": ["js/plugins/Shop.js"], "status": "todo"},
    {"title": "HUD", "detail": "hp bar", "files": ["js/plugins/Hud.js"], "status": "todo"},
    {"title": "Shop prices", "detail": "prices", "files": ["js/plugins/Shop.js"], "status": "todo"},
    {"title": "Quest log", "detail": "log", "files": [], "status": "todo"}]}


def setup():
    projects.create("t")
    projects.save_settings("t", {"engine": "rpgmaker"})
    (projects.pdir("t") / "game" / "js" / "plugins").mkdir(parents=True)
    coder.save_plan("t", json.loads(json.dumps(PLAN)))
    coder.save_chat("t", [{"role": "user", "content": "make me a shop"}])


def test_waves():
    plan = json.loads(json.dumps(PLAN))
    # no lead answer: consecutive steps grouped by files; same file or unknown files never share a wave
    assert team.fallback_waves(plan, [0, 1, 2, 3], 3) == [[0, 1], [2], [3]]

    def lead(msgs, **k):        # the lead puts step 3 with step 1 although they share Shop.js: the studio splits it
        return json.dumps({"waves": [[1, 2, 3], [4]], "files": {"4": ["js/plugins/Quest.js"]},
                           "notes": {"2": "the HUD must hide during battles (Scene_Battle)"}})
    w, files, notes, by_lead = team.plan_waves("t", plan, [0, 1, 2, 3], 3, chat=lead)
    assert by_lead and w == [[0, 1], [2], [3]], w
    assert files[3] == ["js/plugins/Quest.js"] and "Scene_Battle" in notes[1]
    # a broken answer (a step missing) -> the file grouping
    w2, _, _, by2 = team.plan_waves("t", plan, [0, 1, 2, 3], 3, chat=lambda m, **k: '{"waves": [[1, 2]]}')
    assert not by2 and w2 == [[0, 1], [2], [3]]
    print("  waves OK (lead's split kept, shared files and unknown files split apart, bad answer -> file grouping)")


def test_team_build():
    p = projects.pdir("t")
    live, peak, lock = [0], [0], threading.Lock()
    seen_msgs = {}

    def fake_turn(name, msg, think=True, done_marker=None, max_rounds=None, cancel=None, **k):
        owner = coder._AGENT.owner
        seen_msgs.setdefault(owner, []).append(msg)
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.4)                                  # long enough for teammates to overlap
        n = int(owner.split()[-1])
        h = coder.load_chat(name)                        # its own scratch chat
        h.append({"role": "user", "content": msg[:50]})
        coder.save_chat(name, h)
        text = {1: "<<<FILE mod/files/js/plugins/Shop.js\n// shop\n>>>END",
                2: "<<<FILE mod/files/js/plugins/Hud.js\n// hud" + (" guarded" if "reviewer" in msg else "") +
                   "\n>>>END\n<<<FILE mod/files/js/plugins/Shop.js\n// hud wants a shop hook\n>>>END",
                3: "<<<FILE mod/files/js/plugins/Shop.js\n// shop\n// prices\n>>>END",
                4: "<<<FILE mod/files/js/plugins/Quest.js\n// quests\n>>>END"}[n]
        ch = coder.apply_blocks(name, text)
        yield {"t": "text", "v": f"step {n} working"}
        yield {"t": "changes", "v": ch}
        with lock:
            live[0] -= 1
        yield {"t": "done", "v": "ok", "all": text + "\n" + coder.STEP_DONE}
    reviews = []

    def model(msgs, **k):
        sysm = msgs[0]["content"]
        if sysm.startswith("You lead"):
            return json.dumps({"waves": [[1, 2], [3], [4]], "files": {}, "notes": {}})
        reviews.append(msgs[1]["content"])
        if "Hud.js" in msgs[1]["content"] and "guarded" not in msgs[1]["content"]:
            return json.dumps({"ok": False, "problems": ["Hud.js: $gameParty.leader() can be null on the title "
                                                         "screen: guard it"]})
        return json.dumps({"ok": True, "problems": []})
    real_turn = coder.turn
    coder.turn = fake_turn
    try:
        evs = list(team.build("t", think=False, chat=model))
    finally:
        coder.turn = real_turn
    txt = json.dumps(evs, ensure_ascii=False)
    st = coder.load_plan("t")["steps"]
    assert [s["status"] for s in st] == ["done", "done", "done", "done"], ([s.get("status") for s in st], txt[-1500:])
    assert peak[0] == 2, peak                                       # wave 1: two coders at the same time
    # step 2 tried to write step 1's Shop.js while step 1 was on it: locked out, told why
    assert "being changed right now by a teammate (step 1)" in txt, [e["v"] for e in evs if e["t"] == "changes"]
    assert (p / "mod" / "files" / "js" / "plugins" / "Shop.js").read_text().strip() == "// shop\n// prices", repr((p / "mod" / "files" / "js" / "plugins" / "Shop.js").read_text())
    # the reviewer sent step 2 back once with a concrete problem; the second pass was fixed and approved
    assert len(seen_msgs["step 2"]) == 2 and "guard it" in seen_msgs["step 2"][1]
    assert "+// hud guarded" in "".join(reviews)
    assert any(e.get("agent") == "Reviewer · step 2" and "sent back" in str(e.get("v")) for e in evs)
    # each coder has its own chat; the project chat got only the lead's summary
    assert sorted(f.name for f in (p / "work" / "team").glob("*.json")) == \
        ["pl1-step1.json", "pl1-step2.json", "pl1-step3.json", "pl1-step4.json"]
    main = coder.load_chat("t")
    assert main[0]["content"] == "make me a shop" and main[-1]["content"].startswith("Team build (lead's summary)")
    assert len(main) == 2 and "reviewed 2×" in main[-1]["content"]
    # coders were told about their teammates
    assert "teammates are building step 2 (HUD" in seen_msgs["step 1"][0]
    assert any(e["t"] == "team_wave" and e["v"]["steps"] == [1, 2] for e in evs)
    assert all(e.get("agent") for e in evs if e["t"] == "text")
    assert not coder._CLAIMS                                        # every lock released
    # the same snapshot is the undo point for both steps of the first wave
    assert st[0]["snap"] == st[1]["snap"] and st[2]["snap"] != st[0]["snap"]
    print(f"  team build OK (2 coders in parallel, a locked file refused, reviewer sent 1 step back and it was "
          f"fixed, {len(reviews)} reviews, own chats, lead's summary in the project chat)")


def test_switch():
    """build_plan goes to the team when the project has team mode on (not for a single step)."""
    calls = []
    real = team.build
    team.build = lambda name, **k: iter([calls.append(k) or {"t": "done"}])
    try:
        projects.save_settings("t", {"team": True})
        list(coder.build_plan("t", think=False))
        list(coder.build_plan("t", think=False, only=0))
        projects.save_settings("t", {"team": False})
        list(coder.build_plan("t", think=False, team=True))
    finally:
        team.build = real
    assert len(calls) == 2, calls
    print("  switch OK (team mode setting -> team build; a single step stays solo)")


if __name__ == "__main__":
    setup()
    test_waves()
    test_team_build()
    test_switch()
    print("ALL TEAM TESTS PASSED")
