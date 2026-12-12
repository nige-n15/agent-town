"""Paper-cut-out style kids, generated as pixel art.

Each session gets its own character, derived from its session id, so the same
agent always looks the same. Moods:

  busy     talks and bobs up and down
  idle     blinks and glances around
  waiting  waves for your attention, eyes wide
  ended    greyed out, eyes closed (asleep)

A sprite is W x H pixels; the terminal shows two pixel rows per text row
using the upper-half-block character, so it fills W columns x H/2 rows.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass
from functools import lru_cache

W, H = 24, 30
Color = tuple[int, int, int]
Grid = list[list["Color | None"]]

OUTLINE: Color = (24, 22, 30)
EYE_WHITE: Color = (250, 250, 250)
PUPIL: Color = (16, 16, 22)
MOUTH: Color = (110, 28, 36)

SKINS: list[Color] = [(255, 224, 189), (241, 194, 150), (224, 172, 105), (198, 134, 66), (150, 96, 52), (255, 210, 160)]
CLOTH: list[Color] = [
    (220, 50, 47), (38, 120, 210), (120, 160, 20), (42, 161, 152), (211, 54, 130), (108, 113, 196),
    (190, 145, 10), (220, 100, 30), (80, 170, 90), (125, 85, 55), (70, 95, 120), (240, 200, 40),
    (150, 60, 160), (64, 64, 76), (235, 125, 160), (0, 160, 205),
]
PANTS: list[Color] = [(42, 52, 86), (70, 70, 74), (96, 64, 42), (34, 34, 40), (72, 92, 60), (112, 44, 46)]
HAIRS: list[Color] = [(44, 28, 16), (96, 60, 30), (170, 106, 44), (232, 200, 100), (24, 24, 26), (186, 66, 32)]
STYLES = ("beanie", "cap", "hood", "spiky", "bowl", "bucket", "headband", "tuft")


@dataclass(frozen=True)
class Look:
    seed: int
    style: str
    skin: Color
    hat: Color
    hat2: Color
    hair: Color
    jacket: Color
    jacket2: Color
    pants: Color
    mittens: Color
    shoes: Color


def _shade(c: Color, f: float) -> Color:
    return (max(0, min(255, int(c[0] * f))), max(0, min(255, int(c[1] * f))), max(0, min(255, int(c[2] * f))))


def _near(c: Color, ref: Color, tol: int = 70) -> bool:
    return sum(abs(a - b) for a, b in zip(c, ref)) < tol


def look_for(key: str) -> Look:
    rng = random.Random(int(hashlib.sha1(key.encode()).hexdigest(), 16))
    style = rng.choice(STYLES)
    jacket = rng.choice(CLOTH)
    hat = rng.choice([c for c in CLOTH if c != jacket])
    hat2 = rng.choice([c for c in CLOTH if c not in (hat, jacket)])
    # Keep clear of the famous combos: these are our own kids.
    if style == "beanie" and _near(hat, (38, 120, 210), 120) and _near(hat2, (220, 50, 47), 120):
        hat2 = (240, 200, 40)
    if style == "hood" and _near(hat, (220, 100, 30), 140):
        hat = (108, 113, 196)
    if style == "beanie" and _near(hat, (0, 160, 205), 120) and _near(hat2, (240, 200, 40), 120):
        hat2 = (211, 54, 130)
    return Look(
        seed=rng.randrange(1 << 16),
        style=style,
        skin=rng.choice(SKINS),
        hat=hat,
        hat2=hat2,
        hair=rng.choice(HAIRS),
        jacket=jacket,
        jacket2=_shade(jacket, 0.72),
        pants=rng.choice(PANTS),
        mittens=rng.choice([hat2, hat, (240, 240, 240), (60, 60, 70)]),
        shoes=rng.choice([(28, 28, 30), (28, 28, 30), (70, 46, 30)]),
    )


# --------------------------------------------------------------------------- drawing helpers


def _inside(x: int, y: int, cx: float, cy: float, rx: float, ry: float) -> bool:
    return ((x + 0.5 - cx) / rx) ** 2 + ((y + 0.5 - cy) / ry) ** 2 <= 1.0


def _ellipse(g: Grid, cx, cy, rx, ry, c, ymin=-99, ymax=99) -> set[tuple[int, int]]:
    pts = set()
    for y in range(max(0, int(cy - ry) - 1), min(H, int(cy + ry) + 2)):
        if not ymin <= y <= ymax:
            continue
        for x in range(max(0, int(cx - rx) - 1), min(W, int(cx + rx) + 2)):
            if _inside(x, y, cx, cy, rx, ry):
                g[y][x] = c
                pts.add((x, y))
    return pts


def _rect(g: Grid, x0, y0, x1, y1, c) -> None:
    for y in range(max(0, y0), min(H, y1 + 1)):
        for x in range(max(0, x0), min(W, x1 + 1)):
            g[y][x] = c


def _put(g: Grid, x, y, c) -> None:
    if 0 <= x < W and 0 <= y < H:
        g[y][x] = c


def _outline(g: Grid) -> None:
    edge = []
    for y in range(H):
        for x in range(W):
            if g[y][x] is None:
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < W and 0 <= ny < H and g[ny][nx] is not None and g[ny][nx] != OUTLINE:
                        edge.append((x, y))
                        break
    for x, y in edge:
        g[y][x] = OUTLINE


def _grey(c: Color) -> Color:
    v = 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    r, gg, b = (0.35 * c[0] + 0.65 * v, 0.35 * c[1] + 0.65 * v, 0.35 * c[2] + 0.65 * v + 12)
    return (int(r * 0.62), int(gg * 0.62), int(min(255, b * 0.66)))


# --------------------------------------------------------------------------- the kid


def _hat(g: Grid, lk: Look, head: set, cx: float, cy: float, rx: float, ry: float, oy: int) -> None:
    s = lk.style
    top = int(cy - ry)
    if s == "beanie":
        for (x, y) in head:
            if y <= cy - 2.6:
                g[y][x] = lk.hat
        for x in range(W):
            for y in (int(cy - 3.2), int(cy - 2.2)):
                if (x, y) in head or (x - 1, y) in head or (x + 1, y) in head:
                    _put(g, x, y, _shade(lk.hat, 0.7))
        _ellipse(g, cx, top - 0.6, 2.1, 1.9, lk.hat2)
    elif s == "cap":
        for (x, y) in head:
            if y <= cy - 3.0:
                g[y][x] = lk.hat
        by = int(cy - 3.0)
        for x in range(int(cx) - 1, W - 1):
            _put(g, x, by, _shade(lk.hat, 0.65))
        _put(g, int(cx), top, lk.hat2)
    elif s == "spiky":
        for (x, y) in head:
            if y <= cy - 3.6 or (y <= cy - 2.0 and (x < cx - 7 or x > cx + 6)):
                g[y][x] = lk.hair
        for sx, h in ((7, 3), (10, 4), (13, 4), (16, 3)):
            for d in range(h):
                half = (h - 1 - d) * 0.75
                for xx in range(round(sx - half - 0.5), round(sx + half - 0.5) + 1):
                    if (xx, top + 1) in head or d > 0:
                        _put(g, xx, top + 1 - d, lk.hair)
    elif s == "bowl":
        for (x, y) in head:
            if y <= cy - 3.0 or (y <= cy + 0.5 and (x <= cx - 8 or x >= cx + 7)):
                g[y][x] = lk.hair
    elif s == "bucket":
        for (x, y) in head:
            if y <= cy - 3.5:
                g[y][x] = lk.hat
        _rect(g, int(cx) - 7, top - 2, int(cx) + 6, top, lk.hat)
        _rect(g, 1, int(cy - 3.4), W - 2, int(cy - 3.4), _shade(lk.hat, 0.68))
    elif s == "headband":
        for (x, y) in head:
            if y <= cy - 3.6:
                g[y][x] = lk.hair
        for (x, y) in head:
            if int(cy - 3.6) < y <= int(cy - 2.4):
                g[y][x] = lk.hat2
        _put(g, int(cx) - 2, top - 1, lk.hair)
        _put(g, int(cx) + 1, top - 1, lk.hair)
    elif s == "tuft":
        for x in range(int(cx) - 2, int(cx) + 2):
            _put(g, x, top - 1, lk.hair)
        _put(g, int(cx) - 1, top - 2, lk.hair)
        _put(g, int(cx) + 1, top - 2, lk.hair)
        for (x, y) in head:
            if y == top and abs(x + 0.5 - cx) < 4:
                g[y][x] = lk.hair


@lru_cache(maxsize=4096)
def _render(lk: Look, oy: int, talk: bool, eyes: str, look_dx: int, wave: bool, grey: bool) -> tuple:
    g: Grid = [[None] * W for _ in range(H)]

    # Feet and legs
    for fx in (8.0, 16.0):
        _ellipse(g, fx, 27.6 + oy, 3.3, 1.5, lk.shoes)
    _rect(g, 6, 24 + oy, 17, 24 + oy, lk.pants)
    _rect(g, 6, 25 + oy, 10, 25 + oy, lk.pants)
    _rect(g, 13, 25 + oy, 17, 25 + oy, lk.pants)

    # Jacket: a little trapezoid
    for i, y in enumerate(range(18 + oy, 24 + oy)):
        hw = 6.6 + i * 0.45
        _rect(g, round(12 - hw), y, round(12 + hw) - 1, y, lk.jacket)
    _rect(g, 5, 18 + oy, 18, 18 + oy, lk.jacket2)
    for y in range(20 + oy, 24 + oy):
        _put(g, 12, y, lk.jacket2)
    _put(g, 11, 21 + oy, OUTLINE)
    _put(g, 11, 23 + oy, OUTLINE)

    # Mittens (one waving when it wants attention)
    _ellipse(g, 3.6, 21.6 + oy, 1.9, 1.7, lk.mittens)
    if not wave:
        _ellipse(g, 20.4, 21.6 + oy, 1.9, 1.7, lk.mittens)

    # Head: a big wide oval
    cx, cy, rx, ry = 12.0, 11.6 + oy, 9.7, 8.0
    if lk.style == "hood":
        _ellipse(g, cx, cy - 0.2, rx + 1.3, ry + 1.2, lk.hat)
        face = _ellipse(g, cx, cy + 1.4, rx - 2.6, ry - 2.3, lk.skin)
        for (x, y) in face:
            if (x, y - 1) not in face or (x - 1, y) not in face or (x + 1, y) not in face:
                g[y][x] = _shade(lk.hat, 0.62)
        head = face
    else:
        head = _ellipse(g, cx, cy, rx, ry, lk.skin)
        for (x, y) in head:
            if y > cy + 2 and (x, y + 1) not in head:
                g[y][x] = OUTLINE  # chin line over the jacket
        _hat(g, lk, head, cx, cy, rx, ry, oy)

    if wave:  # arm up beside the face, in front of the head
        sleeve = _shade(lk.jacket, 0.9)
        _rect(g, 18, 17 + oy, 19, 19 + oy, sleeve)
        _rect(g, 19, 14 + oy, 20, 16 + oy, sleeve)
        _ellipse(g, 20.8, 12.4 + oy, 2.1, 1.9, lk.mittens)
        for y in range(10 + oy, 20 + oy):
            for x in range(17, W):
                if g[y][x] in (lk.mittens, sleeve):
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        nx, ny = x + dx, y + dy
                        if 0 <= nx < W and 0 <= ny < H and g[ny][nx] not in (lk.mittens, sleeve, None, OUTLINE):
                            g[ny][nx] = OUTLINE

    # Eyes: two big white ovals that touch in the middle
    ey = cy + 0.8
    erx, ery = (2.4, 3.2) if eyes == "wide" else (2.3, 2.7)
    if eyes in ("closed", "blink"):
        for x in range(7, 17):
            if x not in (11, 12) or eyes == "blink":
                _put(g, x, int(ey), OUTLINE)
    else:
        _ellipse(g, 9.5, ey, erx, ery, EYE_WHITE)
        _ellipse(g, 14.5, ey, erx, ery, EYE_WHITE)
        py = int(ey)
        for px in (10 + look_dx, 13 + look_dx):
            _put(g, px, py, PUPIL)

    # Mouth
    my = int(cy) + 5
    if talk:
        _rect(g, 11, my, 13, my + 1, MOUTH)
        _put(g, 12, my + 1, (220, 110, 120))
    elif eyes == "wide":
        _rect(g, 11, my, 12, my + 1, MOUTH)
    elif eyes == "closed":
        _rect(g, 11, my, 12, my, OUTLINE)
    else:
        _put(g, 10, my, OUTLINE)
        _rect(g, 11, my + 1, 12, my + 1, OUTLINE)
        _put(g, 13, my, OUTLINE)

    _outline(g)
    if grey:
        g = [[_grey(c) if c else None for c in row] for row in g]
    return tuple(tuple(row) for row in g)


def frame(lk: Look, mood: str, tick: int, poked: bool = False):
    """Return the sprite (H rows of W colours or None) for this mood and animation tick."""
    t = tick + lk.seed
    oy, talk, eyes, look_dx, wave, grey = 0, False, "open", 0, False, False
    if mood == "busy":
        oy = -1 if (t // 2) % 2 else 0
        talk = t % 2 == 0
        look_dx = (0, 0, 1, 0, 0, -1)[(t // 7) % 6]
    elif mood == "waiting":
        wave = (t // 2) % 2 == 0
        oy = -1 if wave else 0
        eyes = "wide"
    elif mood == "ended":
        eyes, grey = "closed", True
    else:  # idle
        eyes = "blink" if t % 23 == 0 else "open"
        look_dx = (0, 0, -1, 0, 0, 1, 0)[(t // 9) % 7]
    if poked:
        oy -= 1
        eyes = "wide" if mood != "ended" else eyes
    return _render(lk, oy, talk, eyes, look_dx, wave, grey)
