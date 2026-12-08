"""Adapter interface. An adapter knows how to pull text out of one engine's files and put it back.

Originals in <project>/game are never modified. apply() writes patched copies into <project>/out
mirroring the game's folder layout, so the out folder can be copied straight over the game.
"""
import json
import shutil
from pathlib import Path


class Adapter:
    name = "base"
    label = "Base"
    notes = ""

    def detect(self, game: Path) -> int:
        """Return a confidence score (0 = not this engine)."""
        return 0

    def prepare(self, game: Path, project: Path, log) -> None:
        """Optional unpacking step (e.g. GameMaker data.win string dump, Ren'Py tl generation)."""

    def extract(self, game: Path, project: Path, settings: dict) -> list:
        """Return entries: {id, text, ctx?, max_len?, file}."""
        raise NotImplementedError

    def apply(self, game: Path, project: Path, out: Path, results: dict, settings: dict, log) -> list:
        """Write translated files into out. Return list of written relative paths."""
        raise NotImplementedError


def read_json(p: Path):
    raw = p.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return json.loads(raw.decode("utf-8"))


def write_json_like(p: Path, data, compact=True):
    p.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        p.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    else:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def out_path(game: Path, out: Path, src: Path) -> Path:
    dst = out / src.relative_to(game)
    dst.parent.mkdir(parents=True, exist_ok=True)
    return dst


def copy_to_out(game: Path, out: Path, src: Path) -> Path:
    dst = out_path(game, out, src)
    shutil.copy2(src, dst)
    return dst


def group_results(results: dict):
    """ids look like 'relative/file::locator' -> {file: {locator: text}}"""
    by_file = {}
    for k, v in results.items():
        f, _, loc = k.partition("::")
        by_file.setdefault(f, {})[loc] = v
    return by_file
