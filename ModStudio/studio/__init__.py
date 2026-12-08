from pathlib import Path

try:
    __version__ = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
except OSError:
    __version__ = "dev"
