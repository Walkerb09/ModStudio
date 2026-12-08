"""Mask engine control codes before translation so the model can't break them, then restore."""
import re

PATTERNS = [
    r"\\[A-Za-z]+\[[^\]\n]*\]",          # RPG Maker \C[2] \N[1] \V[10] \I[64]
    r"\\[{}.|!<>^$G]",                   # RPG Maker \{ \} \. \| \! \> \< \^ \$ \G
    r"\{/?[a-zA-Z#][^{}\n]*\}",          # Ren'Py {b} {/b} {w=0.5} {color=#f00}, C# {name}
    r"\{\d+(?::[^{}]*)?\}",              # C#/Unity {0} {1:N2}
    r"\[[A-Za-z_][\w.\[\]'\"!]*\]",      # Ren'Py [player_name] [p.name!t]
    r"%\(\w+\)[sdif]",                   # Python %(name)s
    r"%\d+\$[sdif]|%[-+0#]*\d*(?:\.\d+)?[sdifxXc]|%%",  # printf
    r"</?[A-Za-z][^<>\n]{0,80}>",        # rich text / Bethesda <Alias=Player> <color=red> <b>
    r"\$[A-Za-z_]\w*",                   # $variables
    r"\\[nrt]",                          # literal escapes stored in text
    r"\r?\n",                            # real line breaks (kept exactly where they are)
]
RX = re.compile("|".join(f"(?:{p})" for p in PATTERNS))
TOKEN_RX = re.compile(r"⟦(\d+)⟧")


def mask(text):
    codes = []

    def sub(m):
        codes.append(m.group(0))
        return f"⟦{len(codes) - 1}⟧"

    return RX.sub(sub, text), codes


def unmask(text, codes):
    """Restore codes. Returns (text, ok). ok=False if the model lost or invented tokens."""
    seen = [int(n) for n in TOKEN_RX.findall(text)]
    ok = sorted(seen) == list(range(len(codes)))
    out = TOKEN_RX.sub(lambda m: codes[int(m.group(1))] if int(m.group(1)) < len(codes) else "", text)
    return out, ok


def needs_translation(text):
    """Skip empty strings, pure codes, numbers, file paths and identifiers."""
    if not text or not text.strip():
        return False
    masked, _ = mask(text)
    core = TOKEN_RX.sub("", masked).strip()
    if not core:
        return False
    if re.fullmatch(r"[\d\s.,:;+\-*/%()#=_]+", core):
        return False
    if re.fullmatch(r"[\w\-./\\]+\.(png|ogg|wav|mp3|json|txt|rpy|ttf|otf|webm|m4a|jpg|gml|win)", core, re.I):
        return False
    if re.fullmatch(r"[a-z]+(_[a-z0-9]+)+", core):  # snake_case identifiers
        return False
    return True
