"""GameMaker / GameMaker Studio 1.x / 2.x.

Compiled games (data.win, game.unx, game.ios, game.droid): strings and code go through the
UndertaleModTool CLI using the Mod Studio .csx scripts in tools/.
Source projects (.yyp / .project.gmx): string literals are read straight from the .gml files.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .. import config
from .base import Adapter, out_path

DATA_NAMES = ("data.win", "game.unx", "game.ios", "game.droid", "data.unx")
GML_STR = re.compile(r'(?<!@)"((?:[^"\\\n]|\\.)*)"')


def utmt_cli():
    p = os.environ.get("MODSTUDIO_UTMT") or shutil.which("UndertaleModCli")
    if p:
        return p
    cand = config.TOOLS / "utmt" / "UndertaleModCli"
    return str(cand) if cand.exists() else None


def run_utmt(data_file, script, env_extra, output=None, log=print):
    cli = utmt_cli()
    if not cli:
        raise RuntimeError("UndertaleModTool CLI not installed (run install.sh, or set MODSTUDIO_UTMT).")
    cmd = [cli, "load", str(data_file), "--scripts", str(script)]
    if output:
        cmd += ["--output", str(output), "--overwrite"]
    env = dict(os.environ, **{k: str(v) for k, v in env_extra.items()})
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=3600)
    log((r.stdout + r.stderr)[-1200:])
    if r.returncode != 0:
        raise RuntimeError(f"UndertaleModCli failed ({r.returncode}); see log")


def find_data(game: Path):
    for n in DATA_NAMES:
        hits = sorted(game.rglob(n), key=lambda p: len(p.parts))
        if hits:
            return hits[0]
    return None


def find_source(game: Path):
    hits = list(game.rglob("*.yyp")) + list(game.rglob("*.project.gmx"))
    return hits[0].parent if hits else None


IDENT_RX = re.compile(r"[A-Za-z0-9_\-./:\\]+")      # asset/room/map ids, paths, keys: never text players read


def looks_like_prose(s):
    if IDENT_RX.fullmatch(s.strip()):
        return False
    return bool(re.search(r"[A-Za-zÀ-￿]", s)) and (" " in s or re.search(r"[^\x00-\x7F]", s)
                                                           or re.search(r"[.!?…]$", s))


class GameMaker(Adapter):
    name = "gamemaker"
    label = "GameMaker / GameMaker Studio"
    notes = ("Compiled games: click Prepare to dump strings and decompile code with UndertaleModTool. "
             "Code you write in the Code tab under mod/gml/ is compiled back into data.win on export. "
             "In GMS1-era games '#' is a line break in text. Source projects (.yyp) are edited directly.")

    def detect(self, game):
        if find_data(game):
            return 88
        if find_source(game):
            return 80
        return 0

    def _work(self, project):
        w = project / "work" / "gamemaker"
        w.mkdir(parents=True, exist_ok=True)
        return w

    def prepare(self, game, project, log):
        data = find_data(game)
        if not data:
            log("Source project detected; nothing to unpack.")
            return
        w = self._work(project)
        log(f"Dumping strings from {data.name} ...")
        run_utmt(data, config.TOOLS / "ms_export_strings.csx", {"MS_OUT": w / "strings.json"}, log=log)
        log("Reading the game's GameMaker version ...")
        try:
            run_utmt(data, config.TOOLS / "ms_export_info.csx", {"MS_OUT": w / "version.json"}, log=log)
        except RuntimeError as e:
            log(f"Version check failed (Qwen will go by the game's own code style): {e}")
        log("Reading the game's fonts ...")
        try:
            run_utmt(data, config.TOOLS / "ms_export_fonts.csx", {"MS_OUT": w / "fonts.json"}, log=log)
        except RuntimeError as e:
            log(f"Font list failed (Fonts tool won't see this game's fonts): {e}")
        log("Exporting sprites (for the AI and the Art tab) ...")
        try:
            run_utmt(data, config.TOOLS / "ms_export_sprites.csx", {"MS_OUT": project / "work" / "sprites"}, log=log)
        except RuntimeError as e:
            log(f"Sprite export failed (art tools won't see this game's sprites): {e}")
        log("Listing sounds ...")
        try:
            run_utmt(data, config.TOOLS / "ms_export_sounds.csx", {"MS_OUT": project / "work" / "sounds"}, log=log)
        except RuntimeError as e:
            log(f"Sound list failed (Sound tab won't see this game's sounds): {e}")
        log("Decompiling code (for the AI coder) ...")
        try:
            run_utmt(data, config.TOOLS / "ms_export_code.csx", {"MS_OUT": project / "work" / "code" / "gml"}, log=log)
        except RuntimeError as e:
            log(f"Code export failed (strings still fine): {e}")

    def extract(self, game, project, settings):
        data = find_data(game)
        entries = []
        if data:
            sj = self._work(project) / "strings.json"
            if not sj.exists():
                raise RuntimeError("Click Prepare first to dump the game's strings.")
            rel = str(data.relative_to(game))
            for row in json.loads(sj.read_text(encoding="utf-8")):
                s = row["s"]
                if not looks_like_prose(s):
                    continue
                entries.append({"id": f"{rel}::{row['i']}", "text": s, "file": rel,
                                "ctx": "GameMaker string; '#' may mean line break, keep it"})
            return entries
        src = find_source(game)
        for f in sorted(src.rglob("*.gml")):
            rel = str(f.relative_to(game))
            text = f.read_text(encoding="utf-8-sig", errors="replace")
            for m in GML_STR.finditer(text):
                s = m.group(1)
                if looks_like_prose(s):
                    entries.append({"id": f"{rel}::{m.start(1)}:{m.end(1)}", "text": s, "file": rel,
                                    "ctx": f"string literal in {f.stem}"})
        return entries

    def apply(self, game, project, out, results, settings, log):
        data = find_data(game)
        written = []
        if data:
            rel = str(data.relative_to(game))
            dst = out_path(game, out, data)
            current = data
            strings = {k.partition("::")[2]: v for k, v in results.items() if k.startswith(rel + "::")}
            if strings:
                tmp = self._work(project) / "import.json"
                tmp.write_text(json.dumps(strings, ensure_ascii=False), encoding="utf-8")
                run_utmt(current, config.TOOLS / "ms_import_strings.csx", {"MS_IN": tmp}, output=dst, log=log)
                current = dst
            from .. import sprites
            if sprites.mod_sprites(project):
                plan = sprites.build_plan(project, log)
                if plan:
                    pf = project / "work" / "sprite_import" / "plan.json"
                    pf.write_text(json.dumps(plan), encoding="utf-8")
                    tmp_out = dst.with_suffix(dst.suffix + ".spr")
                    run_utmt(current, config.TOOLS / "ms_import_sprites.csx", {"MS_IN": pf}, output=tmp_out, log=log)
                    tmp_out.replace(dst)
                    current = dst
            from .. import sound
            loose = [f for f in (project / "mod" / "files").rglob("*") if f.suffix.lower() in (".ogg", ".wav")] \
                if (project / "mod" / "files").exists() else []
            for f in loose:                      # GameMaker never plays loose sound files: make them sound assets
                (project / "mod" / "sounds").mkdir(parents=True, exist_ok=True)
                dst = project / "mod" / "sounds" / f.name
                if not dst.exists():
                    shutil.move(str(f), dst)
                    log(f"  sound {f.name}: moved from mod/files to the game's sounds (asset {f.stem}); GameMaker "
                        "only plays sounds that are inside data.win")
            spf = sound.gm_import_plan(project, log)
            if spf:
                tmp_out = dst.with_suffix(dst.suffix + ".snd")
                run_utmt(current, config.TOOLS / "ms_import_sounds.csx", {"MS_IN": spf}, output=tmp_out, log=log)
                tmp_out.replace(dst)
                current = dst
            gml_dir = project / "mod" / "gml"
            if gml_dir.is_dir() and any(gml_dir.glob("*.gml")):  # after sprites/sounds, so code can use new names
                tmp_out = dst.with_suffix(dst.suffix + ".tmp")
                run_utmt(current, config.TOOLS / "ms_import_code.csx", {"MS_IN": gml_dir}, output=tmp_out, log=log)
                tmp_out.replace(dst)
                current = dst
            if current != data:
                written.append(rel)
            return written
        by_file = {}
        for k, v in results.items():
            f, _, loc = k.partition("::")
            a, b = map(int, loc.split(":"))
            by_file.setdefault(f, []).append((a, b, v))
        for rel, spans in by_file.items():
            src = game / rel
            text = src.read_text(encoding="utf-8-sig", errors="replace")
            for a, b, v in sorted(spans, reverse=True):
                v = re.sub(r'(?<!\\)"', r'\\"', v)  # text keeps the file's own escapes
                text = text[:a] + v + text[b:]
            out_path(game, out, src).write_text(text, encoding="utf-8")
            written.append(rel)
        return written
