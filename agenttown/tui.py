"""Full-screen terminal UI: a snowy street of agents you can click.

Pure ANSI: 24-bit colour, half-block pixels (two pixel rows per text row) and
SGR mouse reporting. No dependencies beyond the Python standard library.
sexymod pictures are drawn as real images in terminals that speak the kitty graphics
protocol (Warp, kitty, Ghostty, WezTerm), and as half-block pixels everywhere else.
"""
from __future__ import annotations

import base64
import fcntl
import math
import os
import random
import re
import select
import shutil
import signal
import struct
import sys
import termios
import threading
import time
import tty
from dataclasses import dataclass

from . import sexymod, sprites
from .opener import Opener
from .sessions import Session, SessionStore, demo_sessions

Color = tuple[int, int, int]
HALF = "▀"  # upper half block: fg paints the top pixel, bg the bottom one

# A card is: speech bubble, tail, the sprite (or picture), ground, name, status, kerb.
# Its size follows the sprite: 26 x 21 for the kids, bigger for sexymod pictures (App._layout).
SPRITE_TOP = 2
TOP_BAR, BOTTOM_BAR = 1, 1

SKY_TOP: Color = (9, 14, 34)
SKY_BOTTOM: Color = (36, 56, 96)
SNOW: Color = (232, 238, 246)
SNOW_2: Color = (214, 223, 236)
SNOW_EDGE: Color = (170, 184, 206)
SHADOW: Color = (196, 206, 224)
INK: Color = (30, 32, 44)
INK_SOFT: Color = (96, 104, 124)
BAR_BG: Color = (16, 20, 34)
BAR_FG: Color = (210, 216, 230)
BUBBLE: Color = (250, 250, 250)
SELECT: Color = (255, 206, 84)
TREE: Color = (30, 86, 62)
TREE_2: Color = (22, 66, 48)
TRUNK: Color = (92, 60, 40)
PAPER: Color = (250, 250, 250)
HEART: Color = (255, 70, 110)
HEART_ART = (".#.#.", "#####", "#####", ".###.", "..#..")
HEART_PIX = tuple((x, y) for y, line in enumerate(HEART_ART) for x, ch in enumerate(line) if ch == "#")
HEART_EDGE = tuple(sorted({
    (x + dx, y + dy) for x, y in HEART_PIX for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
} - set(HEART_PIX)))

STATUS = {
    "busy": ((255, 186, 40), "working"),
    "waiting": ((255, 88, 88), "needs you"),
    "idle": ((90, 206, 126), "idle"),
    "ended": ((150, 152, 170), "asleep"),
}

ENTER = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1003h\x1b[?1006h\x1b[2J"
LEAVE = "\x1b[?1006l\x1b[?1003l\x1b[?1000l\x1b[0m\x1b[?25h\x1b[?1049l"
MOUSE_RE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI_RE = re.compile(rb"\x1b[\[O]([0-9;?]*)([A-Za-z~])")
APC_RE = re.compile(rb"\x1b_[^\x1b]*\x1b\\")  # the terminal's answers to image commands
GFX_QUERY = b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c"  # can you show images? then: who are you?
GFX_CLEAR = "\x1b_Ga=d,d=A,q=2\x1b\\"  # delete every image we put up


def _lerp(a: Color, b: Color, t: float) -> Color:
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def _ago(ts: float) -> str:
    if not ts:
        return ""
    d = max(0, time.time() - ts)
    if d < 60:
        return "now"
    if d < 3600:
        return f"{int(d // 60)}m"
    if d < 86400:
        return f"{int(d // 3600)}h"
    return f"{int(d // 86400)}d"


def _upload(img: int, png: bytes) -> str:
    """Kitty graphics: send a PNG to the terminal as image number img, in 4 KB pieces."""
    data = base64.standard_b64encode(png).decode()
    parts = [data[i:i + 4096] for i in range(0, len(data), 4096)] or [""]
    out = []
    for n, part in enumerate(parts):
        more = int(n < len(parts) - 1)
        head = f"a=t,f=100,i={img},q=2,m={more}" if n == 0 else f"m={more}"
        out.append(f"\x1b_G{head};{part}\x1b\\")
    return "".join(out)


def _fit(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


TREE_ART = [
    "....*....",
    "...*#*...",
    "..*###*..",
    "...###...",
    "..*####..",
    ".*#####*.",
    "..#####..",
    ".*######.",
    "*#######*",
    ".#######.",
    "####T####",
    "....T....",
    "....T....",
]


# --------------------------------------------------------------------------- frame buffer


class Frame:
    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.px: list[list[Color]] = [[SKY_TOP] * cols for _ in range(rows * 2)]
        self.txt: list[list[tuple | None]] = [[None] * cols for _ in range(rows)]

    def pixel(self, x: int, y: int, c: Color) -> None:
        if 0 <= x < self.cols and 0 <= y < len(self.px):
            self.px[y][x] = c

    def band(self, row: int, c_top: Color, c_bottom: Color | None = None) -> None:
        if 0 <= row < self.rows:
            self.px[2 * row] = [c_top] * self.cols
            self.px[2 * row + 1] = [c_bottom or c_top] * self.cols

    def text(self, x: int, row: int, s: str, fg: Color, bg: Color | None = None, bold=False, under=False) -> None:
        if not 0 <= row < self.rows:
            return
        line = self.txt[row]
        for i, ch in enumerate(s):
            if 0 <= x + i < self.cols:
                line[x + i] = (ch, fg, bg, bold, under)

    def lines(self) -> list[str]:
        out = []
        for y in range(self.rows):
            top, bot, trow = self.px[2 * y], self.px[2 * y + 1], self.txt[y]
            parts: list[str] = []
            cur = None
            for x in range(self.cols):
                t = trow[x]
                if t is not None:
                    ch, fg, bg, bold, under = t
                    style = (fg, bg or top[x], bold, under)
                elif top[x] == bot[x]:
                    ch, style = " ", (None, top[x], False, False)
                else:
                    ch, style = HALF, (top[x], bot[x], False, False)
                if cur is None or style != cur and not (
                    style[0] is None and style[1] == cur[1] and not cur[2] and not cur[3]
                ):
                    fg, bg, bold, under = style
                    sgr = "\x1b[0"
                    if bold:
                        sgr += ";1"
                    if under:
                        sgr += ";4"
                    if fg is not None:
                        sgr += ";38;2;%d;%d;%d" % fg
                    sgr += ";48;2;%d;%d;%dm" % bg
                    parts.append(sgr)
                    cur = style
                parts.append(ch)
            parts.append("\x1b[0m")
            out.append("".join(parts))
        return out


@dataclass
class Card:
    session: Session
    x: int
    y: int


# --------------------------------------------------------------------------- app


class App:
    def __init__(self, store: SessionStore | None, opener: Opener, fps: float = 6.0,
                 show_ended: bool = True, demo: bool = False, refresh: float = 2.0,
                 pictures: bool = False, portrait: str = sexymod.DEFAULT_SIZE):
        self.store, self.opener, self.fps = store, opener, fps
        self.show_ended, self.demo, self.refresh_every = show_ended, demo, refresh
        self.sessions: list[Session] = demo_sessions() if demo else []
        self.lock = threading.Lock()
        self.running = True
        self.tick = 0
        self.selected: str | None = None
        self.hover: str | None = None
        self.scroll = 0
        self.cards: list[Card] = []
        self.message, self.message_until = "", 0.0
        self.poked: dict[str, float] = {}
        self.flakes: list[list[float]] = []
        self.size = (0, 0)
        self.prev: list[str] = []
        self.wake_r, self.wake_w = os.pipe()
        self.loaded = demo
        # sexymod: pictures instead of kids
        self.gallery = sexymod.Gallery(on_ready=self._wake)
        self.portrait_size = portrait if portrait in sexymod.SIZES else sexymod.DEFAULT_SIZE
        self.assigned: dict = {}
        # real images (kitty graphics): set up in run() if the terminal can show them
        self.gfx = False
        self.cell: tuple[int, int] = (16, 32)  # screen pixels per text cell
        self.cell_known = False
        self.images: dict[tuple, int] = {}  # (Photo, mood) -> image id in the terminal
        self.uploads: list[str] = []
        self.placed: dict[int, tuple] = {}  # placement id -> where it is, as last sent
        self.wanted: dict[int, tuple] = {}  # placement id -> where it should be, this frame
        self.place_ids: dict[str, int] = {}  # session id -> placement id
        self.pictures = False
        if pictures:
            if sexymod.have_pillow():
                self.pictures = True
            else:
                self.flash(sexymod.PILLOW_HINT, 12)
        self._layout()

    def _layout(self) -> None:
        w, h = sexymod.SIZES[self.portrait_size] if self.pictures else (sprites.W, sprites.H)
        self.sprite_w, self.sprite_h = w, h
        self.card_w = w + 2
        self.ground = SPRITE_TOP + h // 2
        self.name_row, self.status_row = self.ground + 1, self.ground + 2
        self.card_h = self.ground + 4  # + name, status, kerb
        self.prev = []
        self.gfx_reset = True

    def toggle_pictures(self) -> None:
        if not self.pictures:
            if not sexymod.have_pillow():
                self.flash(sexymod.PILLOW_HINT, 10)
                return
            if not self.gallery.refresh(force=True):
                self.flash(f"sexymod: no pictures yet. Put some in {self.gallery.folder} "
                           "(or: agent-town sexymod add FILE...)", 12)
                return
        self.pictures = not self.pictures
        self._layout()
        self.flash("sexymod on  (i: next picture · +/-: size · m: kids)" if self.pictures else "the kids are back", 4)

    def resize_portraits(self, step: int) -> None:
        if not self.pictures:
            return
        names = list(sexymod.SIZES)
        i = max(0, min(len(names) - 1, names.index(self.portrait_size) + step))
        if names[i] != self.portrait_size:
            self.portrait_size = names[i]
            self._layout()
            try:
                sexymod.save_config(portrait=self.portrait_size)
            except OSError:
                pass
        self.flash(f"picture size {self.portrait_size}", 2)

    def next_picture(self, step: int = 1) -> None:
        s = self.selected_session()
        if not self.pictures or s is None:
            self.flash("select an agent with sexymod on (m) to change its picture", 4)
            return
        pic = self.gallery.cycle(s.session_id, self.assigned.get(s.session_id), step)
        if pic:
            self.assigned[s.session_id] = pic
            self.flash(f"{s.label} → {pic.name}", 4)

    # -- data
    def _refresher(self) -> None:
        while self.running:
            try:
                found = self.store.scan()
                with self.lock:
                    self.sessions = found
                    self.loaded = True
                self._wake()
            except Exception as e:  # keep the street alive whatever happens
                self.flash(f"scan failed: {e}")
            for _ in range(int(self.refresh_every * 10)):
                if not self.running:
                    return
                time.sleep(0.1)

    def visible(self) -> list[Session]:
        with self.lock:
            items = list(self.sessions)
        return items if self.show_ended else [s for s in items if s.status != "ended"]

    def flash(self, msg: str, secs: float = 6.0) -> None:
        self.message, self.message_until = msg, time.time() + secs
        self._wake()

    def _wake(self) -> None:
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    # -- actions
    def activate(self, s: Session, secondary: bool = False) -> None:
        self.selected = s.session_id
        self.poked[s.session_id] = time.time()
        self.flash(f"Calling {s.label}…", 3)

        def work():
            try:
                msg = self.opener.secondary(s) if secondary else self.opener.primary(s)
            except Exception as e:
                msg = f"Couldn't open '{s.label}': {e}"
            self.flash(msg)

        threading.Thread(target=work, daemon=True).start()

    def card_at(self, col: int, row: int) -> Session | None:
        for c in self.cards:
            if c.x <= col < c.x + self.card_w and c.y <= row < c.y + self.card_h - 1:
                return c.session
        return None

    def move(self, dx: int, dy: int) -> None:
        vis = self.visible()
        if not vis:
            return
        ids = [s.session_id for s in vis]
        i = ids.index(self.selected) if self.selected in ids else -1
        per_row = max(1, (self.size[0] - 2) // self.card_w)
        i = 0 if i < 0 else max(0, min(len(ids) - 1, i + dx + dy * per_row))
        self.selected = ids[i]
        for c in self.cards:  # keep the selection on screen
            if c.session.session_id == self.selected:
                view_h = self.size[1] - TOP_BAR - BOTTOM_BAR
                if c.y < TOP_BAR:
                    self.scroll -= TOP_BAR - c.y
                elif c.y + self.card_h > TOP_BAR + view_h:
                    self.scroll += c.y + self.card_h - TOP_BAR - view_h

    def selected_session(self) -> Session | None:
        for s in self.visible():
            if s.session_id == self.selected:
                return s
        return None

    # -- input
    def handle_input(self, buf: bytes) -> bytes:
        i = 0
        while i < len(buf):
            if buf[i] == 0x1B:
                if buf[i + 1:i + 2] == b"_":  # a terminal's answer to an image command
                    m = APC_RE.match(buf, i)
                    if m:
                        i = m.end()
                        continue
                    if len(buf) - i < 256:
                        return buf[i:]  # wait for the rest
                m = MOUSE_RE.match(buf, i)
                if m:
                    self.on_mouse(int(m[1]), int(m[2]) - 1, int(m[3]) - 1, m[4] == b"M")
                    i = m.end()
                    continue
                m = CSI_RE.match(buf, i)
                if m:
                    self.on_key({b"A": "up", b"B": "down", b"C": "right", b"D": "left"}.get(m[2], ""))
                    i = m.end()
                    continue
                if len(buf) - i < 12 and (buf[i + 1:i + 2] in (b"[", b"O") or i + 1 == len(buf)):
                    return buf[i:]  # incomplete escape sequence: wait for the rest
                i += 1
                continue
            ch = chr(buf[i])
            i += 1
            self.on_key({"\r": "enter", "\n": "enter", " ": "enter", "\x03": "quit", "\t": "right"}.get(ch, ch))
        return b""

    def on_key(self, key: str) -> None:
        if key in ("q", "Q", "quit"):
            self.running = False
        elif key in ("left", "h"):
            self.move(-1, 0)
        elif key in ("right", "l"):
            self.move(1, 0)
        elif key in ("up", "k"):
            self.move(0, -1)
        elif key in ("down", "j"):
            self.move(0, 1)
        elif key == "enter":
            s = self.selected_session()
            if s:
                self.activate(s)
            else:
                self.move(0, 0)
        elif key == "r":
            s = self.selected_session()
            if s:
                self.activate(s, secondary=True)
        elif key == "e":
            self.show_ended = not self.show_ended
            self.flash("showing sleeping agents" if self.show_ended else "hiding sleeping agents", 2)
        elif key == "m":
            self.toggle_pictures()
        elif key in ("i", "I"):
            self.next_picture(1 if key == "i" else -1)
        elif key == "s":
            if self.pictures:
                self.gallery.shuffle(s.session_id for s in self.visible())
                self.flash("shuffled the pictures", 2)
        elif key in ("+", "="):
            self.resize_portraits(1)
        elif key in ("-", "_"):
            self.resize_portraits(-1)
        elif key == "?":
            self.flash("click / Enter: jump to agent   right-click / r: resume ended in new tab   "
                       "arrows/hjkl: select   e: toggle asleep   m: sexymod pictures   "
                       "i/I: next/previous picture   s: shuffle pictures   +/-: picture size   q: quit", 12)

    def on_mouse(self, b: int, col: int, row: int, press: bool) -> None:
        if b & 64:  # wheel
            self.scroll += 3 if b & 1 else -3
            return
        target = self.card_at(col, row)
        if b & 32:  # motion
            self.hover = target.session_id if target else None
            return
        if not press or target is None:
            return
        button = b & 3
        if button == 0:
            self.activate(target)
        elif button == 2:
            self.activate(target, secondary=True)

    # -- drawing
    def _sky(self, f: Frame, free_right: int, free_top: int) -> None:
        n = len(f.px)
        for y in range(n):
            f.px[y] = [_lerp(SKY_TOP, SKY_BOTTOM, y / max(1, n - 1))] * f.cols
        if free_right >= 12 or free_top >= 6:  # a moon, where it won't sit behind anyone
            mx, my = f.cols - 9, 7
            for y in range(my - 4, my + 5):
                for x in range(mx - 4, mx + 5):
                    d = (x - mx) ** 2 + (y - my) ** 2
                    if d <= 13:
                        f.pixel(x, y, (238, 232, 196) if (x - mx + 1) ** 2 + (y - my + 1) ** 2 > 3 else (250, 246, 220))
        cols, h = f.cols, len(f.px)
        want = max(12, cols * h // 70)
        if len(self.flakes) != want:
            rnd = random.Random(7)
            self.flakes = [[rnd.uniform(0, cols), rnd.uniform(0, h), rnd.uniform(0.25, 0.9), rnd.uniform(0, 6.3)]
                           for _ in range(want)]
        for fl in self.flakes:
            x = int(fl[0] + math.sin(fl[3] + fl[1] / 6) * 1.2) % cols
            f.pixel(x, int(fl[1]) % h, (236, 240, 250) if fl[2] > 0.55 else (150, 166, 200))

    def _advance_snow(self) -> None:
        h = max(1, self.size[1] * 2)
        for fl in self.flakes:
            fl[1] += fl[2]
            if fl[1] >= h:
                fl[1] -= h
                fl[0] = random.uniform(0, max(1, self.size[0]))

    def _tree(self, f: Frame, x0: int, base_row: int) -> None:
        top = base_row * 2 - len(TREE_ART)
        for dy, line in enumerate(TREE_ART):
            for dx, ch in enumerate(line):
                c = {"#": TREE if (dx + dy) % 3 else TREE_2, "*": SNOW, "T": TRUNK}.get(ch)
                if c:
                    f.pixel(x0 + dx, top + dy, c)

    def _street(self, f: Frame, y0: int, margin: int, used: int) -> None:
        f.band(y0 + self.ground, SNOW, SNOW)
        f.band(y0 + self.name_row, SNOW, SNOW_2)
        f.band(y0 + self.status_row, SNOW_2, SNOW_2)
        f.band(y0 + self.status_row + 1, SNOW_EDGE, SKY_BOTTOM)
        if margin >= 11:
            self._tree(f, margin // 2 - 4, y0 + self.ground)
            self._tree(f, margin + used + (margin - 9) // 2, y0 + self.ground)

    def _card(self, f: Frame, c: Card) -> None:
        s, x0, y0 = c.session, c.x, c.y
        sid = s.session_id
        selected, hovered = sid == self.selected, sid == self.hover
        poked = time.time() - self.poked.get(sid, 0) < 0.8
        pic = self.assigned.get(sid) if self.pictures else None
        portrait = self.gallery.portrait(pic, self.portrait_size, self.cell if self.gfx else None) if pic else None
        w, h = (portrait.w, portrait.h) if portrait else (sprites.W, sprites.H)
        gy = (y0 + self.ground) * 2  # first pixel row of the ground
        sx, sy = x0 + (self.card_w - w) // 2, gy - h  # standing on it, centred in the card

        # shadow on the snow
        for x in range(sx + 4, sx + w - 4):
            f.pixel(x, gy, SELECT if selected else SHADOW)
        if selected:
            f.pixel(sx + 3, gy, SHADOW)
            f.pixel(sx + w - 4, gy, SHADOW)
        if isinstance(portrait, sexymod.Photo):
            self._photo(sid, portrait, s.status, sx, sy, selected, poked)
        elif portrait:
            self._portrait(f, portrait, s.status, sx, sy, selected, poked)
        else:
            spr = sprites.frame(sprites.look_for(sid), s.status, self.tick, poked)
            for py, row in enumerate(spr):
                for px, col in enumerate(row):
                    if col is not None:
                        f.pixel(sx + px, sy + py, col)

        # speech bubble
        bubble, bfg, bbg, bold = self._bubble(s, selected or hovered)
        if bubble:
            text = f" {_fit(bubble, self.card_w - 4)} "
            bx = x0 + max(0, (self.card_w - len(text)) // 2)
            f.text(bx, y0, text, bfg, bbg, bold)
            tail = x0 + self.card_w // 2
            f.pixel(tail - 1, (y0 + 1) * 2, bbg)
            f.pixel(tail, (y0 + 1) * 2, bbg)
            f.pixel(tail, (y0 + 1) * 2 + 1, bbg)

        # name + status on the snow
        name = _fit(s.label, self.card_w - 2)
        nx = x0 + (self.card_w - len(name)) // 2
        if selected:
            f.text(nx - 1, y0 + self.name_row, f" {name} ", (255, 255, 255), INK, bold=True)
        else:
            f.text(nx, y0 + self.name_row, name, INK, bold=True, under=hovered)
        color, word = STATUS[s.status]
        age = _ago(s.updated_at)
        info = f"{word} · {age} · {s.where}" if age else f"{word} · {s.where}"
        info = _fit(info, self.card_w - 4)
        ix = x0 + (self.card_w - len(info) - 2) // 2
        f.text(ix, y0 + self.status_row, "●", color)
        f.text(ix + 2, y0 + self.status_row, info, INK_SOFT)

    def _portrait(self, f: Frame, p: sexymod.Portrait, mood: str, sx: int, sy: int,
                  selected: bool, poked: bool) -> None:
        """A sexymod picture as a paper cut-out: bobs while working, flashes and beats a heart
        when it needs you, goes grey when the session has ended."""
        oy, edge, heart = self._look(mood, selected, poked)
        sy += oy
        for x, y in p.ink:
            f.pixel(sx + x, sy + y, sprites.OUTLINE)
        for x, y in p.paper:
            f.pixel(sx + x, sy + y, edge)
        for y, row in enumerate(p.grey if mood == "ended" else p.color):
            for x, c in enumerate(row):
                if c is not None:
                    f.pixel(sx + x, sy + y, c)
        if heart:
            hx, hy = sx + p.w - 8, sy + 1
            for x, y in HEART_EDGE:
                f.pixel(hx + x, hy + y, PAPER)
            for x, y in HEART_PIX:
                f.pixel(hx + x, hy + y, HEART)

    def _look(self, mood: str, selected: bool, poked: bool) -> tuple[int, Color, bool]:
        """How a picture looks this frame: (lift in pixels, paper edge colour, heart or not)."""
        flash = (self.tick // 2) % 2 == 0
        oy = 0
        if mood == "busy":
            oy = 0 if flash else -1
        elif mood == "waiting":
            oy = -1 if flash else 0
        if poked:
            oy -= 1
        if mood == "waiting":
            edge = HEART if flash else PAPER
        elif selected:
            edge = SELECT
        elif mood == "ended":
            edge = (150, 152, 170)
        else:
            edge = PAPER
        heart = (mood == "waiting" and flash) or (selected and mood not in ("waiting", "ended"))
        return oy, edge, heart

    def _photo(self, sid: str, p: sexymod.Photo, mood: str, sx: int, sy: int,
               selected: bool, poked: bool) -> None:
        """A sexymod picture as a real image: the same looks as _portrait, sent to the terminal
        once per mood and then only moved about."""
        oy, edge, heart = self._look(mood, selected, poked)
        top = sy + oy  # in half-rows
        if self.cell_known:  # lift by half a row with a pixel offset inside the cell
            px = top * self.cell[1] // 2
            row, dy = divmod(px, self.cell[1])
        else:
            row, dy = top // 2, 0
        rows = (p.h + 1) // 2
        if row < TOP_BAR or row + rows + (1 if dy else 0) > self.size[1] - BOTTOM_BAR:
            return  # partly scrolled off: leave it out rather than cover the bars
        mood_key = (p, edge, heart, mood == "ended")
        img = self.images.get(mood_key)
        if img is None:
            img = self.images[mood_key] = len(self.images) + 1
            png = sexymod.dress(p, edge, sprites.OUTLINE, HEART if heart else None, mood == "ended")
            self.uploads.append(_upload(img, png))
        pid = self.place_ids.setdefault(sid, len(self.place_ids) + 1)
        self.wanted[pid] = (img, sx, row, dy, p.w, rows)

    def _bubble(self, s: Session, focused: bool) -> tuple[str, Color, Color, bool]:
        if s.status == "waiting":
            on = (self.tick // 3) % 2 == 0
            text = s.waiting_for if (focused or not on) and s.waiting_for else "! needs your input"
            return text, (255, 255, 255), (220, 60, 60) if on else (170, 40, 46), True
        if s.status == "busy":
            dots = "." * (1 + self.tick % 3)
            act = s.activity if s.activity not in ("", "writing", "thinking") else (s.activity or "working")
            return (act if ":" in act else act + dots), INK, BUBBLE, False
        if s.status == "ended":
            z = ("z", "zZ", "zZz")[(self.tick // 4) % 3]
            return (s.last_prompt if focused else z), (150, 160, 186), (40, 52, 84), False
        if focused and s.last_prompt:
            return s.last_prompt, INK_SOFT, BUBBLE, False
        return "", INK, BUBBLE, False

    def _bars(self, f: Frame, vis: list[Session]) -> None:
        cols = f.cols
        f.text(0, 0, " " * cols, BAR_FG, BAR_BG)
        x = 1
        f.text(x, 0, "AGENT TOWN", (255, 214, 102), BAR_BG, bold=True)
        x += 12
        if self.pictures:
            f.text(x - 1, 0, "♥ sexymod", HEART, BAR_BG, bold=True)
            x += 11
        with self.lock:
            everyone = list(self.sessions)
        for key in ("waiting", "busy", "idle", "ended"):
            n = sum(1 for s in everyone if s.status == key)
            if not n:
                continue
            color, word = STATUS[key]
            label = f"● {n} {word}"
            f.text(x, 0, "●", color, BAR_BG)
            f.text(x + 2, 0, label[2:], BAR_FG, BAR_BG)
            x += len(label) + 3
        hint = ("click: jump · i: next picture · s: shuffle · +/-: size · m: kids · ?: help · q: quit " if self.pictures
                else "click: jump · right-click: resume · e: asleep · m: pictures · ?: help · q: quit ")
        if x + len(hint) < cols:
            f.text(cols - len(hint), 0, hint, (120, 128, 150), BAR_BG)

        row = f.rows - 1
        f.text(0, row, " " * cols, BAR_FG, BAR_BG)
        if time.time() < self.message_until:
            f.text(1, row, _fit(self.message, cols - 2), (255, 214, 102), BAR_BG)
            return
        focus = next((s for s in vis if s.session_id == (self.hover or self.selected)), None)
        if focus:
            cwd = focus.cwd.replace(os.path.expanduser("~"), "~", 1) if focus.cwd else "?"
            color, word = STATUS[focus.status]
            bits = [cwd, word]
            if focus.waiting_for and focus.status == "waiting":
                bits.append(focus.waiting_for)
            elif focus.activity and focus.status != "ended":
                bits.append(focus.activity)
            bits.append(f"{focus.where}{' pid ' + str(focus.pid) if focus.alive and focus.pid else ''}")
            bits.append(focus.session_id[:8])
            f.text(1, row, _fit("  ·  ".join(bits), cols - 2), BAR_FG, BAR_BG)
        elif vis:
            f.text(1, row, f"Hover {'anyone' if self.pictures else 'a kid'} for details · click to jump to its Warp tab · arrows + Enter work too",
                   (120, 128, 150), BAR_BG)

    def draw(self) -> None:
        cols, rows = shutil.get_terminal_size((100, 40))
        if (cols, rows) != self.size:
            self.size = (cols, rows)
            self.prev = []
            self.gfx_reset = True
            if self.gfx:
                self._measure_cells()
        self._flush(self.compose(cols, rows).lines())

    def compose(self, cols: int, rows: int) -> Frame:
        self.size = (cols, rows)
        f = Frame(cols, rows)
        vis = self.visible()
        per_row = max(1, (cols - 2) // self.card_w)
        used = min(len(vis), per_row) * self.card_w
        margin = max(0, (cols - used) // 2)
        streets = math.ceil(len(vis) / per_row) if vis else 0
        view_h = rows - TOP_BAR - BOTTOM_BAR
        self.scroll = max(0, min(self.scroll, streets * self.card_h - view_h))
        # When everyone fits, stand them at the bottom of the screen with sky above.
        top = TOP_BAR + max(0, view_h - streets * self.card_h)
        self._sky(f, margin, top - TOP_BAR)
        if vis and top > TOP_BAR:
            for r in range(top + streets * self.card_h, rows):
                f.band(r, SNOW_2)
        self.cards = []
        self.wanted = {}
        if self.pictures:
            self.assigned = self.gallery.assign(vis)
        for i in range(streets):
            y0 = top + i * self.card_h - self.scroll
            if y0 + self.card_h <= 0 or y0 >= rows:
                continue
            self._street(f, y0, margin, used)
            for j, s in enumerate(vis[i * per_row:(i + 1) * per_row]):
                card = Card(s, margin + j * self.card_w, y0)
                self.cards.append(card)
                self._card(f, card)
        if not vis:
            self._empty(f)
        self._bars(f, vis)
        return f

    def _empty(self, f: Frame) -> None:
        y = max(2, f.rows // 2 - 2)
        lines = (
            ["Looking for agents…"]
            if not self.loaded
            else [
                "Nobody's out on the street yet.",
                "Start `claude` in a Warp tab and they'll walk in here.",
                "(press e to show sleeping agents)" if not self.show_ended else "",
            ]
        )
        for i, line in enumerate(lines):
            f.text(max(0, (f.cols - len(line)) // 2), y + i, line, (220, 226, 240), bold=i == 0)

    def _flush(self, lines: list[str]) -> None:
        out = ["\x1b[?2026h"]
        for y, line in enumerate(lines):
            if y >= len(self.prev) or self.prev[y] != line:
                out.append(f"\x1b[{y + 1};1H{line}")
        if self.gfx:
            out.append(self._images())
        out.append("\x1b[?2026l")
        self.prev = lines
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _images(self) -> str:
        """Kitty graphics commands that bring the pictures on screen up to date."""
        out = []
        if self.gfx_reset:  # new size or mode: start again from nothing
            self.gfx_reset = False
            out.append(GFX_CLEAR)
            self.images, self.placed, self.wanted = {}, {}, {}
            self.uploads = []
            return "".join(out)
        out += self.uploads
        self.uploads = []
        for pid, old in list(self.placed.items()):
            new = self.wanted.get(pid)
            if new is None or new[0] != old[0]:  # gone, or showing another mood: take it down
                out.append(f"\x1b_Ga=d,d=i,i={old[0]},p={pid},q=2\x1b\\")
                del self.placed[pid]
        for pid, new in self.wanted.items():
            if self.placed.get(pid) != new:
                img, col, row, dy, cols, rows = new
                out.append(f"\x1b[{row + 1};{col + 1}H"
                           f"\x1b_Ga=p,i={img},p={pid},c={cols},r={rows},Y={dy},C=1,z=1,q=2\x1b\\")
                self.placed[pid] = new
        return "".join(out)

    def _probe_graphics(self, fd: int) -> bool:
        """Ask the terminal whether it can show images. Terminals that can't just answer the
        second question (who are you?), so there's no waiting for a timeout."""
        sys.stdout.write(GFX_QUERY.decode())
        sys.stdout.flush()
        got, end = b"", time.monotonic() + 1.0
        while time.monotonic() < end and not re.search(rb"\x1b\[\?[0-9;]*c", got):
            ready, _, _ = select.select([fd], [], [], max(0.0, end - time.monotonic()))
            if not ready:
                break
            got += os.read(fd, 1024)
        return b"\x1b_Gi=31;OK" in got

    def _measure_cells(self) -> None:
        try:
            rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(sys.stdout.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
        except OSError:
            return
        if rows and cols and xpx and ypx:
            self.cell, self.cell_known = (xpx // cols, ypx // rows), True

    # -- main loop
    def run(self) -> None:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        signal.signal(signal.SIGWINCH, lambda *_: self._wake())
        if not self.demo:
            threading.Thread(target=self._refresher, daemon=True).start()
        sys.stdout.write(ENTER)
        sys.stdout.flush()
        tty.setraw(fd)
        if os.environ.get("AGENT_TOWN_IMAGES", "1") != "0":
            self.gfx = self._probe_graphics(fd)
            self._measure_cells()
        pending = b""
        next_tick = time.monotonic()
        try:
            while self.running:
                timeout = max(0.0, next_tick - time.monotonic())
                ready, _, _ = select.select([fd, self.wake_r], [], [], timeout)
                if fd in ready:
                    data = os.read(fd, 4096)
                    if not data:
                        break
                    pending = self.handle_input(pending + data)
                if self.wake_r in ready:
                    os.read(self.wake_r, 4096)
                if time.monotonic() >= next_tick:
                    self.tick += 1
                    self._advance_snow()
                    next_tick = time.monotonic() + 1.0 / self.fps
                if self.running:
                    self.draw()
        finally:
            self.running = False
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            sys.stdout.write((GFX_CLEAR if self.gfx else "") + LEAVE)
            sys.stdout.flush()
