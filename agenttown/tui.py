"""Full-screen terminal UI: a snowy street of agents you can click.

Pure ANSI: 24-bit colour, half-block pixels (two pixel rows per text row) and
SGR mouse reporting. No dependencies beyond the Python standard library.
"""
from __future__ import annotations

import math
import os
import random
import re
import select
import shutil
import signal
import sys
import termios
import threading
import time
import tty
from dataclasses import dataclass

from . import sprites
from .opener import Opener
from .sessions import Session, SessionStore, demo_sessions

Color = tuple[int, int, int]
HALF = "▀"  # upper half block: fg paints the top pixel, bg the bottom one

CARD_W = 26
CARD_H = 21  # bubble, tail, 15 sprite rows, ground, name, status, kerb
SPRITE_TOP = 2
GROUND = SPRITE_TOP + sprites.H // 2  # 17
NAME_ROW, STATUS_ROW = GROUND + 1, GROUND + 2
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

STATUS = {
    "busy": ((255, 186, 40), "working"),
    "waiting": ((255, 88, 88), "needs you"),
    "idle": ((90, 206, 126), "idle"),
    "ended": ((150, 152, 170), "asleep"),
}

ENTER = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1003h\x1b[?1006h\x1b[2J"
LEAVE = "\x1b[?1006l\x1b[?1003l\x1b[?1000l\x1b[0m\x1b[?25h\x1b[?1049l"
MOUSE_RE = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI_RE = re.compile(rb"\x1b[\[O]([0-9;]*)([A-Za-z~])")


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
                 show_ended: bool = True, demo: bool = False, refresh: float = 2.0):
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
            if c.x <= col < c.x + CARD_W and c.y <= row < c.y + CARD_H - 1:
                return c.session
        return None

    def move(self, dx: int, dy: int) -> None:
        vis = self.visible()
        if not vis:
            return
        ids = [s.session_id for s in vis]
        i = ids.index(self.selected) if self.selected in ids else -1
        per_row = max(1, (self.size[0] - 2) // CARD_W)
        i = 0 if i < 0 else max(0, min(len(ids) - 1, i + dx + dy * per_row))
        self.selected = ids[i]
        for c in self.cards:  # keep the selection on screen
            if c.session.session_id == self.selected:
                view_h = self.size[1] - TOP_BAR - BOTTOM_BAR
                if c.y < TOP_BAR:
                    self.scroll -= TOP_BAR - c.y
                elif c.y + CARD_H > TOP_BAR + view_h:
                    self.scroll += c.y + CARD_H - TOP_BAR - view_h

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
        elif key == "?":
            self.flash("click / Enter: jump to agent   right-click / r: resume ended in new tab   "
                       "arrows/hjkl: select   e: toggle asleep   q: quit", 10)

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
        f.band(y0 + GROUND, SNOW, SNOW)
        f.band(y0 + NAME_ROW, SNOW, SNOW_2)
        f.band(y0 + STATUS_ROW, SNOW_2, SNOW_2)
        f.band(y0 + STATUS_ROW + 1, SNOW_EDGE, SKY_BOTTOM)
        if margin >= 11:
            self._tree(f, margin // 2 - 4, y0 + GROUND)
            self._tree(f, margin + used + (margin - 9) // 2, y0 + GROUND)

    def _card(self, f: Frame, c: Card) -> None:
        s, x0, y0 = c.session, c.x, c.y
        sid = s.session_id
        selected, hovered = sid == self.selected, sid == self.hover
        poked = time.time() - self.poked.get(sid, 0) < 0.8
        look = sprites.look_for(sid)
        spr = sprites.frame(look, s.status, self.tick, poked)
        sx, sy = x0 + 1, (y0 + SPRITE_TOP) * 2

        # shadow on the snow
        gy = (y0 + GROUND) * 2
        for x in range(sx + 4, sx + sprites.W - 4):
            f.pixel(x, gy, SELECT if selected else SHADOW)
        if selected:
            f.pixel(sx + 3, gy, SHADOW)
            f.pixel(sx + sprites.W - 4, gy, SHADOW)
        for py, row in enumerate(spr):
            for px, col in enumerate(row):
                if col is not None:
                    f.pixel(sx + px, sy + py, col)

        # speech bubble
        bubble, bfg, bbg, bold = self._bubble(s, selected or hovered)
        if bubble:
            text = f" {_fit(bubble, CARD_W - 4)} "
            bx = x0 + max(0, (CARD_W - len(text)) // 2)
            f.text(bx, y0, text, bfg, bbg, bold)
            tail = x0 + CARD_W // 2
            f.pixel(tail - 1, (y0 + 1) * 2, bbg)
            f.pixel(tail, (y0 + 1) * 2, bbg)
            f.pixel(tail, (y0 + 1) * 2 + 1, bbg)

        # name + status on the snow
        name = _fit(s.label, CARD_W - 2)
        nx = x0 + (CARD_W - len(name)) // 2
        if selected:
            f.text(nx - 1, y0 + NAME_ROW, f" {name} ", (255, 255, 255), INK, bold=True)
        else:
            f.text(nx, y0 + NAME_ROW, name, INK, bold=True, under=hovered)
        color, word = STATUS[s.status]
        age = _ago(s.updated_at)
        info = f"{word} · {age} · {s.where}" if age else f"{word} · {s.where}"
        info = _fit(info, CARD_W - 4)
        ix = x0 + (CARD_W - len(info) - 2) // 2
        f.text(ix, y0 + STATUS_ROW, "●", color)
        f.text(ix + 2, y0 + STATUS_ROW, info, INK_SOFT)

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
        hint = "click: jump · right-click: resume · e: asleep · ?: help · q: quit "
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
            f.text(1, row, "Hover a kid for details · click to jump to its Warp tab · arrows + Enter work too",
                   (120, 128, 150), BAR_BG)

    def draw(self) -> None:
        cols, rows = shutil.get_terminal_size((100, 40))
        if (cols, rows) != self.size:
            self.size = (cols, rows)
            self.prev = []
        self._flush(self.compose(cols, rows).lines())

    def compose(self, cols: int, rows: int) -> Frame:
        self.size = (cols, rows)
        f = Frame(cols, rows)
        vis = self.visible()
        per_row = max(1, (cols - 2) // CARD_W)
        used = min(len(vis), per_row) * CARD_W
        margin = max(0, (cols - used) // 2)
        streets = math.ceil(len(vis) / per_row) if vis else 0
        view_h = rows - TOP_BAR - BOTTOM_BAR
        self.scroll = max(0, min(self.scroll, streets * CARD_H - view_h))
        # When everyone fits, stand them at the bottom of the screen with sky above.
        top = TOP_BAR + max(0, view_h - streets * CARD_H)
        self._sky(f, margin, top - TOP_BAR)
        if vis and top > TOP_BAR:
            for r in range(top + streets * CARD_H, rows):
                f.band(r, SNOW_2)
        self.cards = []
        for i in range(streets):
            y0 = top + i * CARD_H - self.scroll
            if y0 + CARD_H <= 0 or y0 >= rows:
                continue
            self._street(f, y0, margin, used)
            for j, s in enumerate(vis[i * per_row:(i + 1) * per_row]):
                card = Card(s, margin + j * CARD_W, y0)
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
        out.append("\x1b[?2026l")
        self.prev = lines
        sys.stdout.write("".join(out))
        sys.stdout.flush()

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
            sys.stdout.write(LEAVE)
            sys.stdout.flush()
