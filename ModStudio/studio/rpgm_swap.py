"""Where an actor appears in an RPG Maker game: the checklist for a character swap."""
import json
import re
from pathlib import Path

from . import projects


def data_dir(project):
    g = projects.pdir(project) / "game"
    for c in (g / "www" / "data", g / "data"):
        if c.exists():
            return c
    return None


def _load(project, f):
    p = projects.pdir(project)
    rel = str(f.relative_to(p / "game"))
    try:
        return projects.current_json(project, rel)
    except Exception:  # noqa: BLE001
        return json.loads(f.read_text(encoding="utf-8-sig"))


def _event_lists(doc, fname):
    """(where, command list) for every event page / common event / troop page in a data file."""
    if fname == "CommonEvents.json":
        for ev in doc or []:
            if ev:
                yield f"common event {ev.get('id')} \"{ev.get('name', '')}\"", ev.get("list") or []
    elif fname == "Troops.json":
        for tr in doc or []:
            if tr:
                for i, pg in enumerate(tr.get("pages") or []):
                    yield f"troop {tr.get('id')} \"{tr.get('name', '')}\" page {i + 1}", pg.get("list") or []
    elif re.match(r"Map\d+\.json", fname) and isinstance(doc, dict):
        for ev in doc.get("events") or []:
            if ev:
                for i, pg in enumerate(ev.get("pages") or []):
                    yield (f"{fname[:-5]} event {ev.get('id')} \"{ev.get('name', '')}\" page {i + 1}",
                           pg.get("list") or [])


def scan(project, actor_id, limit=40):
    d = data_dir(project)
    if not d:
        raise RuntimeError("no data folder: is this an RPG Maker MV/MZ game, and is it imported?")
    actors = _load(project, d / "Actors.json")
    if not (0 < actor_id < len(actors)) or not actors[actor_id]:
        raise ValueError(f"there's no actor {actor_id} (Actors.json has {len(actors) - 1})")
    a = actors[actor_id]
    name = a.get("name", "")
    faces = {a.get("faceName")} - {""}
    chars = {a.get("characterName")} - {""}
    battler = a.get("battlerName", "")
    stems = {x for x in faces | chars | {battler} if x} | ({name} if name else set())
    hits = {"face": [], "change_images": [], "change_name": [], "picture": [], "name_typed": [], "name_code": 0}
    name_rx = re.compile(r"(?<!\w)" + re.escape(name) + r"(?!\w)") if name else None
    for f in sorted(d.glob("*.json")):
        if f.name in ("Actors.json", "System.json", "MapInfos.json", "Tilesets.json", "Animations.json"):
            continue
        try:
            doc = _load(project, f)
        except Exception:  # noqa: BLE001
            continue
        for where, lst in _event_lists(doc, f.name):
            for c in lst:
                code, prm = c.get("code"), c.get("parameters") or []
                if code == 101 and prm and prm[0] in faces:
                    hits["face"].append(f"{where}: message with face {prm[0]}[{prm[1] if len(prm) > 1 else 0}]")
                elif code == 322 and prm and prm[0] == actor_id:
                    hits["change_images"].append(f"{where}: Change Actor Images -> {prm[1:]}")
                elif code == 320 and prm and prm[0] == actor_id:
                    hits["change_name"].append(f"{where}: Change Name -> {prm[1] if len(prm) > 1 else ''}")
                elif code == 231 and len(prm) > 1 and any(s and str(prm[1]).lower().startswith(str(s).lower())
                                                          for s in stems):
                    hits["picture"].append(f"{where}: Show Picture {prm[1]}")
                elif code in (401, 405, 102) and name_rx:
                    texts = (prm[0] if prm and isinstance(prm[0], list) else []) if code == 102 else prm[:1]
                    for t in texts:
                        t = str(t)
                        if f"\\N[{actor_id}]" in t or f"\\n[{actor_id}]" in t:
                            hits["name_code"] += 1
                        if name_rx.search(t):
                            hits["name_typed"].append(f"{where}: \"{t[:90]}\"")
    for k in ("face", "change_images", "change_name", "picture", "name_typed"):
        hits[k + "_total"] = len(hits[k])
        hits[k] = hits[k][:limit]
    return {"actor": {"id": actor_id, "name": name, "nickname": a.get("nickname", ""), "profile": a.get("profile", ""),
                      "faceName": a.get("faceName"), "faceIndex": a.get("faceIndex"),
                      "characterName": a.get("characterName"), "characterIndex": a.get("characterIndex"),
                      "battlerName": battler}, "hits": hits, "data": str(d.relative_to(projects.pdir(project) / "game"))}


def report(project, actor_id):
    r = scan(project, actor_id)
    a, h = r["actor"], r["hits"]
    out = [f"SWAP CHECKLIST for actor {a['id']} \"{a['name']}\" (data in {r['data']}/):",
           f"- Actors.json [{a['id']}]: name \"{a['name']}\", nickname \"{a['nickname']}\", profile \"{a['profile'][:80]}\", "
           f"face {a['faceName']}[{a['faceIndex']}], walking sprite {a['characterName']}[{a['characterIndex']}], "
           f"battler {a['battlerName'] or '(none)'}. PATCH these to the new character's names and images."]
    if h["name_code"]:
        out.append(f"- {h['name_code']} message lines use \\N[{a['id']}] (they update by themselves when the name changes)")
    labels = {"name_typed": "message lines that TYPE the name (change them, and pronouns if needed)",
              "face": "message boxes that show this actor's face set (they use the new face set if you reuse the "
                      "same file name, or need PATCHing if you use a new one)",
              "change_images": "Change Actor Images commands (they switch the images back later: PATCH them too)",
              "change_name": "Change Name commands", "picture": "Show Picture commands that look like this character"}
    for k, lab in labels.items():
        if h[k + "_total"]:
            out.append(f"- {h[k + '_total']} {lab}:\n    " + "\n    ".join(h[k]) +
                       (f"\n    ... and {h[k + '_total'] - len(h[k])} more" if h[k + "_total"] > len(h[k]) else ""))
    if len(out) == 2:
        out.append("- No events reference this actor's images or name directly.")
    out.append("Simplest swap: keep the file NAMES (replace img/faces/<faceName>.png etc. with the new character's "
               "images in the same layout), so every event keeps working; then change the name/profile in Actors.json "
               "and fix typed names and pronouns.")
    return "\n".join(out)
