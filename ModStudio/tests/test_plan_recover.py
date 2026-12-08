"""Plan it: a plan written before more searching, or never written before the round limit, is still found.
Run: python3 tests/test_plan_recover.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=tempfile.mkdtemp(), MODSTUDIO_KEY="k", MODSTUDIO_TOOL_ROUNDS="3",
                  MODSTUDIO_FIX_ROUNDS="0")
sys.path.insert(0, str(ROOT))
from studio import coder, llm, projects  # noqa: E402

PLAN = {"goal": "add a shop", "steps": [{"title": "window", "detail": "alias Scene_Shop {create}",
                                         "files": ["mod/files/js/plugins/Shop.js"]}], "test": "open the shop"}
BLOCK = "<<<PLAN\n" + json.dumps(PLAN) + "\n>>>END"
SCRIPT, SEEN = [], []


def fake_stream(msgs, **kw):
    SEEN.append(msgs[-1]["content"] if isinstance(msgs[-1]["content"], str) else str(msgs[-1]["content"]))
    yield "text", SCRIPT.pop(0) if SCRIPT else "<<<SEARCH more>>>"


llm.chat_stream = fake_stream
coder.validate = type("V", (), {"check_changes": staticmethod(lambda *a: [])})


def run(request="add a shop"):
    evs = list(coder.make_plan("p", request, think=False))
    return evs, coder.load_plan("p")


def main():
    projects.create("p")
    (projects.pdir("p") / "game").mkdir(exist_ok=True)

    # 1. the plan, then it went on searching: the plan from the earlier reply is used
    SCRIPT[:] = ["Here it is.\n" + BLOCK + "\nLet me double-check one thing.\n<<<SEARCH Scene_Shop>>>",
                 "Checked: it's fine."]
    evs, plan = run()
    assert not any(e["t"] == "error" for e in evs), evs[-3:]
    assert plan["goal"] == "add a shop" and plan["steps"][0]["detail"] == "alias Scene_Shop {create}"
    print("  plan before more searching: found")

    # 2. it searched until the round limit and never wrote one: asked once more, plan used
    SCRIPT[:] = ["<<<SEARCH a>>>", "<<<SEARCH b>>>", "<<<SEARCH c>>>", "```json\n" + json.dumps(PLAN) + "\n```"]
    SCRIPT[-1] = "<<<PLAN\n```json\n" + json.dumps(dict(PLAN, goal="second")) + "\n```\n>>>"
    SEEN.clear()
    evs, plan = run()
    assert any(e["t"] == "status" and "asking for the plan" in e["v"] for e in evs)
    assert any("You have explored enough" in s for s in SEEN)
    assert plan["goal"] == "second"
    print("  round limit without a plan: asked once more, plan found (fenced, '>>>' end)")

    # 3. half a plan and a search: the retry writes the full one
    SCRIPT[:] = ['<<<PLAN\n{"goal": "half", "steps": [{"title": "a"\n<<<SEARCH x>>>', "nothing",
                 BLOCK.replace("add a shop", "third")]
    evs, plan = run()
    assert plan["goal"] == "third", plan
    print("  half a plan: retried")

    # 4. still nothing: the usual error, no endless asking
    SCRIPT[:] = ["no", "still no"]
    SEEN.clear()
    evs, _ = run()
    assert any(e["t"] == "error" and "usable plan" in e["v"] for e in evs)
    assert sum("You have explored enough" in s for s in SEEN) == 1
    print("  no plan at all: one retry, then the error")
    print("ALL PLAN RECOVERY TESTS PASSED")


if __name__ == "__main__":
    main()
