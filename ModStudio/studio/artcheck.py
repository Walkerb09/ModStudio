"""Qwen checks each generated image against what was asked for, and the image model retries with fixes.

Qwen sees the new image next to a training image of each requested character (plus the look the training found for
them), and judges: are the characters right (hair colour and style, eyes, body type, outfit, accessories), is the count, pose,
action and scene what was asked, and are there obvious defects. If not, it suggests tags to add and tags to avoid,
and art.generate tries again with a new seed. The best attempt is kept; rejected ones go to art/rejected/.
"""
import base64
import io

from . import projects

CHECK_PROMPT = """You are checking an AI-generated game image before it's used. IMAGE 1 is the new image.
{refs}
The request was: {request}
{looks}
This is game art, not film continuity: be fair, not picky. Fail it ONLY for real misses:
1. A requested character isn't recognisably themselves: wrong hair colour or clearly different hairstyle, wrong eye
   colour, a clearly different body type (a petite girl drawn tall and muscular, a big chest drawn flat or the
   reverse), a different outfit, or a SIGNATURE item missing (the hat, horns, ribbon or weapon they always have).
   Name each one, e.g. "Lumi: hair is blonde, should be pink" or "Goddess of Magic: missing her witch hat".
2. The wrong number of people, or the asked-for action/expression clearly not there.
3. Broken anatomy: extra or missing limbs or fingers, merged bodies, a broken face; text or a watermark.
Let these pass: small outfit details, slightly different shades, a different angle or framing, a pose that's close
to what was asked, lighting, background details, art-style differences.
Reply with JSON only:
{{"score": 0-10, "ok": true or false, "problems": ["..."], "add": "{add_hint}", "avoid": "{avoid_hint}"}}
"ok" is true when every requested character is recognisably right and nothing above is a real miss (score 6+)."""


def _url(img, max_side=768):
    from PIL import Image
    im = img.convert("RGBA")
    im.thumbnail((max_side, max_side))
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    bg.alpha_composite(im)
    buf = io.BytesIO()
    bg.convert("RGB").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _usable(name, rel):
    """-> picture size score, or 0 for a blank / one-colour image."""
    from PIL import Image
    from . import art
    try:
        im = Image.open(io.BytesIO(art.read_game_image(name, rel)))
    except Exception:  # noqa: BLE001
        return 0
    vis, spread = art.content_info(im)
    if vis < 0.03 or spread < 8:
        return 0
    return im.width * im.height * vis


def references(name, characters):
    """{character: project path} - the image Qwen compares against: the one you picked (👤 in the Art tab), else
    the biggest real image (not blank or one colour) of that character alone, else one with others."""
    from . import style
    cfg = style.config_for(name)
    train = cfg.get("train", [])
    picked = {k.lower(): v for k, v in (cfg.get("char_refs") or {}).items()}
    out = {}
    for c in characters or []:
        if picked.get(c.lower()) and _usable(name, picked[c.lower()]):
            out[c] = picked[c.lower()]
            continue
        solo = [t["path"] for t in train if [x.lower() for x in style.split_chars(t.get("character", ""))] == [c.lower()]]
        anyc = [t["path"] for t in train if c.lower() in [x.lower() for x in style.split_chars(t.get("character", ""))]]
        for group in (solo, anyc):
            scored = sorted(((_usable(name, r), r) for r in group[:40]), reverse=True)
            if scored and scored[0][0] > 0:
                out[c] = scored[0][1]
                break
    return out


def looks(name, characters):
    from . import style
    known = style.known_looks(name)
    return {c: known.get(c.lower(), []) for c in characters or [] if known.get(c.lower())}


def check(name, img, request, characters=None, tags_mode=True):
    """-> {"ok", "score", "problems", "add", "avoid"}. Raises if Qwen can't be reached."""
    from PIL import Image
    from . import art, llm
    characters = [c for c in (characters or []) if c][:4]
    refs = references(name, characters)
    content = [{"type": "image_url", "image_url": {"url": _url(img)}}]
    lines = []
    for i, (c, rel) in enumerate(refs.items()):
        try:
            ref = Image.open(io.BytesIO(art.read_game_image(name, rel)))
        except Exception:  # noqa: BLE001
            continue
        content.append({"type": "image_url", "image_url": {"url": _url(ref, 512)}})
        lines.append(f"IMAGE {len(content)} is the game's own art of {c} (the reference for how {c} must look).")
    missing = [c for c in characters if c not in refs]
    if missing:
        lines.append("No reference image for: " + ", ".join(missing) + " (judge them by the request only).")
    lk = looks(name, characters)
    look_txt = ("Their usual look: " + "; ".join(f"{c}: {', '.join(v)}" for c, v in lk.items()) + ".") if lk else ""
    text = CHECK_PROMPT.format(
        refs="\n".join(lines) or "There are no character references; judge by the request.",
        request=request.strip() or "(no details)", looks=look_txt,
        add_hint=("comma-separated Danbooru tags to add to the prompt to fix it" if tags_mode
                  else "a few words to add to the prompt to fix it"),
        avoid_hint="comma-separated tags for the negative prompt" if tags_mode else "words for the negative prompt")
    content.insert(0, {"type": "text", "text": text})
    reply = llm.chat([{"role": "user", "content": content}], temperature=0.1, max_tokens=900, think=False)
    data = llm.extract_json(reply)
    try:
        score = float(data.get("score", 0))
    except (TypeError, ValueError):
        score = 0.0
    probs = [str(p) for p in (data.get("problems") or []) if str(p).strip()][:8]
    ok = bool(data.get("ok")) and score >= 6
    return {"ok": ok, "score": score, "problems": probs,
            "add": str(data.get("add") or "").strip(), "avoid": str(data.get("avoid") or "").strip()}


def merge_tags(*parts):
    """Join tag strings, dropping duplicates (case-insensitive) and empties."""
    seen, out = set(), []
    for p in parts:
        for t in (p or "").split(","):
            t = t.strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return ", ".join(out)


def enabled(name, override=None):
    if override is not None:
        return bool(override)
    try:
        return bool(projects.settings(name).get("art_check", True))
    except FileNotFoundError:
        return True


def tries(name, override=None):
    if override:
        return max(1, min(6, int(override)))
    try:
        return max(1, min(6, int(projects.settings(name).get("art_check_tries", 3))))
    except (FileNotFoundError, TypeError, ValueError):
        return 3
