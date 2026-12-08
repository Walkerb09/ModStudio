"""Ren'Py. Works on translation files in game/tl/<language>/ (the official Ren'Py way).

prepare() can create them for you: it unpacks .rpa archives (unrpa), decompiles .rpyc when there
is no source (unrpyc, if installed), then runs the Ren'Py SDK's `translate` command.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

from .base import Adapter, out_path

STR_RX = re.compile(r'"((?:[^"\\]|\\.)*)"')
SDK = Path(os.environ.get("RENPY_SDK", "/workspace/modstudio/tools/renpy-sdk"))


def _to_text(raw):
    return raw.replace('\\"', '"')


def _to_raw(text):
    return re.sub(r'(?<!\\)"', r'\\"', text)


def game_dir(game: Path):
    for p in [game / "game"] + [d / "game" for d in game.iterdir() if d.is_dir()]:
        if p.is_dir():
            return p
    return None


def lang_of(settings):
    return re.sub(r"\W+", "_", (settings.get("renpy_lang") or settings.get("target") or "english").lower())


class RenPy(Adapter):
    name = "renpy"
    label = "Ren'Py"
    notes = ("Fills game/tl/<language>/ translation files. Run Prepare first if the game has no tl folder "
             "for your language yet. The exported game starts in that language (zz_modstudio_lang.rpy).")

    def detect(self, game):
        g = game_dir(game)
        if not g:
            return 0
        if any(g.rglob("*.rpy")) or any(g.rglob("*.rpyc")) or any(g.glob("*.rpa")):
            return 85
        return 0

    def prepare(self, game, project, log):
        g = game_dir(game)
        lang = lang_of(project_settings(project))
        rpas = list(g.glob("*.rpa"))
        if rpas:
            log(f"Unpacking {len(rpas)} .rpa archive(s)...")
            for a in rpas:
                r = subprocess.run(["unrpa", "-mp", str(g), str(a)], stdin=subprocess.DEVNULL, capture_output=True, text=True)
                if r.returncode != 0:
                    log("unrpa failed: " + r.stderr[-400:])
                else:
                    # keep archive out of the way so Ren'Py loads the unpacked files
                    a.rename(a.with_suffix(".rpa.unpacked"))
        if not any(g.rglob("*.rpy")) and any(g.rglob("*.rpyc")):
            unrpyc = shutil.which("unrpyc") or (str(SDK.parent / "unrpyc" / "unrpyc.py")
                                                 if (SDK.parent / "unrpyc" / "unrpyc.py").exists() else None)
            if unrpyc:
                log("Decompiling .rpyc scripts...")
                cmd = ([unrpyc] if not unrpyc.endswith(".py") else ["python3", unrpyc]) + [str(g)]
                r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
                log(r.stdout[-400:] + r.stderr[-400:])
            else:
                log("Only .rpyc found and unrpyc is not installed; install it (see README) or upload sources.")
        sh = SDK / "renpy.sh"
        if sh.exists():
            log(f"Generating Ren'Py translation files for '{lang}'...")
            r = subprocess.run([str(sh), str(g.parent), "translate", lang], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               timeout=1800)
            log((r.stdout + r.stderr)[-1500:] or "done")
        else:
            log("Ren'Py SDK not found at " + str(SDK) + "; skipping tl generation.")

    def _tl_files(self, game, settings):
        g = game_dir(game)
        d = g / "tl" / lang_of(settings)
        return sorted(d.rglob("*.rpy")) if d.is_dir() else []

    def extract(self, game, project, settings):
        entries = []
        files = self._tl_files(game, settings)
        if not files:
            raise RuntimeError(f"No game/tl/{lang_of(settings)}/ folder yet. Click Prepare to generate it.")
        for f in files:
            rel = str(f.relative_to(game))
            lines = f.read_text(encoding="utf-8-sig").splitlines()
            for i, line in enumerate(lines):
                s = line.strip()
                # dialogue: '# e "Hello"' followed by the live line
                if s.startswith("# ") and STR_RX.search(s) and not s.startswith("# game/") \
                        and not s.startswith("# TODO") and i + 1 < len(lines):
                    nxt = lines[i + 1].strip()
                    if nxt and not nxt.startswith("#") and STR_RX.search(nxt):
                        orig = STR_RX.findall(s)[-1]
                        speaker = s[2:].split('"')[0].strip()
                        entries.append({"id": f"{rel}::{i + 1}", "text": _to_text(orig), "file": rel,
                                        "ctx": f"dialogue, speaker: {speaker or 'narrator'}"})
                # strings: old "..." / new "..."
                elif s.startswith("old ") and i + 1 < len(lines) and lines[i + 1].strip().startswith("new "):
                    m = STR_RX.search(s)
                    if m:
                        entries.append({"id": f"{rel}::{i + 1}", "text": _to_text(m.group(1)), "file": rel,
                                        "ctx": "UI / menu string"})
        return entries

    def apply(self, game, project, out, results, settings, log):
        written = []
        by_file = {}
        for k, v in results.items():
            f, _, ln = k.partition("::")
            by_file.setdefault(f, {})[int(ln)] = v
        for rel, rows in by_file.items():
            src = game / rel
            lines = src.read_text(encoding="utf-8-sig").splitlines()
            for ln, text in rows.items():
                line = lines[ln]
                ms = list(STR_RX.finditer(line))
                if not ms:
                    continue
                m = ms[-1] if not line.strip().startswith("new ") else ms[0]
                lines[ln] = line[:m.start()] + '"' + _to_raw(text) + '"' + line[m.end():]
            dst = out_path(game, out, src)
            dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
            written.append(rel)
        g = game_dir(game)
        lang = lang_of(settings)
        flag = out_path(game, out, g / "zz_modstudio_lang.rpy")
        flag.write_text(f'# Added by Mod Studio: start the game in the translated language.\n'
                        f'define config.language = "{lang}"\n', encoding="utf-8")
        written.append(str(flag.relative_to(out)))
        log(f"Ren'Py: wrote {len(written)} files")
        return written


def project_settings(project: Path):
    import json
    p = project / "project.json"
    return json.loads(p.read_text()) if p.exists() else {}
