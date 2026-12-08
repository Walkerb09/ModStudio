"""Godot 4 games built in the studio (see studio/godot.py). Text works like Generic (CSV / PO / JSON / TXT), so
the Translate tab can still translate the game's data files."""
from .generic import Generic


class Godot(Generic):
    name = "godot"
    label = "Godot 4 game (built in the studio)"
    notes = ("A game made from a Godot skeleton on the Build tab. Qwen writes its GDScript and data; every change is "
             "auto-tested headless; Export makes a Web build to play here, a Windows .exe, Linux, and the project.")

    def detect(self, game):
        return 0          # chosen when the game is created, never guessed for an imported game
