"""Bethesda (Fallout 4, Skyrim, Starfield, Oblivion Remastered...) through xTranslator XML.

In xTranslator: load the .esp/.esm, File > Export > XML. Put the .xml in the game zip (or upload it
alone). Mod Studio fills the <Dest> fields; re-import the XML in xTranslator and save.
"""
import xml.etree.ElementTree as ET
from pathlib import Path

from .base import Adapter, out_path

SHORT = ("FULL", "SHRT", "NNAM", "ITXT", "RNAM")


def xml_files(game: Path):
    out = []
    for p in game.rglob("*.xml"):
        try:
            with open(p, "rb") as fh:
                if b"SSTXMLRessources" in fh.read(400):
                    out.append(p)
        except OSError:
            pass
    return sorted(out)


class Bethesda(Adapter):
    name = "bethesda"
    label = "Bethesda (xTranslator XML)"
    notes = ("Translate: export XML from xTranslator, upload, translate, re-import. New quests/dialogue/items are "
             "written in the Create and Code tabs (Papyrus scripts compile in the Creation Kit on Windows).")

    def detect(self, game):
        if xml_files(game):
            return 95
        if any(game.rglob("*.esp")) or any(game.rglob("*.esm")) or any(game.rglob("*.esl")):
            return 60
        return 0

    def extract(self, game, project, settings):
        files = xml_files(game)
        if not files:
            raise RuntimeError("No xTranslator XML found. Export one from xTranslator (File > Export > XML).")
        entries = []
        for f in files:
            rel = str(f.relative_to(game))
            root = ET.parse(f).getroot()
            for i, s in enumerate(root.iter("String")):
                src = (s.findtext("Source") or "")
                rec = s.findtext("REC") or ""
                edid = s.findtext("EDID") or ""
                e = {"id": f"{rel}::{i}", "text": src, "file": rel, "ctx": f"{rec} {edid}".strip()}
                if rec.endswith(SHORT):
                    e["max_len"] = 60
                entries.append(e)
        return entries

    def apply(self, game, project, out, results, settings, log):
        by_file = {}
        for k, v in results.items():
            f, _, i = k.partition("::")
            by_file.setdefault(f, {})[int(i)] = v
        written = []
        for rel, rows in by_file.items():
            src = game / rel
            tree = ET.parse(src)
            for i, s in enumerate(tree.getroot().iter("String")):
                if i in rows:
                    d = s.find("Dest")
                    if d is None:
                        d = ET.SubElement(s, "Dest")
                    d.text = rows[i]
            tree.write(out_path(game, out, src), encoding="utf-8", xml_declaration=True)
            written.append(rel)
        return written
