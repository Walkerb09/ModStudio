from .bethesda import Bethesda
from .gamemaker import GameMaker
from .pgmmv import PGMMV
from .generic import Generic
from .godot import Godot
from .renpy import RenPy
from .rpgmaker import RPGMaker
from .unity import Unity

ADAPTERS = {a.name: a for a in (RPGMaker(), RenPy(), GameMaker(), PGMMV(), Unity(), Bethesda(), Godot(), Generic())}


def detect(game):
    scores = sorted(((a.detect(game), a.name) for a in ADAPTERS.values()), reverse=True)
    return [{"engine": n, "label": ADAPTERS[n].label, "score": s} for s, n in scores if s > 0]


def get(name):
    return ADAPTERS[name]
