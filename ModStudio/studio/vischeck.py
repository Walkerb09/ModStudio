"""Visual checks: after a cloud test passes, Qwen looks at the screenshots (original game vs modded game) and says
whether the change the user asked for actually shows on screen. A test can pass because nothing crashed while the
requested change isn't visible at all."""
import io

from . import projects

PROMPT = """You check a game mod by looking at screenshots from an automatic test run.

What the user asked for: {request}
What the test did: {scenario}

{images}

Questions:
1. Is the request about something you can SEE on screen at the point these screenshots were taken (art, text,
   layout, a menu, a background, a character)? Things like damage numbers that weren't shown, sounds, or game logic
   are NOT visual: then "visual" is false.
2. If it is visual: does the MODDED game show the requested change? Compare with the ORIGINAL when given. Be strict:
   if the original and the modded screenshots look the same in the part the request is about, the change is not
   visible.

Answer ONLY JSON: {{"visual": true/false, "visible": true/false, "why": "one or two sentences: what you see in the
modded screenshots that shows it, or what's still wrong"}}"""


def _imgs(name, set_, files, n):
    from PIL import Image
    d = projects.pdir(name) / "work" / "playtest" / set_
    out = []
    for fn in [f for f in files if f][-n:]:
        try:
            out.append(Image.open(d / fn))
        except Exception:  # noqa: BLE001
            continue
    return out


def check(name, request, scenario, shots, base_shots=None, chat=None):
    """-> {"visual": bool, "visible": bool, "why": str}. Raises if Qwen can't be reached."""
    from . import artcheck, llm
    chat = chat or llm.chat
    mod = _imgs(name, "shots", shots or [], 2)
    base = _imgs(name, "shots_base", base_shots or [], 2)
    if not mod:
        return {"visual": False, "visible": False, "why": "no screenshots"}
    content, lines = [], []
    for im in base:
        content.append({"type": "image_url", "image_url": {"url": artcheck._url(im, 896)}})
        lines.append(f"IMAGE {len(content)}: the ORIGINAL game at the end of the same test.")
    for im in mod:
        content.append({"type": "image_url", "image_url": {"url": artcheck._url(im, 896)}})
        lines.append(f"IMAGE {len(content)}: the MODDED game at the end of the test.")
    text = PROMPT.format(request=(request or scenario or "").strip()[:1500], scenario=(scenario or "").strip()[:500],
                         images="\n".join(lines))
    reply = chat([{"role": "user", "content": [{"type": "text", "text": text}] + content}],
                 temperature=0.1, max_tokens=600, think=False, retries=1)   # Qwen down: skip it, no waiting
    d = llm.extract_json(reply) or {}
    return {"visual": bool(d.get("visual")), "visible": bool(d.get("visible")),
            "why": " ".join(str(d.get("why") or "").split())[:400]}


def last_request(name):
    """The user's latest chat message (what they asked Qwen to change)."""
    from . import coder
    try:
        for m in reversed(coder.load_chat(name)):
            if m.get("role") == "user" and str(m.get("content") or "").strip():
                c = m["content"]
                return (c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict)))[:1500]
    except Exception:  # noqa: BLE001
        pass
    return ""
