"""Manga / anime effects on still images: pop-up symbols (! ? !? heart, music note, ..., anger vein, sweat drop,
sparkles, light bulb, Zzz), surprise lines, focus lines, face effects (blush, tears, gloom) and speech bubbles.

Two ways to apply them:
- overlay (default): drawn crisply on top of the picture, nothing else changes. Qwen looks at the image first to
  find each character's head, eyes and mouth so effects land in the right place.
- painted: the image model redraws the picture lightly (img2img) with the matching Danbooru tags, so the effect is
  painted in the game's style. Needed for effects that change the face itself (shocked white eyes).

Positions are fractions of the image (0..1). Every result is a new gallery image; an effects-only transparent PNG is
saved next to it (…-fx.png) for engines that show it as a separate picture over the character.
"""
import io
import json
import math
import time

from . import config, projects

SYMBOLS = ("exclaim", "question", "surprise", "heart", "music", "ellipsis", "anger", "sweat", "sparkle", "idea",
           "sleep")
LINES = ("notice", "focus")
FACE = ("blush", "tears", "gloom", "shock")
KINDS = SYMBOLS + LINES + FACE + ("bubble",)
LABELS = {"exclaim": "!", "question": "?", "surprise": "!?", "heart": "heart", "music": "music note",
          "ellipsis": "…", "anger": "anger vein", "sweat": "sweat drop", "sparkle": "sparkles", "idea": "light bulb",
          "sleep": "Zzz", "notice": "surprise lines", "focus": "focus lines", "blush": "blush", "tears": "tears",
          "gloom": "gloom", "shock": "shocked eyes (painted)", "bubble": "speech bubble"}
# Danbooru tags for painted mode
TAGS = {"exclaim": "spoken exclamation mark, surprised", "question": "spoken question mark, confused",
        "surprise": "spoken interrobang, surprised", "heart": "spoken heart, heart", "music": "spoken musical note",
        "ellipsis": "spoken ellipsis, ...", "anger": "anger vein, angry", "sweat": "sweatdrop, nervous",
        "sparkle": "sparkle", "idea": "lightbulb, idea", "sleep": "zzz, sleeping", "notice": "notice lines, surprised",
        "focus": "emphasis lines", "blush": "blush", "tears": "tears, crying", "gloom": "shaded face, gloom (expression)",
        "shock": "empty eyes, shocked, surprised, wide-eyed", "bubble": "speech bubble"}

INK = (25, 20, 30, 255)
WHITE = (255, 255, 255, 255)
COLOURS = {"exclaim": (225, 40, 50, 255), "question": (40, 110, 230, 255), "surprise": (225, 40, 50, 255),
           "heart": (240, 70, 120, 255), "music": (70, 60, 200, 255), "ellipsis": INK, "anger": (220, 30, 40, 255),
           "sweat": (120, 190, 255, 255), "sparkle": (255, 220, 60, 255), "idea": (255, 215, 40, 255),
           "sleep": (70, 90, 200, 255), "notice": INK, "focus": INK}


# --- where the characters are ------------------------------------------------------------------------------------
LOCATE_PROMPT = """Find every character's head in this image{names}. Use coordinates from 0 to 1000 relative to the
image width and height (0,0 = top-left). Reply with JSON only:
{{"heads": [{{"who": "name or empty", "head": [x1, y1, x2, y2], "eyes": [[x, y], [x, y]], "mouth": [x, y],
"facing": "left" or "right" or "front"}}]}}"""


def default_head(w, h):
    return {"who": "", "head": [0.35, 0.06, 0.65, 0.36], "eyes": [[0.45, 0.22], [0.55, 0.22]], "mouth": [0.5, 0.29],
            "facing": "front", "guess": True}


def _norm(v):
    return max(0.0, min(1.0, float(v) / 1000.0))


def locate(img, characters=None, log=print):
    """Qwen finds heads, eyes and mouths. -> list of heads with fractional coordinates (biggest head first).
    Falls back to a guess (top-centre) if Qwen can't be reached."""
    from . import artcheck, llm
    names = (" (the characters are: " + ", ".join(characters) + "; say which is which)") if characters else ""
    try:
        reply = llm.chat([{"role": "user", "content": [
            {"type": "text", "text": LOCATE_PROMPT.format(names=names)},
            {"type": "image_url", "image_url": {"url": artcheck._url(img, 1024)}}]}],
            temperature=0.1, max_tokens=800, think=False)
        data = llm.extract_json(reply)
        heads = []
        for hd in data.get("heads") or []:
            box = [_norm(v) for v in (hd.get("head") or [])[:4]]
            if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
                continue
            bw, bh = box[2] - box[0], box[3] - box[1]
            eyes = [[_norm(e[0]), _norm(e[1])] for e in (hd.get("eyes") or []) if isinstance(e, list) and len(e) >= 2]
            if len(eyes) < 2:
                eyes = [[box[0] + bw * 0.33, box[1] + bh * 0.55], [box[0] + bw * 0.67, box[1] + bh * 0.55]]
            m = hd.get("mouth")
            mouth = [_norm(m[0]), _norm(m[1])] if isinstance(m, list) and len(m) >= 2 else \
                [box[0] + bw * 0.5, box[1] + bh * 0.8]
            heads.append({"who": str(hd.get("who") or ""), "head": box, "eyes": sorted(eyes[:2]), "mouth": mouth,
                          "facing": str(hd.get("facing") or "front").lower()})
        heads.sort(key=lambda x: -(x["head"][2] - x["head"][0]) * (x["head"][3] - x["head"][1]))
        if heads:
            return heads
        log("  Qwen found no heads; placing effects at the top centre")
    except Exception as e:  # noqa: BLE001
        log(f"  couldn't ask Qwen where the heads are ({e}); placing effects at the top centre")
    return [default_head(*img.size)]


def pick_head(heads, who):
    if who:
        w = str(who).lower()
        for hd in heads:
            if hd["who"] and (hd["who"].lower() == w or w in hd["who"].lower()):
                return hd
        if isinstance(who, int) or str(who).isdigit():
            i = int(who)
            if 0 <= i < len(heads):
                return heads[i]
    return heads[0]


# --- drawing helpers (everything is drawn at 2x and scaled down for smooth edges) --------------------------------
def _font(size, bold=True, text=""):
    from PIL import ImageFont
    cjk = any("\u3000" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af" or "\uff00" <= ch <= "\uffef" for ch in text)
    names = ("NotoSansJP.ttf", "NotoSansSC.ttf", "NotoSans.ttf") if cjk else ("NotoSansJP.ttf", "NotoSans.ttf")
    for name in names:
        f = config.TOOLS / "fonts" / name
        if f.exists():
            try:
                ft = ImageFont.truetype(str(f), int(size), layout_engine=ImageFont.Layout.BASIC)
                if bold:
                    try:
                        ft.set_variation_by_name("Black")
                    except Exception:  # noqa: BLE001
                        try:
                            ft.set_variation_by_name("Bold")
                        except Exception:  # noqa: BLE001
                            pass
                return ft
            except OSError:
                continue
    system = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"]
    for f in (system[::-1] if cjk else system):
        try:
            return ImageFont.truetype(f, int(size), layout_engine=ImageFont.Layout.BASIC)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=int(size))
    except TypeError:
        return ImageFont.load_default()


def _outlined_poly(d, pts, fill, s, outline=WHITE, ink=INK):
    """Manga look: thin dark ink edge, white border, colour fill."""
    w = max(2, int(s * 0.045))
    d.line(pts + [pts[0]], fill=ink, width=w * 3 + 2, joint="curve")
    d.polygon(pts, fill=ink)
    d.line(pts + [pts[0]], fill=outline, width=w * 2, joint="curve")
    d.polygon(pts, fill=outline)
    inner = _shrink(pts, w)
    d.polygon(inner, fill=fill)


def _shrink(pts, by):
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    out = []
    for x, y in pts:
        dx, dy = x - cx, y - cy
        L = math.hypot(dx, dy) or 1
        k = max(0.0, (L - by) / L)
        out.append((cx + dx * k, cy + dy * k))
    return out


def _outlined_circle(d, c, r, fill, s):
    w = max(2, int(s * 0.045))
    x, y = c
    d.ellipse((x - r - w * 1.5 - 1, y - r - w * 1.5 - 1, x + r + w * 1.5 + 1, y + r + w * 1.5 + 1), fill=INK)
    d.ellipse((x - r - w, y - r - w, x + r + w, y + r + w), fill=WHITE)
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _text(d, xy, text, size, fill, anchor="mm"):
    ft = _font(size)
    w = max(2, int(size * 0.06))
    d.text(xy, text, font=ft, fill=INK, anchor=anchor, stroke_width=w * 2 + 2, stroke_fill=INK)
    d.text(xy, text, font=ft, fill=fill, anchor=anchor, stroke_width=w, stroke_fill=WHITE)


def _heart_pts(cx, cy, s):
    pts = []
    for i in range(48):
        t = 2 * math.pi * i / 48
        x = 16 * math.sin(t) ** 3
        y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + x * s / 34, cy + y * s / 34))
    return pts


def _drop_pts(cx, cy, s):
    """Teardrop pointing up: round bottom, sharp top."""
    r = s * 0.32
    pts = [(cx, cy - s * 0.55)] + [(cx + r * math.cos(math.radians(a)), cy + s * 0.12 + r * math.sin(math.radians(a)))
                                   for a in range(-20, 201, 12)]
    return pts


def _star4(cx, cy, s, thin=0.22):
    pts = []
    for i in range(8):
        a = math.pi / 4 * i - math.pi / 2
        r = s / 2 if i % 2 == 0 else s / 2 * thin
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def draw_symbol(d, kind, cx, cy, s, colour=None):
    """One pop-up symbol of size s (px) centred on (cx, cy)."""
    col = tuple(colour) if colour else COLOURS.get(kind, INK)
    if kind == "exclaim":
        bar = [(cx - s * 0.16, cy - s * 0.5), (cx + s * 0.16, cy - s * 0.5), (cx + s * 0.07, cy + s * 0.18),
               (cx - s * 0.07, cy + s * 0.18)]
        _outlined_poly(d, bar, col, s)
        _outlined_circle(d, (cx, cy + s * 0.38), s * 0.1, col, s)
    elif kind in ("question", "surprise"):
        _text(d, (cx, cy), "?" if kind == "question" else "!?", s * (1.05 if kind == "question" else 0.95), col)
    elif kind == "heart":
        _outlined_poly(d, _heart_pts(cx, cy, s), col, s)
    elif kind == "music":
        hx, hy = cx - s * 0.12, cy + s * 0.3
        stem = [(hx + s * 0.13, cy - s * 0.45), (hx + s * 0.22, cy - s * 0.45), (hx + s * 0.22, hy),
                (hx + s * 0.13, hy)]
        flag = [(hx + s * 0.22, cy - s * 0.45), (hx + s * 0.5, cy - s * 0.2), (hx + s * 0.45, cy - s * 0.08),
                (hx + s * 0.22, cy - s * 0.25)]
        _outlined_poly(d, stem, col, s)
        _outlined_poly(d, flag, col, s)
        _outlined_circle(d, (hx, hy), s * 0.17, col, s)
    elif kind == "ellipsis":
        for i in (-1, 0, 1):
            x, y, r = cx + i * s * 0.3, cy + s * 0.15, s * 0.1
            w = max(2, int(s * 0.035))
            d.ellipse((x - r - w, y - r - w, x + r + w, y + r + w), fill=WHITE)
            d.ellipse((x - r, y - r, x + r, y + r), fill=col)
    elif kind == "anger":                      # the classic vein mark: four separate curved strokes
        u = s * 0.5
        w = max(3, int(s * 0.1))
        for ang in (45, 135, 225, 315):
            a = math.radians(ang)
            ox, oy = cx + math.cos(a) * u * 1.6, cy + math.sin(a) * u * 1.6
            R = u * 1.15
            toward = (ang + 180) % 360
            box = (ox - R, oy - R, ox + R, oy + R)
            d.arc(box, toward - 28, toward + 28, fill=INK, width=w + max(6, int(s * 0.07)))
            d.arc(box, toward - 27, toward + 27, fill=WHITE, width=w + max(3, int(s * 0.035)))
            d.arc(box, toward - 26, toward + 26, fill=col, width=w)
    elif kind == "sweat":
        pts = _drop_pts(cx, cy, s)
        _outlined_poly(d, pts, col, s)
        d.ellipse((cx - s * 0.12, cy + s * 0.02, cx - s * 0.02, cy + s * 0.14), fill=WHITE)
    elif kind == "sparkle":
        for dx, dy, k in ((0, 0, 1.0), (s * 0.45, -s * 0.3, 0.5), (-s * 0.42, s * 0.32, 0.4)):
            _outlined_poly(d, _star4(cx + dx, cy + dy, s * k), col, s * k)
    elif kind == "idea":
        r = s * 0.28
        for i in range(7):
            a = math.radians(-180 + i * 30)
            x1, y1 = cx + math.cos(a) * r * 1.35, cy - s * 0.08 + math.sin(a) * r * 1.35
            x2, y2 = cx + math.cos(a) * r * 1.85, cy - s * 0.08 + math.sin(a) * r * 1.85
            d.line((x1, y1, x2, y2), fill=INK, width=max(4, int(s * 0.1)))
            d.line((x1, y1, x2, y2), fill=col, width=max(2, int(s * 0.06)))
        base = [(cx - s * 0.12, cy + s * 0.15), (cx + s * 0.12, cy + s * 0.15), (cx + s * 0.1, cy + s * 0.35),
                (cx - s * 0.1, cy + s * 0.35)]
        _outlined_poly(d, base, (150, 150, 160, 255), s)
        _outlined_circle(d, (cx, cy - s * 0.08), r, col, s)
    elif kind == "sleep":
        for k, (dx, dy) in zip((0.45, 0.6, 0.8), ((-s * 0.35, s * 0.3), (0, 0), (s * 0.38, -s * 0.38))):
            _text(d, (cx + dx, cy + dy), "Z", s * k, col)


def draw_notice(d, hd, W, H, s, colour=None):
    """Surprise/notice lines: short tapered strokes fanning out above the head."""
    x1, y1, x2, y2 = hd["head"]
    cx, cy = (x1 + x2) / 2 * W, (y1 + y2) / 2 * H
    r = max((x2 - x1) * W, (y2 - y1) * H) * 0.62
    col = tuple(colour) if colour else INK
    for ang in (-150, -120, -90, -60, -30):
        a = math.radians(ang)
        p1 = (cx + math.cos(a) * r, cy + math.sin(a) * r)
        p2 = (cx + math.cos(a) * (r + s * 0.6), cy + math.sin(a) * (r + s * 0.6))
        nx, ny = -math.sin(a), math.cos(a)
        wdt = s * 0.07
        pts = [(p1[0] + nx * wdt * 0.3, p1[1] + ny * wdt * 0.3), (p2[0] + nx * wdt, p2[1] + ny * wdt),
               (p2[0] - nx * wdt, p2[1] - ny * wdt), (p1[0] - nx * wdt * 0.3, p1[1] - ny * wdt * 0.3)]
        d.line(pts + [pts[0]], fill=WHITE, width=max(3, int(s * 0.06)))
        d.polygon(pts, fill=col)


def draw_focus(d, hd, W, H, density=90, colour=None):
    """Focus / emphasis lines: thin wedges from the edges toward the character, leaving them clear."""
    import random
    rnd = random.Random(7)
    x1, y1, x2, y2 = hd["head"]
    cx, cy = (x1 + x2) / 2 * W, (y1 + y2) / 2 * H
    clear = max((x2 - x1) * W, (y2 - y1) * H) * 1.3
    far = math.hypot(W, H)
    col = tuple(colour) if colour else (20, 20, 25, 200)
    for i in range(density):
        a = 2 * math.pi * i / density + rnd.uniform(-0.02, 0.02)
        inner = clear * rnd.uniform(1.0, 1.6)
        wdt = rnd.uniform(0.004, 0.012)
        p = (cx + math.cos(a) * inner, cy + math.sin(a) * inner)
        q1 = (cx + math.cos(a - wdt) * far, cy + math.sin(a - wdt) * far)
        q2 = (cx + math.cos(a + wdt) * far, cy + math.sin(a + wdt) * far)
        d.polygon([p, q1, q2], fill=col)


def draw_blush(layer, hd, W, H):
    from PIL import Image, ImageDraw, ImageFilter
    (ex1, ey1), (ex2, ey2) = hd["eyes"]
    ed = math.hypot((ex2 - ex1) * W, (ey2 - ey1) * H) or W * 0.05
    soft = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(soft)
    hatch = ImageDraw.Draw(layer)
    for ex, ey in hd["eyes"]:
        cx, cy = ex * W, ey * H + ed * 0.42
        rx, ry = ed * 0.42, ed * 0.2
        sd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(255, 90, 120, 120))
        for k in (-1, 0, 1):
            x = cx + k * rx * 0.45
            hatch.line((x - ed * 0.06, cy + ry * 0.7, x + ed * 0.06, cy - ry * 0.7), fill=(220, 50, 80, 230),
                       width=max(2, int(ed * 0.035)))
    soft = soft.filter(ImageFilter.GaussianBlur(ed * 0.08))
    return Image.alpha_composite(soft, layer)


def draw_tears(d, hd, W, H):
    (ex1, ey1), (ex2, ey2) = hd["eyes"]
    ed = math.hypot((ex2 - ex1) * W, (ey2 - ey1) * H) or W * 0.05
    for ex, ey in hd["eyes"]:
        x, y = ex * W, ey * H + ed * 0.12
        d.line((x, y, x + ed * 0.03, y + ed * 0.55), fill=(150, 210, 255, 170), width=max(3, int(ed * 0.07)))
        pts = _drop_pts(x, y + ed * 0.62, ed * 0.22)
        d.polygon(pts, fill=(140, 200, 255, 230), outline=(60, 120, 200, 255))


def draw_gloom(layer, hd, W, H):
    from PIL import Image, ImageDraw
    x1, y1, x2, y2 = [hd["head"][0] * W, hd["head"][1] * H, hd["head"][2] * W, hd["head"][3] * H]
    eye_y = sum(e[1] for e in hd["eyes"]) / 2 * H
    shade = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    top, bottom = y1, eye_y + (y2 - y1) * 0.08
    steps = 24
    for i in range(steps):           # dark purple wash fading downward
        a = int(150 * (1 - i / steps))
        yy = top + (bottom - top) * i / steps
        sd.rectangle((x1, yy, x2, yy + (bottom - top) / steps + 1), fill=(40, 20, 70, a))
    mask = Image.new("L", layer.size, 0)
    ImageDraw.Draw(mask).ellipse((x1, y1 - (y2 - y1) * 0.1, x2, y2), fill=255)
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.paste(shade, (0, 0), mask)
    od = ImageDraw.Draw(out)
    n = 7
    for i in range(n):               # vertical gloom lines
        x = x1 + (x2 - x1) * (0.15 + 0.7 * i / (n - 1))
        od.line((x, top + (bottom - top) * 0.05, x, top + (bottom - top) * (0.55 + 0.35 * ((i * 37) % 10) / 10)),
                fill=(30, 15, 60, 210), width=max(2, int((x2 - x1) * 0.015)))
    return Image.alpha_composite(out, layer)


def _wrap(text, font, maxw, d):
    words = text.split(" ") if " " in text.strip() else list(text)     # CJK: wrap by character
    sep = " " if " " in text.strip() else ""
    lines, cur = [], ""
    for wd in words:
        t = (cur + sep + wd) if cur else wd
        if d.textlength(t, font=font) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


def draw_bubble(d, hd, W, H, text, kind="speech", side=None, size=1.0):
    """Speech (round), shout (spiky), thought (cloud) or whisper (dashed) bubble with a tail toward the mouth."""
    x1, y1, x2, y2 = [hd["head"][0] * W, hd["head"][1] * H, hd["head"][2] * W, hd["head"][3] * H]
    hw = x2 - x1
    fs = max(14, int(min(W, H) * 0.042 * size))
    font = _font(fs, bold=(kind == "shout"), text=text)
    maxw = min(W * 0.42, max(hw * 2.2, fs * 9))
    lines = _wrap(text.strip() or "…", font, maxw, d)[:6]
    lh = int(fs * 1.25)
    tw = max(d.textlength(t, font=font) for t in lines)
    th = lh * len(lines)
    bw, bh = tw + fs * 2.2, th + fs * 1.6
    if kind == "thought":
        bw, bh = bw * 1.18, bh * 1.25
    gap = fs * 0.6
    room_r, room_l = W - x2, x1
    sides = [side] if side in ("left", "right") else (["right", "left"] if room_r >= room_l else ["left", "right"])
    spots = []
    for sd in sides:                               # above the head first, then beside it
        spots.append((x2 - bw * 0.15 if sd == "right" else x1 - bw * 0.85, y1 - bh - gap * 0.3))
    for sd in sides:
        spots.append((x2 + gap if sd == "right" else x1 - bw - gap, y1 + (y2 - y1) * 0.05))
    spots.append((x2 - bw * 0.15 if sides[0] == "right" else x1 - bw * 0.85, 4))

    def overlap(px, py):
        ox = max(0, min(px + bw, x2) - max(px, x1))
        oy = max(0, min(py + bh, y2) - max(py, y1))
        return ox * oy

    def fits(px, py):
        return px >= 2 and py >= 2 and px + bw <= W - 2 and py + bh <= H - 2
    good = [p for p in spots if fits(*p)]
    if good:
        bx, by = min(good, key=lambda p: (overlap(*p) > 0, spots.index(p)))
    else:
        bx, by = spots[0]
    bx = max(4, min(W - bw - 4, bx))
    by = max(4, min(H - bh - 4, by))
    cx, cy = bx + bw / 2, by + bh / 2
    mx, my = hd["mouth"][0] * W, hd["mouth"][1] * H
    # the tail points at the mouth but stops just outside the head, so it never covers the face
    hcx, hcy = (x1 + x2) / 2, (y1 + y2) / 2
    hr = max(x2 - x1, y2 - y1) * 0.5
    dx, dy = cx - hcx, cy - hcy
    L = math.hypot(dx, dy) or 1
    mx, my = hcx + dx / L * hr * 0.95, hcy + dy / L * hr * 0.95
    lw = max(2, int(fs * 0.12))
    if kind == "thought":
        for k, t in enumerate((0.25, 0.45, 0.62)):
            r = fs * (0.18 + 0.12 * k)
            px, py = mx + (cx - mx) * t, my + (cy - my) * t
            d.ellipse((px - r, py - r, px + r, py + r), fill=WHITE, outline=INK, width=lw)
        import random
        rnd = random.Random(3)
        n = 11
        for i in range(n):
            a = 2 * math.pi * i / n
            r = fs * rnd.uniform(0.75, 1.0)
            px, py = cx + math.cos(a) * (bw / 2 - r), cy + math.sin(a) * (bh / 2 - r)   # puffs stay inside the box
            d.ellipse((px - r, py - r, px + r, py + r), fill=WHITE, outline=INK, width=lw)
        d.ellipse((bx + fs * 0.4, by + fs * 0.4, bx + bw - fs * 0.4, by + bh - fs * 0.4), fill=WHITE)
    elif kind == "shout":
        pts = []
        n = 22
        for i in range(n):
            a = 2 * math.pi * i / n
            k = 1.0 if i % 2 == 0 else 0.78
            pts.append((cx + math.cos(a) * bw * 0.62 * k, cy + math.sin(a) * bh * 0.68 * k))
        # tail: a spike toward the mouth
        ang = math.atan2(my - cy, mx - cx)
        tip = (mx, my)
        j = min(range(n), key=lambda i: abs(math.atan2(pts[i][1] - cy, pts[i][0] - cx) - ang))
        pts[j] = tip
        d.polygon(pts, fill=WHITE, outline=INK)
        d.line(pts + [pts[0]], fill=INK, width=lw)
    else:
        tail_base = 0.16 * min(bw, bh)
        ang = math.atan2(my - cy, mx - cx)
        nx, ny = -math.sin(ang), math.cos(ang)
        ex = cx + math.cos(ang) * bw * 0.42
        ey = cy + math.sin(ang) * bh * 0.42
        tip = (mx, my)
        tail = [(ex + nx * tail_base, ey + ny * tail_base), tip, (ex - nx * tail_base, ey - ny * tail_base)]
        box = (bx, by, bx + bw, by + bh)
        if kind == "whisper":
            d.polygon(tail, fill=WHITE)
            d.ellipse(box, fill=WHITE)
            for i in range(0, 360, 14):              # dashed edge
                d.arc(box, i, i + 8, fill=INK, width=lw)
        else:
            d.polygon(tail, fill=WHITE, outline=INK)
            d.line([tail[0], tail[1], tail[2]], fill=INK, width=lw)
            d.ellipse(box, fill=WHITE, outline=INK, width=lw)
            d.polygon(_shrink(tail, lw * 0.2), fill=WHITE)
            inner = (bx + lw, by + lw, bx + bw - lw, by + bh - lw)
            d.ellipse(inner, fill=WHITE)
    ty = cy - th / 2 + lh / 2
    for t in lines:
        d.text((cx, ty), t, font=font, fill=INK, anchor="mm")
        ty += lh


# --- apply -------------------------------------------------------------------------------------------------------
def symbol_spot(hd, W, H, kind):
    """Where a pop-up symbol goes: above the head on the side away from where the character faces (sweat drops
    and anger veins sit on the head itself)."""
    x1, y1, x2, y2 = hd["head"]
    hw, hh = (x2 - x1) * W, (y2 - y1) * H
    s = max(24.0, min(hw, hh) * 0.5)
    right = hd.get("facing") != "right"            # facing left/front -> symbol on the right
    if kind == "sweat":
        return (x2 * W - hw * 0.08 if right else x1 * W + hw * 0.08), y1 * H + hh * 0.3, s * 0.8
    if kind == "anger":
        return (x2 * W - hw * 0.18 if right else x1 * W + hw * 0.18), y1 * H + hh * 0.14, s * 0.95
    if kind == "sleep":
        return (x2 * W + s * 0.2 if right else x1 * W - s * 0.2), y1 * H - s * 0.1, s
    x = x2 * W + s * 0.15 if right else x1 * W - s * 0.15
    y = y1 * H - s * 0.05
    return x, y, s


def render(img, effects, heads, log=print):
    """-> (result RGBA, effects-only RGBA). effects: [{"type", "who", "text", "kind", "size", "colour", "at"}]"""
    from PIL import Image, ImageDraw
    base = img.convert("RGBA")
    W, H = base.size
    S = 2                                         # supersample
    layer = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    order = sorted(effects, key=lambda e: {"focus": 0, "gloom": 1, "blush": 2, "tears": 3}.get(e.get("type"), 5))
    for e in order:
        t = e.get("type")
        hd = pick_head(heads, e.get("who"))
        if e.get("at"):                             # manual position (fractions)
            ax, ay = float(e["at"][0]), float(e["at"][1])
            hw = (hd["head"][2] - hd["head"][0]) / 2
            hh = (hd["head"][3] - hd["head"][1]) / 2
            hd = dict(hd, head=[ax - hw, ay - hh, ax + hw, ay + hh])
        size = float(e.get("size") or 1.0)
        if t in SYMBOLS:
            x, y, s = symbol_spot(hd, W, H, t)
            s = s * size * S
            x, y = x * S, y * S
            x = max(s * 0.6, min(W * S - s * 0.6, x))
            y = max(s * 0.6, min(H * S - s * 0.6, y))
            if e.get("style") == "balloon":          # RPG Maker-style white balloon around the symbol
                r = s * 0.72
                d.ellipse((x - r, y - r, x + r, y + r), fill=WHITE, outline=INK, width=max(2, int(s * 0.05)))
                d.polygon([(x - r * 0.25, y + r * 0.85), (x + r * 0.15, y + r * 0.85), (x - r * 0.45, y + r * 1.35)],
                          fill=WHITE)
                s *= 0.8
            # drawn on its own layer and tilted a little away from the head, like a hand-placed manga symbol
            from PIL import Image as _I
            pad = int(s * 1.3)
            tmp = _I.new("RGBA", (pad * 2, pad * 2), (0, 0, 0, 0))
            draw_symbol(ImageDraw.Draw(tmp), t, pad, pad, s, e.get("colour"))
            tilt = 0 if t in ("ellipsis", "sleep") else (-12 if x > (hd["head"][0] + hd["head"][2]) / 2 * W * S else 12)
            if tilt:
                tmp = tmp.rotate(tilt, resample=_I.BICUBIC)
            layer.paste(tmp, (int(x - pad), int(y - pad)), tmp)
        elif t == "notice":
            draw_notice(d, hd, W * S, H * S, max(30, (hd["head"][2] - hd["head"][0]) * W * 0.55) * S * size,
                        e.get("colour"))
        elif t == "focus":
            draw_focus(d, hd, W * S, H * S, int(90 * size), e.get("colour"))
        elif t == "blush":
            layer = draw_blush(layer, hd, W * S, H * S)
            d = ImageDraw.Draw(layer)
        elif t == "tears":
            draw_tears(d, hd, W * S, H * S)
        elif t == "gloom":
            layer = draw_gloom(layer, hd, W * S, H * S)
            d = ImageDraw.Draw(layer)
        elif t == "bubble":
            draw_bubble(d, hd, W * S, H * S, str(e.get("text") or "…"), e.get("kind") or "speech",
                        e.get("side"), size)
        elif t == "shock":
            log("  'shock' changes the eyes themselves, so it's only done in painted mode")
    fx = layer.resize((W, H), Image.LANCZOS)
    return Image.alpha_composite(base, fx), fx


# --- painted mode: the image model paints each effect into a small masked area, in the game's art style ---------
PAINT_TAGS = {"exclaim": "spoken exclamation mark, !", "question": "spoken question mark, ?",
              "surprise": "spoken interrobang, !?", "heart": "spoken heart, floating heart",
              "music": "spoken musical note, musical note", "ellipsis": "spoken ellipsis, ...",
              "anger": "anger vein", "sweat": "sweatdrop", "sparkle": "sparkle, sparkling",
              "idea": "lightbulb", "sleep": "zzz, sleeping", "notice": "notice lines, surprised",
              "blush": "blush, embarrassed", "tears": "tears, streaming tears",
              "gloom": "shaded face, gloom (expression), depressed", "shock": "empty eyes, shocked, wide-eyed"}
STRENGTH = {"blush": 0.5, "tears": 0.55, "gloom": 0.6, "shock": 0.6, "notice": 0.8}   # symbols: 0.85
FACE_ONLY = ("blush", "tears", "gloom", "shock")
OVERLAY_ONLY = ("bubble", "focus")            # exact text / graphic lines stay crisp overlays

VERIFY_PROMPT = """IMAGE 1 is a crop of a game picture BEFORE an edit, IMAGE 2 the same crop AFTER. The edit was supposed
to add: {what}. Judge IMAGE 2: is that effect clearly there, drawn naturally in the picture's own art style, and is the
character otherwise unchanged and undamaged (face, hair, eyes intact)? Reply with JSON only:
{{"score": 0-10, "ok": true or false, "problem": "short reason if not ok"}}"""


def effect_mask(e, hd, W, H):
    """White = where the effect may be painted (pixels of the full image)."""
    from PIL import Image, ImageDraw
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    t = e["type"]
    x1, y1, x2, y2 = hd["head"][0] * W, hd["head"][1] * H, hd["head"][2] * W, hd["head"][3] * H
    hw, hh = x2 - x1, y2 - y1
    (ex1, ey1), (ex2, ey2) = [(ex * W, ey * H) for ex, ey in hd["eyes"]]
    ed = math.hypot(ex2 - ex1, ey2 - ey1) or hw * 0.3
    if t in SYMBOLS:
        x, y, sz = symbol_spot(hd, W, H, t)
        r = sz * float(e.get("size") or 1.0) * (0.62 if t in ("anger", "sweat") else 0.8)
        d.ellipse((x - r, y - r, x + r, y + r), fill=255)
    elif t == "notice":
        d.ellipse((x1 - hw * 0.35, y1 - hh * 0.55, x2 + hw * 0.35, y1 + hh * 0.2), fill=255)
        d.ellipse((x1 + hw * 0.08, y1 + hh * 0.05, x2 - hw * 0.08, y2), fill=0)       # keep the head itself
    elif t == "blush":
        for ex, ey in ((ex1, ey1), (ex2, ey2)):
            cy = ey + ed * 0.42
            d.ellipse((ex - ed * 0.5, cy - ed * 0.28, ex + ed * 0.5, cy + ed * 0.28), fill=255)
    elif t == "tears":
        for ex, ey in ((ex1, ey1), (ex2, ey2)):
            d.ellipse((ex - ed * 0.35, ey - ed * 0.2, ex + ed * 0.35, ey + ed * 0.95), fill=255)
    elif t == "gloom":
        d.ellipse((x1, y1 - hh * 0.05, x2, (ey1 + ey2) / 2 + hh * 0.1), fill=255)
    elif t == "shock":
        for ex, ey in ((ex1, ey1), (ex2, ey2)):
            d.ellipse((ex - ed * 0.38, ey - ed * 0.3, ex + ed * 0.38, ey + ed * 0.3), fill=255)
    return m


def _square_box(m, W, H, pad):
    bb = m.getbbox()
    if not bb:
        return None
    x1, y1, x2, y2 = bb
    side = int(max(x2 - x1, y2 - y1) + 2 * pad)
    side = min(side, max(W, H))
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    bx = int(max(0, min(W - side, cx - side / 2))) if side <= W else 0
    by = int(max(0, min(H - side, cy - side / 2))) if side <= H else 0
    return bx, by, min(W, bx + side), min(H, by + side)


def verify(before, after, what):
    """Qwen compares the crop before/after an effect was painted. -> (score, ok, problem)"""
    from . import artcheck, llm
    reply = llm.chat([{"role": "user", "content": [
        {"type": "text", "text": VERIFY_PROMPT.format(what=what)},
        {"type": "image_url", "image_url": {"url": artcheck._url(before, 640)}},
        {"type": "image_url", "image_url": {"url": artcheck._url(after, 640)}}]}],
        temperature=0.1, max_tokens=300, think=False)
    data = llm.extract_json(reply)
    try:
        score = float(data.get("score", 0))
    except (TypeError, ValueError):
        score = 0.0
    return score, bool(data.get("ok")) and score >= 6, str(data.get("problem") or "")


def paint(name, img, e, hd, characters, log=print, tries=3, check=True):
    """Paint one effect into img (RGBA) with the image model. -> (new image, score or None)"""
    import random
    from PIL import Image, ImageFilter
    from . import art, style as gstyle
    mid = art.model_id(name)
    m = art.MODELS[mid]
    W, H = img.size
    mask = effect_mask(e, hd, W, H)
    if not mask.getbbox():
        return img, None
    hw = (hd["head"][2] - hd["head"][0]) * W
    box = _square_box(mask, W, H, pad=max(24, hw * 0.45))
    rgb = Image.new("RGB", img.size, (255, 255, 255))
    rgb.paste(img.convert("RGB"), (0, 0), img.getchannel("A"))
    crop, mcrop = rgb.crop(box), mask.crop(box)
    side = 1024
    crop_big = crop.resize((side, side), Image.LANCZOS)
    m_big = mcrop.resize((side, side), Image.LANCZOS).filter(ImageFilter.GaussianBlur(6))
    who = [str(e["who"])] if e.get("who") and not str(e["who"]).isdigit() else (characters or [])
    prefix = gstyle.prompt_prefix(name, mid, who[:1] if who else None)
    prompt = ", ".join(x for x in (prefix, art.build_prompt(PAINT_TAGS[e["type"]], "none", mid)) if x)
    neg = m["negative"] + ", text, speech bubble, english text, letters, deformed face, extra eyes"
    base = art._load("txt", mid)
    art._set_ip_adapter(base, False)
    lora_file, lora_scale = gstyle.lora_for(name, mid)
    from . import charlora
    art._set_loras(base, "none", lora_file, lora_scale, imported=charlora.for_characters(name, who[:1]))
    pipe = art._use(art._load("inpaint", mid))
    strength = float(e.get("strength") or STRENGTH.get(e["type"], 0.85))
    feather = mcrop.filter(ImageFilter.GaussianBlur(max(2, (box[2] - box[0]) / 80)))
    best = None
    seed0 = random.randint(0, 2**31 - 2)
    for a in range(max(1, int(tries))):
        import torch
        g = torch.Generator("cuda").manual_seed(seed0 + a)
        out = pipe(prompt=prompt, negative_prompt=neg, image=crop_big, mask_image=m_big, strength=strength,
                   num_inference_steps=int(m["steps"]), guidance_scale=float(m["cfg"]), width=side, height=side,
                   generator=g).images[0]
        back = out.convert("RGB").resize(crop.size, Image.LANCZOS)
        merged = crop.copy()
        merged.paste(back, (0, 0), feather)
        score, ok, problem = (None, True, "")
        if check:
            try:
                score, ok, problem = verify(crop, merged, LABELS[e["type"]] + (f" on {who[0]}" if who else ""))
            except Exception as ex:  # noqa: BLE001
                log(f"    (couldn't check: {ex})")
                check = False
        if best is None or (score or 0) > (best[1] or 0):
            best = (merged, score)
        log(f"  {LABELS[e['type']]}: try {a + 1}" + (f" {score:g}/10" if score is not None else "") +
            (f" - {problem}" if problem and not ok else ""))
        if ok:
            break
    merged, score = best
    res = img.copy()
    res_rgb = Image.new("RGBA", crop.size)
    res_rgb.paste(merged.convert("RGBA"))
    keep_a = img.getchannel("A").crop(box)
    full_a = Image.composite(Image.new("L", crop.size, 255), keep_a, feather)   # painted area becomes opaque
    res_rgb.putalpha(full_a)
    res.paste(res_rgb, box[:2])
    return res, score


def _transparent(img):
    a = img.getchannel("A")
    return sum(a.histogram()[:250]) > 0.05 * img.width * img.height


def apply(name, source_rel, effects, mode="auto", characters=None, log=print, strength=None, check=True):
    """Add effects to a project image (gallery "art/x.png" or a game image). -> new gallery file name.
    mode: painted (the image model paints each effect in the art style, checked by Qwen), overlay (crisp graphic),
    auto (painted when the image model is available)."""
    from PIL import Image
    from . import art
    effects = [e if isinstance(e, dict) else {"type": str(e)} for e in effects or []]
    effects = [dict(e) for e in effects if e.get("type") in KINDS]
    if not effects:
        raise ValueError("no known effects; use: " + ", ".join(KINDS))
    if strength:
        for e in effects:
            e.setdefault("strength", strength)
    p = projects.pdir(name)
    source_rel = source_rel.strip().lstrip("/")
    if not source_rel.startswith(("art/", "work/", "game/", "mod/")) and (p / "game" / source_rel.split("#")[0]).exists():
        source_rel = "game/" + source_rel             # a path inside the game folder
    raw = art.read_game_image(name, source_rel)
    img = Image.open(io.BytesIO(raw)).convert("RGBA")
    d = p / "art"
    d.mkdir(exist_ok=True)
    chars = characters or sorted({str(e["who"]) for e in effects if e.get("who") and not str(e["who"]).isdigit()})
    if mode in ("auto", "painted"):
        st = art.status()
        if not (st.get("available") and art.downloaded(art.model_id(name))):
            if mode == "painted":
                log("The image model isn't available, so effects are drawn as overlays instead.")
            mode = "overlay"
        else:
            mode = "painted"
    log("Finding the characters' heads ...")
    heads = locate(img, chars, log)
    log("  " + "; ".join(f"{h['who'] or 'head'} at {int(h['head'][0] * 100)}-{int(h['head'][2] * 100)}% across"
                         for h in heads[:4]))
    overlay, scores = [], {}
    if mode == "painted":
        clear_bg = _transparent(img)
        for e in effects:
            t = e["type"]
            if t in OVERLAY_ONLY or (clear_bg and t not in FACE_ONLY):
                overlay.append(e)          # text/lines, or symbols floating over a transparent background
                continue
            log(f"Painting {LABELS[t]} ...")
            img, sc = paint(name, img, e, pick_head(heads, e.get("who")), chars, log, check=check)
            scores[t] = sc
            if sc is not None and sc < 4 and t in SYMBOLS:
                log(f"  {LABELS[t]} didn't come out; drawing it as an overlay instead")
                overlay.append(e)
    else:
        overlay = [e for e in effects if e["type"] != "shock"]
        if len(overlay) < len(effects):
            log("  shocked eyes need painted mode (the image model); skipped")
    out, fx = render(img, overlay, heads, log) if overlay else (img, None)
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-fx"
    fn, k = f"{stem}.png", 1
    while (d / fn).exists():
        k += 1
        fn = f"{stem}{k}.png"
    out.save(d / fn)
    if fx is not None and fx.getbbox():
        fx.save(d / fn.replace(".png", "-layer.png"))
    (d / (fn + ".json")).write_text(json.dumps({"source": source_rel, "effects": effects, "effect_mode": mode,
                                                "scores": scores, "heads": heads}, ensure_ascii=False),
                                    encoding="utf-8")
    log(f"Effects added ({mode}): {', '.join(LABELS[e['type']] for e in effects)} -> art/{fn}")
    return fn
