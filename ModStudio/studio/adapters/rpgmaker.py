"""RPG Maker MV / MZ (www/data/*.json or data/*.json)."""
import json
from pathlib import Path

from .base import Adapter, copy_to_out, group_results, out_path, read_json, write_json_like

DB_FIELDS = {
    "Actors.json": ["name", "nickname", "profile"],
    "Classes.json": ["name"],
    "Items.json": ["name", "description"],
    "Weapons.json": ["name", "description"],
    "Armors.json": ["name", "description"],
    "Skills.json": ["name", "description", "message1", "message2"],
    "States.json": ["name", "message1", "message2", "message3", "message4"],
    "Enemies.json": ["name"],
    "Troops.json": [],
}
NAME_MAX = {"name": 24, "nickname": 24}


def find_data_dir(game: Path):
    for cand in [game / "www" / "data", game / "data"]:
        if (cand / "System.json").exists():
            return cand
    for p in game.rglob("System.json"):
        if (p.parent / "Actors.json").exists():
            return p.parent
    return None


class RPGMaker(Adapter):
    name = "rpgmaker"
    label = "RPG Maker MV/MZ"
    notes = ("Translates database, maps, common events, troops and System terms. Message lines keep "
             "their line count; add a word-wrap plugin if translated lines run long. "
             "VX Ace (.rvdata2) needs conversion to JSON first.")

    def detect(self, game):
        d = find_data_dir(game)
        return 90 if d else 0

    # --- helpers -----------------------------------------------------------
    def _event_lists(self, data, fname):
        """Yield (path, list) for every event command list in a file."""
        if fname.startswith("Map") and isinstance(data, dict):
            for ei, ev in enumerate(data.get("events") or []):
                if not ev:
                    continue
                for pi, page in enumerate(ev.get("pages") or []):
                    yield ["events", ei, "pages", pi, "list"], page.get("list") or [], ev.get("name", "")
        elif fname == "CommonEvents.json":
            for ci, ce in enumerate(data):
                if ce:
                    yield [ci, "list"], ce.get("list") or [], ce.get("name", "")
        elif fname == "Troops.json":
            for ti, tr in enumerate(data):
                if tr:
                    for pi, page in enumerate(tr.get("pages") or []):
                        yield [ti, "pages", pi, "list"], page.get("list") or [], tr.get("name", "")

    def _cmd_entries(self, rel, base, cmds, evname):
        out = []
        speaker = ""
        i = 0
        while i < len(cmds):
            c = cmds[i] or {}
            code, prm = c.get("code"), c.get("parameters") or []
            p = base + [i]
            if code == 101:  # show text header; MZ stores speaker name at [4]
                speaker = prm[4] if len(prm) > 4 and isinstance(prm[4], str) else ""
                if speaker:
                    out.append(self._e(rel, p + ["parameters", 4], speaker, "speaker name", 24))
            elif code in (401, 405):
                # join consecutive message lines into one box
                j = i
                lines = []
                while j < len(cmds) and (cmds[j] or {}).get("code") == code:
                    lines.append((cmds[j].get("parameters") or [""])[0])
                    j += 1
                ctx = f"message box in '{evname}'" + (f", speaker: {speaker}" if speaker else "")
                ctx += f", {len(lines)} line(s); keep line breaks"
                loc = json.dumps({"block": base + [i], "n": len(lines), "code": code})
                out.append({"id": f"{rel}::{loc}", "text": "\n".join(lines), "ctx": ctx, "file": rel})
                i = j
                continue
            elif code == 102 and prm and isinstance(prm[0], list):
                for k, ch in enumerate(prm[0]):
                    out.append(self._e(rel, p + ["parameters", 0, k], ch, "menu choice", 40))
            elif code == 402 and len(prm) > 1 and isinstance(prm[1], str):
                out.append(self._e(rel, p + ["parameters", 1], prm[1], "menu choice", 40))
            elif code in (320, 324, 325) and len(prm) > 1 and isinstance(prm[1], str):
                out.append(self._e(rel, p + ["parameters", 1], prm[1], "actor name/nickname/profile"))
            i += 1
        return out

    def _e(self, rel, path, text, ctx, max_len=None):
        e = {"id": f"{rel}::{json.dumps(path)}", "text": text, "ctx": ctx, "file": rel}
        if max_len:
            e["max_len"] = max_len
        return e

    # --- interface ---------------------------------------------------------
    def extract(self, game, project, settings):
        d = find_data_dir(game)
        entries = []
        for f in sorted(d.glob("*.json")):
            rel = str(f.relative_to(game))
            name = f.name
            try:
                data = read_json(f)
            except Exception:  # noqa: BLE001
                continue
            if name in DB_FIELDS:
                for idx, row in enumerate(data):
                    if not isinstance(row, dict):
                        continue
                    for fld in DB_FIELDS[name]:
                        v = row.get(fld)
                        if isinstance(v, str) and v:
                            entries.append(self._e(rel, [idx, fld], v, f"{name[:-5]} {fld}", NAME_MAX.get(fld)))
            if name == "System.json":
                entries += self._system(rel, data)
            for base, cmds, evname in self._event_lists(data, name):
                entries += self._cmd_entries(rel, base, cmds, evname)
        return entries

    def _system(self, rel, data):
        out = []
        if data.get("gameTitle"):
            out.append(self._e(rel, ["gameTitle"], data["gameTitle"], "game title"))
        for key in ("elements", "skillTypes", "weaponTypes", "armorTypes", "equipTypes"):
            for i, v in enumerate(data.get(key) or []):
                if isinstance(v, str) and v:
                    out.append(self._e(rel, [key, i], v, f"system {key}", 20))
        terms = data.get("terms") or {}
        for key in ("basic", "commands", "params"):
            for i, v in enumerate(terms.get(key) or []):
                if isinstance(v, str) and v:
                    out.append(self._e(rel, ["terms", key, i], v, f"menu term ({key})", 20))
        for k, v in (terms.get("messages") or {}).items():
            if isinstance(v, str) and v:
                out.append(self._e(rel, ["terms", "messages", k], v, "battle/system message; keep %1 %2"))
        return out

    def apply(self, game, project, out, results, settings, log):
        written = []
        for rel, locs in group_results(results).items():
            src = game / rel
            data = read_json(src)
            # apply message blocks from the bottom up is unnecessary because line counts are kept
            for loc, text in locs.items():
                path = json.loads(loc)
                if isinstance(path, dict):
                    block, n, _code = path["block"], path["n"], path["code"]
                    lst = _get(data, block[:-1])
                    start = block[-1]
                    lines = text.split("\n")
                    if len(lines) > n:  # never add commands; fold overflow into last line
                        lines = lines[:n - 1] + [" ".join(lines[n - 1:])]
                    lines += [""] * (n - len(lines))
                    for k in range(n):
                        lst[start + k]["parameters"][0] = lines[k]
                else:
                    _set(data, path, text)
            dst = out_path(game, out, src)
            write_json_like(dst, data)
            written.append(rel)
        log(f"RPG Maker: wrote {len(written)} data files")
        return written


def _get(obj, path):
    for k in path:
        obj = obj[k]
    return obj


def _set(obj, path, value):
    _get(obj, path[:-1])[path[-1]] = value
