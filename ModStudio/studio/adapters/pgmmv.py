"""Pixel Game Maker MV: the text list (every language), via studio/pgmmv.py."""
import json
from pathlib import Path

from .base import Adapter, group_results


class PGMMV(Adapter):
    name = "pgmmv"
    label = "Pixel Game Maker MV"
    notes = ("Translates the game's Text list (what message windows, menus and HUDs show) into every language the "
             "game lists, so the translation shows whatever language the player picks. Encrypted games are decrypted "
             "for modding at Prepare and re-encrypted with the game's own key on export. Image fonts only have the "
             "letters in their layout: check the Fonts warnings.")

    def detect(self, game):
        from .. import pgmmv
        r = pgmmv.find_root(game)
        if not r:
            return 0
        return 95 if (r / "data" / "info.json").exists() or any(Path(game).glob("*.exe")) or (r / "img").exists() else 70

    def prepare(self, game, project, log):
        from .. import pgmmv
        pgmmv.decrypt_game(project, log)
        doc = pgmmv.load_project(project)
        pgmmv.write_views(project, doc, log)
        langs, main = pgmmv.languages(doc)
        log(f"Pixel Game Maker MV: {len(pgmmv.leaves(doc, 'textList'))} texts, languages {', '.join(langs)} "
            f"(main {main}), {len(pgmmv.leaves(doc, 'pluginList'))} plugins")

    def extract(self, game, project, settings):
        from .. import pgmmv
        doc = pgmmv.load_project(project, current=False, game=game)
        rel = pgmmv.project_rel(game)
        langs, main = pgmmv.languages(doc)
        uses = pgmmv.text_uses(doc)
        fonts = {n.get("id"): n for _, n in pgmmv.leaves(doc, "fontList")}
        out = []
        for ptr, n in pgmmv.leaves(doc, "textList"):
            text, loc = pgmmv.text_of(n, main, langs)
            if not text.strip():
                continue
            u = uses.get(n.get("id"), [])
            f = fonts.get(n.get("fontId"))
            ctx = f"text '{n.get('name', '')}'"
            if u:
                ctx += f", shown in a {'message window' if u[0]['kind'] == 'message' else 'scrolling message'}"
                if u[0].get("width"):
                    ctx += f" {u[0]['width']} px wide"
            if "\n" in text:
                ctx += f", {text.count(chr(10)) + 1} lines"
            if f is not None and f.get("imageFontFlag"):
                ctx += ", bitmap font"
            out.append({"id": f"{rel}::{json.dumps({'text': n.get('id')})}", "text": text, "ctx": ctx, "file": rel,
                        "lang": loc})
        return out

    def apply(self, game, project, out, results, settings, log):
        from .. import pgmmv, projects
        rel = pgmmv.project_rel(game)
        src = Path(game) / rel
        raw = pgmmv.read_plain(src, project_dir=project).decode("utf-8-sig")
        doc = json.loads(raw)
        langs, main = pgmmv.languages(doc)
        mode = settings.get("pgmmv_locales") or "all"
        targets = langs if mode == "all" else [mode]
        nodes = {n.get("id"): n for _, n in pgmmv.leaves(doc, "textList")}
        n_set = 0
        for f, locs in group_results(results).items():
            if f != rel:
                continue
            for loc, text in locs.items():
                tid = json.loads(loc).get("text")
                node = nodes.get(tid)
                if node is None:
                    continue
                if not isinstance(node.get("text"), dict):
                    node["text"] = {}
                for t in targets:
                    node["text"][t] = text
                n_set += 1
        translated = {json.loads(k.partition('::')[2]).get('text'): v for k, v in results.items()
                      if k.startswith(rel + "::")}
        written = [rel]
        if settings.get("pgmmv_fix_fonts", True):
            ff = pgmmv.replacement_font(project, settings, list(translated.values()))
            rr = pgmmv.root_rel(Path(game))
            for f in pgmmv.fix_image_fonts(project, doc, translated, Path(out) / rr, ff, log):
                written.append(str(f.relative_to(out)))
        dst = Path(out) / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(projects.dump_data(doc, raw, rel), encoding="utf-8")
        log(f"Pixel Game Maker MV: {n_set} texts translated (written for: {', '.join(targets)})")
        for p in pgmmv.font_problems(doc, translated)[:20]:
            log("  !! " + p)
        return written
