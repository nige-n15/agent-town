"""sexymod: show each agent as a picture you choose instead of a paper kid.

Pictures live in one folder (default ~/.config/agent-town/sexymod/, or any folder you
point it at). Each picture becomes a little paper cut-out standing in the snow:

  * a picture named after a project folder or session name (rust-sandbox.jpg) is pinned
    to that agent;
  * everyone else gets a picture of their own from the rest, kept for the whole run;
  * press `i` on a selected agent to give it the next picture (remembered per session).

Photos are cropped to fit; PNGs with a transparent background are drawn as cut-outs.
Reading images needs Pillow (Debian/Ubuntu/Mint: sudo apt install python3-pil;
macOS: python3 -m pip install --user pillow, or brew install pillow for Homebrew's Python).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import queue
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

Color = tuple[int, int, int]

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "agent-town"
CONFIG_FILE = CONFIG_DIR / "config.json"
PICKS_FILE = CONFIG_DIR / "sexymod-picks.json"
DEFAULT_FOLDER = CONFIG_DIR / "sexymod"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

# Portrait sizes in pixels (width x height); the terminal shows two pixel rows per text row.
SIZES: dict[str, tuple[int, int]] = {"S": (24, 30), "M": (32, 42), "L": (40, 54), "XL": (52, 70)}
DEFAULT_SIZE = "M"
MARGIN = 2  # paper edge + outline around every picture
MAX_PICKS = 500


# --------------------------------------------------------------------------- settings


def load_config() -> dict:
    try:
        data = json.loads(CONFIG_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(**changes) -> None:
    data = load_config()
    for k, v in changes.items():
        if v is None:
            data.pop(k, None)
        else:
            data[k] = v
    _write_json(CONFIG_FILE, data)


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def folder() -> Path:
    custom = load_config().get("sexymod_folder")
    return Path(custom).expanduser() if custom else DEFAULT_FOLDER


def enabled_by_default() -> bool:
    return load_config().get("mod") == "sexymod"


def default_size() -> str:
    size = load_config().get("portrait")
    return size if size in SIZES else DEFAULT_SIZE


def have_pillow() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


PILLOW_HINT = "sexymod needs Pillow to read pictures: " + (
    "python3 -m pip install --user pillow (Homebrew Python: brew install pillow)"
    if sys.platform == "darwin" else "sudo apt install python3-pil"
)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def list_pictures(where: Path) -> list[Path]:
    try:
        found = [p for p in where.iterdir() if p.suffix.lower() in IMAGE_EXTS and p.is_file()]
    except OSError:
        return []
    return sorted(found, key=lambda p: p.name.lower())


# --------------------------------------------------------------------------- turning a picture into pixels


@dataclass(frozen=True)
class Portrait:
    w: int
    h: int
    color: tuple  # h rows of w (r, g, b) or None
    grey: tuple
    paper: tuple  # (x, y) of the paper edge around the picture
    ink: tuple    # (x, y) of the dark outline around the paper


def _grey(c: Color) -> Color:
    v = 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
    return (int(v * 0.55 + 10), int(v * 0.57 + 12), int(v * 0.62 + 22))


def _load(path: Path, iw: int, ih: int):
    """The picture fitted into iw x ih pixels: (RGBA image, whether it's a cut-out)."""
    from PIL import Image, ImageOps

    lanczos = Image.Resampling.LANCZOS
    with Image.open(path) as im:
        im.draft("RGB", (iw * 4, ih * 4))  # JPEG: decode at a fraction of full size (much faster)
        im = ImageOps.exif_transpose(im).convert("RGBA")
    alpha = im.getchannel("A")
    if alpha.getextrema()[0] < 128:  # transparent background: keep the whole figure, standing on the ground
        box = alpha.point(lambda a: 255 if a >= 128 else 0).getbbox()
        if box:
            im = im.crop(box)
        im = ImageOps.contain(im, (iw, ih), lanczos)
        canvas = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        canvas.alpha_composite(im, ((iw - im.width) // 2, ih - im.height))
        return canvas, True
    # a photo: fill the frame, keeping the upper middle where faces usually are
    return ImageOps.fit(im.convert("RGB"), (iw, ih), lanczos, centering=(0.5, 0.38)).convert("RGBA"), False


def render(path: Path, w: int, h: int) -> Portrait:
    """Shrink one picture to a w x h paper cut-out. Raises on unreadable files."""
    from PIL import ImageEnhance

    iw, ih = w - 2 * MARGIN, h - 2 * MARGIN
    im, cutout = _load(path, iw, ih)
    rgb = ImageEnhance.Sharpness(im.convert("RGB")).enhance(1.6)  # tiny pictures read better crisp
    rgb = ImageEnhance.Color(rgb).enhance(1.12)
    a = list(im.getchannel("A").getdata())
    px = list(rgb.getdata())

    grid: list[list[Color | None]] = [[None] * w for _ in range(h)]
    for y in range(ih):
        for x in range(iw):
            i = y * iw + x
            if a[i] >= 128:
                grid[y + MARGIN][x + MARGIN] = px[i]
    if not cutout:  # round the photo's corners a little
        for cx, cy in ((0, 0), (iw - 1, 0), (0, ih - 1), (iw - 1, ih - 1)):
            grid[cy + MARGIN][cx + MARGIN] = None

    def filled(x: int, y: int) -> bool:
        return 0 <= x < w and 0 <= y < h and grid[y][x] is not None

    paper = {
        (x, y) for y in range(h) for x in range(w)
        if grid[y][x] is None and any(filled(x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
    }
    ink = {
        (x, y) for y in range(h) for x in range(w)
        if grid[y][x] is None and (x, y) not in paper
        and any((x + dx, y + dy) in paper for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    }
    color = tuple(tuple(row) for row in grid)
    grey = tuple(tuple(_grey(c) if c else None for c in row) for row in grid)
    return Portrait(w, h, color, grey, tuple(sorted(paper)), tuple(sorted(ink)))


# --------------------------------------------------------------------------- real pictures, for terminals that draw images


@dataclass(eq=False)
class Photo:
    """A picture at the screen's own resolution, for terminals that can show images.

    It covers the same w x h portrait pixels (columns x half-rows) as a Portrait, but each of
    them is sx x sy screen pixels. dress() turns it into the PNG for one mood.
    """
    w: int
    h: int
    sx: float
    sy: float
    figure: object  # RGBA PIL image: the picture, transparent around it
    paper: object   # L masks: the paper edge, and the dark outline around that
    ink: object
    pngs: dict      # dress() results, by mood


def _grow(mask, r: float):
    """A black-and-white mask grown by about r pixels, with soft edges."""
    from PIL import ImageFilter

    grown = mask.filter(ImageFilter.GaussianBlur(r / 1.75)).point(lambda a: 255 if a > 10 else 0)
    return grown.filter(ImageFilter.GaussianBlur(0.6))


def render_photo(path: Path, w: int, h: int, cell: tuple[int, int]) -> Photo:
    """The picture as a w x h cut-out for a terminal whose text cells are cell (width, height)
    screen pixels. Raises on unreadable files."""
    from PIL import Image, ImageDraw

    sx, sy = cell[0], cell[1] / 2
    pw, ph = round(w * sx), round(h * sy)
    mx, my = round(MARGIN * sx), round(MARGIN * sy)
    im, cutout = _load(path, pw - 2 * mx, ph - 2 * my)
    figure = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    figure.alpha_composite(im, (mx, my))
    if not cutout:  # round the photo's corners a little
        corners = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(corners).rounded_rectangle((mx, my, pw - mx - 1, ph - my - 1), radius=round(1.5 * sx), fill=255)
        figure.putalpha(corners)
    solid = figure.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
    edge = 0.9 * min(sx, sy)
    paper = _grow(solid, edge)
    ink = _grow(solid, edge + max(1.5, 0.3 * min(sx, sy)))
    return Photo(w, h, sx, sy, figure, paper, ink, {})


def _heart(width: int, height: int):
    """A smooth heart mask, drawn big and shrunk so its edges are soft."""
    from PIL import Image, ImageDraw

    k = 4
    W, H = max(1, width) * k, max(1, height) * k
    m = Image.new("L", (W, H), 0)
    d = ImageDraw.Draw(m)
    r = W / 4
    d.ellipse((0, 0, 2 * r, 2 * r), fill=255)
    d.ellipse((W - 2 * r, 0, W, 2 * r), fill=255)
    d.polygon([(W * 0.02, r * 1.35), (W * 0.98, r * 1.35), (W / 2, H)], fill=255)
    return m.resize((max(1, width), max(1, height)), Image.Resampling.LANCZOS)


def dress(p: Photo, edge: Color, ink: Color, heart: Color | None = None, grey: bool = False) -> bytes:
    """The PNG for one mood: paper edge colour, a heart in the corner or not, greyed out or not."""
    import io

    from PIL import Image, ImageOps

    key = (edge, ink, heart, grey)
    if key in p.pngs:
        return p.pngs[key]

    def layer(c: Color, mask):
        im = Image.new("RGBA", mask.size, (*c, 255))
        im.putalpha(mask)
        return im

    out = layer(ink, p.ink)
    out.alpha_composite(layer(edge, p.paper))
    figure = p.figure
    if grey:
        figure = ImageOps.colorize(ImageOps.grayscale(figure.convert("RGB")), (10, 12, 22), (150, 157, 180)).convert("RGBA")
        figure.putalpha(p.figure.getchannel("A"))
    out.alpha_composite(figure)
    if heart:  # where the blocky heart sits: 5 x 5 portrait pixels near the top right, in a paper rim
        x0, y0 = round((p.w - 8) * p.sx), round(p.sy)
        hw, hh = round(5 * p.sx), round(5 * p.sy)
        rx, ry = round(0.8 * p.sx), round(0.8 * p.sy)
        out.alpha_composite(layer((250, 250, 250), _heart(hw + 2 * rx, hh + 2 * ry)), (x0 - rx, y0 - ry))
        out.alpha_composite(layer(heart, _heart(hw, hh)), (x0, y0))
    buf = io.BytesIO()
    out.save(buf, "PNG", compress_level=1)
    p.pngs[key] = buf.getvalue()
    return p.pngs[key]


# --------------------------------------------------------------------------- who gets which picture


def placeholder(w: int, h: int) -> Portrait:
    """A blank paper card, shown while a picture loads."""
    fill: Color = (52, 60, 88)
    rows = [[fill if MARGIN <= x < w - MARGIN and MARGIN <= y < h - MARGIN else None for x in range(w)]
            for y in range(h)]
    paper = tuple((x, y) for y in range(h) for x in range(w)
                  if rows[y][x] is None and MARGIN - 1 <= x <= w - MARGIN and MARGIN - 1 <= y <= h - MARGIN)
    ink = tuple((x, y) for y in range(h) for x in range(w)
                if rows[y][x] is None and (x, y) not in paper and MARGIN - 2 <= x <= w - MARGIN + 1
                and MARGIN - 2 <= y <= h - MARGIN + 1)
    grid = tuple(tuple(r) for r in rows)
    return Portrait(w, h, grid, grid, paper, ink)


class Gallery:
    """The pictures folder, who gets which picture, and the rendered cut-outs.

    Pictures are rendered on a background thread (a big PNG can take a second), so the street
    keeps moving; until one is ready its agent holds a blank card. With sync=True, render inline.
    """
    RESCAN = 3.0

    def __init__(self, where: Path | None = None, sync: bool = False, on_ready=None):
        self.folder = where or folder()
        self.sync = sync
        self.on_ready = on_ready  # called (from the worker thread) when a picture is ready
        self._jobs: queue.Queue = queue.Queue()
        self._pending: set = set()
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self.pictures: list[Path] = []
        self.scanned_at = float("-inf")  # time.monotonic() may start near 0 (macOS's Python 3.9)
        self.sticky: dict[str, Path] = {}  # session id -> picture, for this run
        self.salt = os.urandom(8).hex()  # a new deal of pictures every run (and on shuffle)
        self.picks: dict[str, str] = self._load_picks()  # session id -> file name, chosen with `i`
        self.cache: dict[tuple, Portrait | Photo | None] = {}
        self.errors: dict[str, str] = {}
        self.bad: dict[str, int] = {}  # file name -> mtime of the version that couldn't be read

    def _load_picks(self) -> dict[str, str]:
        try:
            data = json.loads(PICKS_FILE.read_text())
            return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def refresh(self, force: bool = False) -> list[Path]:
        if force or time.monotonic() - self.scanned_at > self.RESCAN:
            self.pictures = list_pictures(self.folder)
            self.scanned_at = time.monotonic()
        return self.pictures

    def _readable(self, pic: Path) -> bool:
        failed = self.bad.get(pic.name)
        if failed is None:
            return True
        try:
            return pic.stat().st_mtime_ns != failed  # replaced since: try again
        except OSError:
            return False

    def assign(self, sessions) -> dict[str, Path]:
        pics = [p for p in self.refresh() if self._readable(p)]
        if not pics:
            return {}
        by_name = {p.name: p for p in pics}
        by_slug = {slug(p.stem): p for p in pics}
        have = set(pics)
        out: dict[str, Path] = {}
        pinned: set[Path] = set()
        rest = []
        for s in sessions:
            sid = s.session_id
            pic = by_name.get(self.picks.get(sid, ""))
            if pic is None:
                for key in (slug(s.name), slug(Path(s.cwd).name) if s.cwd else ""):
                    if key and key in by_slug:
                        pic = by_slug[key]
                        pinned.add(pic)
                        break
            if pic is None and self.sticky.get(sid) in have:
                pic = self.sticky[sid]
            if pic is None:
                rest.append(s)
            else:
                out[sid] = pic
        pool = [p for p in pics if p not in pinned] or pics
        used = set(out.values())
        for s in rest:  # spread the others out: a free picture if there is one
            start = int(hashlib.sha1((self.salt + s.session_id).encode()).hexdigest(), 16) % len(pool)
            order = pool[start:] + pool[:start]
            pic = next((p for p in order if p not in used), order[0])
            self.sticky[s.session_id] = pic
            out[s.session_id] = pic
            used.add(pic)
        return out

    def shuffle(self, session_ids) -> None:
        """Deal everyone a new picture, forgetting the ones chosen with `i` (pinned ones stay)."""
        self.salt = os.urandom(8).hex()
        self.sticky.clear()
        for sid in session_ids:
            self.picks.pop(sid, None)
        try:
            _write_json(PICKS_FILE, self.picks)
        except OSError:
            pass

    def cycle(self, session_id: str, current: Path | None, step: int = 1) -> Path | None:
        pics = [p for p in self.refresh(force=True) if self._readable(p)]
        if not pics:
            return None
        i = pics.index(current) if current in pics else -step
        pic = pics[(i + step) % len(pics)]
        self.picks.pop(session_id, None)
        self.picks[session_id] = pic.name
        while len(self.picks) > MAX_PICKS:
            self.picks.pop(next(iter(self.picks)))
        self.sticky[session_id] = pic
        try:
            _write_json(PICKS_FILE, self.picks)
        except OSError:
            pass
        return pic

    def portrait(self, pic: Path, size: str, cell: tuple[int, int] | None = None) -> Portrait | Photo | None:
        """The cut-out for this picture: a Photo at screen resolution when the terminal's cell
        size is given, else a blocky Portrait; a blank card while it loads; None if unreadable."""
        w, h = SIZES[size]
        try:
            mtime = pic.stat().st_mtime_ns
        except OSError:
            return None
        key = (str(pic), mtime, w, h, cell)
        with self._lock:
            if key in self.cache:
                return self.cache[key]
            if not self.sync:
                if key not in self._pending:
                    self._pending.add(key)
                    self._jobs.put((key, pic, mtime, w, h, cell))
                    if self._worker is None:
                        self._worker = threading.Thread(target=self._work, daemon=True)
                        self._worker.start()
                return placeholder(w, h)
        self._render(key, pic, mtime, w, h, cell)
        return self.cache.get(key)

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            self._render(*job)
            with self._lock:
                self._pending.discard(job[0])
            if self.on_ready:
                self.on_ready()

    def _render(self, key, pic: Path, mtime: int, w: int, h: int, cell) -> None:
        try:
            result = render_photo(pic, w, h, cell) if cell else render(pic, w, h)
            self.errors.pop(pic.name, None)
            self.bad.pop(pic.name, None)
        except Exception as e:  # unreadable or not really an image: it's left out
            result = None
            self.bad[pic.name] = mtime
            self.errors[pic.name] = "not an image" if type(e).__name__ == "UnidentifiedImageError" else (
                str(e).replace(str(pic), pic.name) or type(e).__name__)
        with self._lock:
            if len(self.cache) > 160 or (cell and len(self.cache) > 48):  # photos are big
                self.cache.clear()
            self.cache[key] = result


# --------------------------------------------------------------------------- `agent-town sexymod ...`


def cli(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="agent-town sexymod",
        description="Show each agent as a picture you choose. In the monitor: m toggles pictures, "
                    "i gives the selected agent the next picture, + and - change the size.",
    )
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("list", help="show the folder, its pictures and the settings (the default)")
    sub.add_parser("on", help="start agent-town with pictures from now on")
    sub.add_parser("off", help="start agent-town with the paper kids again")
    add = sub.add_parser("add", help="copy pictures into the sexymod folder")
    add.add_argument("files", nargs="+", type=Path)
    add.add_argument("--as", dest="name", metavar="NAME",
                     help="save it as NAME (a project folder or session name pins it to that agent)")
    fol = sub.add_parser("folder", help="use another folder of pictures; no PATH goes back to the default")
    fol.add_argument("path", nargs="?", type=Path)
    args = p.parse_args(argv)

    if args.cmd == "on":
        save_config(mod="sexymod")
        print("sexymod is on: agent-town starts with pictures (press m to flip back to the kids).")
        if not have_pillow():
            print(PILLOW_HINT)
        return 0
    if args.cmd == "off":
        save_config(mod=None)
        print("sexymod is off: agent-town starts with the paper kids (press m for pictures).")
        return 0
    if args.cmd == "folder":
        if args.path is None:
            save_config(sexymod_folder=None)
            print(f"Using the default folder: {DEFAULT_FOLDER}")
            return 0
        path = args.path.expanduser().resolve()
        if not path.is_dir():
            print(f"Not a folder: {path}", file=sys.stderr)
            return 1
        save_config(sexymod_folder=str(path))
        print(f"Using pictures from {path} ({len(list_pictures(path))} found)")
        return 0
    if args.cmd == "add":
        if args.name and len(args.files) > 1:
            print("--as names one picture; give one file with it.", file=sys.stderr)
            return 2
        dest = folder()
        dest.mkdir(parents=True, exist_ok=True)
        status = 0
        for src in args.files:
            src = src.expanduser()
            if not src.is_file() or src.suffix.lower() not in IMAGE_EXTS:
                print(f"skipped {src}: not a {'/'.join(sorted(e[1:] for e in IMAGE_EXTS))} file", file=sys.stderr)
                status = 1
                continue
            name = (slug(args.name) or "picture") + src.suffix.lower() if args.name else src.name
            target = dest / name
            if target.resolve() != src.resolve():
                shutil.copy2(src, target)
            print(f"added {target}")
        return status

    # list
    where = folder()
    pics = list_pictures(where)
    print(f"sexymod   {'on' if enabled_by_default() else 'off'} by default  (agent-town sexymod on|off; m toggles live)")
    print(f"folder    {where}{'' if where.is_dir() else '  (not created yet: agent-town sexymod add FILE...)'}")
    print(f"size      {default_size()}  (+ and - in the monitor)")
    print(f"pillow    {'yes' if have_pillow() else 'missing: ' + PILLOW_HINT}")
    print(f"pictures  {len(pics)}")
    g = Gallery(where, sync=True)
    for pic in pics:
        note = ""
        if have_pillow():
            note = "ok" if g.portrait(pic, "S") else f"can't read it ({g.errors.get(pic.name, '?')})"
        print(f"  {pic.name:36} {note}")
    if pics:
        print("A picture named after a project folder or session name (my-app.jpg) is pinned to that agent.")
    if not pics:
        print("  Add some: agent-town sexymod add ~/Pictures/a.jpg ~/Pictures/b.png")
        print("  Name one after a project (agent-town sexymod add pic.jpg --as rust-sandbox) to pin it.")
    return 0
