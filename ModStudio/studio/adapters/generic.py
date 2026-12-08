"""Generic text formats: CSV/TSV, gettext PO, JSON, key=value TXT/INI.

Covers Unreal (.locres exported to CSV with UnrealLocres), Godot (.csv/.po), most indie engines,
and anything you exported from a Unity asset tool (UABEA / AssetRipper) as text.
"""
import csv
import io
import json
import re
from pathlib import Path

from .base import Adapter, out_path, read_json, write_json_like

SKIP_DIRS = {".git", "node_modules", "__pycache__", "Translation", "tl"}
SRC_COLS = ("source", "original", "text", "english", "en", "src", "string")
DST_COLS = ("translation", "target", "dest", "translated", "localized")
PO_ENTRY = re.compile(r'(msgctxt\s+"(?:[^"\\]|\\.)*"\s*)?msgid\s+((?:"(?:[^"\\]|\\.)*"\s*)+)msgstr\s+((?:"(?:[^"\\]|\\.)*"\s*)+)')


def _po_join(block):
    return "".join(json.loads(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"', block))


def candidates(game: Path):
    out = []
    for p in game.rglob("*"):
        if not p.is_file() or set(p.parts) & SKIP_DIRS:
            continue
        if p.suffix.lower() in (".csv", ".tsv", ".po", ".json", ".txt", ".ini", ".yml", ".yaml") \
                and p.stat().st_size < 200_000_000:
            out.append(p)
    return sorted(out)


class Generic(Adapter):
    name = "generic"
    label = "Generic text files (CSV / PO / JSON / TXT)"
    notes = ("Pick which files to include on the Translate tab. CSV: uses columns named source/target "
             "(or adds a 'translation' column). JSON: every string value. TXT/INI: key=value lines.")

    def detect(self, game):
        return 10 if candidates(game) else 0

    def extract(self, game, project, settings):
        include = settings.get("generic_files")  # list of relative paths, or None = all text-like files
        entries = []
        for f in candidates(game):
            rel = str(f.relative_to(game))
            if include and rel not in include:
                continue
            if f.name in ("project.json", "package.json", "tsconfig.json"):
                continue
            try:
                entries += getattr(self, "_x_" + _kind(f))(f, rel)
            except Exception:  # noqa: BLE001 - unreadable file, skip
                continue
        return entries

    # --- extractors --------------------------------------------------------
    def _x_csv(self, f, rel):
        text = f.read_text(encoding="utf-8-sig")
        delim = "\t" if f.suffix.lower() == ".tsv" else (csv.Sniffer().sniff(text[:4096], ",;\t").delimiter
                                                       if text else ",")
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        if not rows:
            return []
        head = [h.strip().lower() for h in rows[0]]
        si = next((head.index(c) for c in SRC_COLS if c in head), 1 if len(head) > 1 else 0)
        out = []
        key_i = 0 if si != 0 else None
        for r, row in enumerate(rows[1:], start=1):
            if si < len(row) and row[si]:
                ctx = f"key {row[key_i]}" if key_i is not None and key_i < len(row) else ""
                out.append({"id": f"{rel}::{r}", "text": row[si], "file": rel, "ctx": ctx})
        return out

    def _x_po(self, f, rel):
        out = []
        for i, m in enumerate(PO_ENTRY.finditer(f.read_text(encoding="utf-8-sig"))):
            mid = _po_join(m.group(2))
            if mid:
                out.append({"id": f"{rel}::{i}", "text": mid, "file": rel,
                            "ctx": _po_join(m.group(1).split(None, 1)[1]) if m.group(1) else ""})
        return out

    def _x_json(self, f, rel):
        data = read_json(f)
        out = []

        def walk(o, path):
            if isinstance(o, dict):
                for k, v in o.items():
                    walk(v, path + [k])
            elif isinstance(o, list):
                for i, v in enumerate(o):
                    walk(v, path + [i])
            elif isinstance(o, str):
                out.append({"id": f"{rel}::{json.dumps(path)}", "text": o, "file": rel,
                            "ctx": "key " + ".".join(map(str, path[-3:]))})
        walk(data, [])
        return out

    def _x_kv(self, f, rel):
        out = []
        for i, line in enumerate(f.read_text(encoding="utf-8-sig").splitlines()):
            s = line.strip()
            if not s or s.startswith(("#", ";", "//", "[")):
                continue
            sep = "=" if "=" in s else (":" if ":" in s else None)
            if not sep:
                continue
            k, v = line.split(sep, 1)
            if v.strip():
                out.append({"id": f"{rel}::{i}", "text": v.strip().strip('"'), "file": rel, "ctx": f"key {k.strip()}"})
        return out

    # --- writers -----------------------------------------------------------
    def apply(self, game, project, out, results, settings, log):
        by_file = {}
        for k, v in results.items():
            f, _, loc = k.partition("::")
            by_file.setdefault(f, {})[loc] = v
        written = []
        for rel, rows in by_file.items():
            src = game / rel
            getattr(self, "_w_" + _kind(src))(src, out_path(game, out, src), rows)
            written.append(rel)
        return written

    def _w_csv(self, src, dst, rows):
        text = src.read_text(encoding="utf-8-sig")
        delim = "\t" if src.suffix.lower() == ".tsv" else csv.Sniffer().sniff(text[:4096], ",;\t").delimiter
        data = list(csv.reader(io.StringIO(text), delimiter=delim))
        head = [h.strip().lower() for h in data[0]]
        di = next((head.index(c) for c in DST_COLS if c in head), None)
        if di is None:
            data[0].append("translation")
            di = len(data[0]) - 1
        for r, row in enumerate(data[1:], start=1):
            while len(row) <= di:
                row.append("")
            if str(r) in rows:
                row[di] = rows[str(r)]
        buf = io.StringIO()
        csv.writer(buf, delimiter=delim, lineterminator="\n").writerows(data)
        dst.write_text(buf.getvalue(), encoding="utf-8")

    def _w_po(self, src, dst, rows):
        text = src.read_text(encoding="utf-8-sig")
        counter = {"i": -1}

        def rep(m):
            counter["i"] += 1
            v = rows.get(str(counter["i"]))
            if v is None:
                return m.group(0)
            return (m.group(1) or "") + "msgid " + m.group(2).rstrip() + "\nmsgstr " + json.dumps(v, ensure_ascii=False) + "\n\n"
        dst.write_text(PO_ENTRY.sub(rep, text), encoding="utf-8")

    def _w_json(self, src, dst, rows):
        data = read_json(src)
        for loc, v in rows.items():
            path = json.loads(loc)
            o = data
            for k in path[:-1]:
                o = o[k]
            o[path[-1]] = v
        compact = "\n" not in src.read_text(encoding="utf-8-sig")[:2000]
        write_json_like(dst, data, compact=compact)

    def _w_kv(self, src, dst, rows):
        lines = src.read_text(encoding="utf-8-sig").splitlines()
        for loc, v in rows.items():
            i = int(loc)
            line = lines[i]
            sep = "=" if "=" in line else ":"
            k, old = line.split(sep, 1)
            q = '"' if old.strip().startswith('"') else ""
            lead = old[:len(old) - len(old.lstrip())]
            lines[i] = f"{k}{sep}{lead}{q}{v}{q}"
        dst.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _kind(p: Path):
    s = p.suffix.lower()
    return {".csv": "csv", ".tsv": "csv", ".po": "po", ".json": "json"}.get(s, "kv")
