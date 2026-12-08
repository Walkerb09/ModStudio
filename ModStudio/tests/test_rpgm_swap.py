"""Character-swap checklist. Run: python3 tests/test_rpgm_swap.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.update(MODSTUDIO_HOME=str(Path(tempfile.mkdtemp()) / "home"), MODSTUDIO_KEY="k")
sys.path.insert(0, str(ROOT))
from studio import coder, projects, rpgm_swap  # noqa: E402


def main():
    projects.create("S")
    projects.save_settings("S", {"engine": "rpgmaker"})
    d = projects.pdir("S") / "game" / "data"
    d.mkdir(parents=True)
    actors = [None, {"id": 1, "name": "Reid", "nickname": "Hero", "profile": "A boy from the village.",
                     "faceName": "Actor1", "faceIndex": 0, "characterName": "Actor1", "characterIndex": 0,
                     "battlerName": "Actor1_1"}, {"id": 2, "name": "Priscilla", "faceName": "Actor2"}]
    (d / "Actors.json").write_text(json.dumps(actors))
    (d / "System.json").write_text("{}")
    lst = [{"code": 101, "parameters": ["Actor1", 3, 0, 2]}, {"code": 401, "parameters": ["Reid, wake up!"]},
           {"code": 401, "parameters": ["\\N[1] stretched."]}, {"code": 401, "parameters": ["Reidar is someone else."]},
           {"code": 322, "parameters": [1, "Actor1_wounded", 0, "Actor1", 4, "Actor1_1"]},
           {"code": 231, "parameters": [1, "Actor1_bust", 0, 0, 0, 0, 100, 100, 255, 0]},
           {"code": 101, "parameters": ["Actor2", 0, 0, 2]}, {"code": 102, "parameters": [["Follow Reid", "Stay"], 1]}]
    (d / "Map001.json").write_text(json.dumps({"events": [None, {"id": 1, "name": "Mom", "pages": [{"list": lst}]}]}))
    (d / "CommonEvents.json").write_text(json.dumps([None, {"id": 1, "name": "Rename", "list": [
        {"code": 320, "parameters": [1, "Reid"]}]}]))
    r = rpgm_swap.scan("S", 1)
    h = r["hits"]
    assert h["face_total"] == 1 and "Map001 event 1 \"Mom\" page 1" in h["face"][0]
    assert h["name_typed_total"] == 2 and h["name_code"] == 1               # "Reidar" isn't a match
    assert h["change_images_total"] == 1 and h["change_name_total"] == 1 and h["picture_total"] == 1
    rep = rpgm_swap.report("S", 1)
    assert "SWAP CHECKLIST for actor 1 \"Reid\"" in rep and "battler Actor1_1" in rep and "Follow Reid" in rep
    assert "keep the file NAMES" in rep
    # the mod's own patches are part of what's scanned (the swap so far)
    projects.add_patch("S", "data/Actors.json", [{"op": "replace", "path": "/1/name", "value": "Mona"}])
    assert rpgm_swap.scan("S", 1)["actor"]["name"] == "Mona"
    text, _, _ = coder.run_tools("S", "<<<SWAPSCAN 2>>>")
    assert "actor 2 \"Priscilla\"" in text
    text, _, _ = coder.run_tools("S", "<<<SWAPSCAN 9>>>")
    assert "failed" in text and "there's no actor 9" in text
    print("  swap OK (actor fields, faces in messages, typed names vs \\N[n], Change Actor Images/Name, pictures; "
          "the mod's patches included; Qwen's SWAPSCAN tool)")
    print("ALL SWAP TESTS PASSED")


if __name__ == "__main__":
    main()
