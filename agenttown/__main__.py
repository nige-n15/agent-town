"""Agent Town: watch your Claude Code sessions as little paper kids, click one to jump to it."""
from __future__ import annotations

import argparse
import sys

from . import __version__, sexymod
from .opener import Opener
from .sessions import SessionStore, demo_sessions
from .tui import App


def _png(app: App, path: str, cols: int, rows: int, ticks: int) -> None:
    """Dev helper: render one frame to a PNG (needs Pillow) so the layout can be eyeballed."""
    from PIL import Image, ImageDraw, ImageFont

    for _ in range(ticks):
        app.tick += 1
    app.gallery.sync = True  # render pictures inline so they're in the snapshot
    f = app.compose(cols, rows)
    cw, ch = 9, 18
    img = Image.new("RGB", (cols * cw, rows * ch))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSansMono.ttf", 14)
    except OSError:
        font = ImageFont.load_default()
    for y in range(rows):
        for x in range(cols):
            t = f.txt[y][x]
            top, bot = f.px[2 * y][x], f.px[2 * y + 1][x]
            if t is None:
                d.rectangle([x * cw, y * ch, x * cw + cw - 1, y * ch + ch // 2 - 1], fill=top)
                d.rectangle([x * cw, y * ch + ch // 2, x * cw + cw - 1, y * ch + ch - 1], fill=bot)
            else:
                c, fg, bg, bold, under = t
                d.rectangle([x * cw, y * ch, x * cw + cw - 1, y * ch + ch - 1], fill=bg or top)
                d.text((x * cw, y * ch + 1), c, fill=fg, font=font)
                if under:
                    d.line([x * cw, y * ch + ch - 2, x * cw + cw, y * ch + ch - 2], fill=fg)
    img.save(path)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["sexymod"]:
        return sexymod.cli(argv[1:])
    p = argparse.ArgumentParser(
        prog="agent-town", description=__doc__,
        epilog="Pictures instead of kids: agent-town sexymod --help",
    )
    p.add_argument("--hours", type=float, default=12, help="show ended sessions active in the last N hours (default 12)")
    p.add_argument("--hide-ended", action="store_true", help="start with sleeping (ended) agents hidden")
    p.add_argument("--fps", type=float, default=6, help="animation frames per second (default 6)")
    p.add_argument("--resume-in", choices=("warp", "gnome-terminal"), default="warp",
                   help="where ended sessions are resumed (default: a new Warp tab; gnome-terminal is Linux only)")
    p.add_argument("--focus", choices=("auto", "url", "keys"), default="auto",
                   help="how to jump to a Warp tab: focus link, Ctrl+N keystroke (Cmd+N on a Mac), "
                        "or auto (link, then keys)")
    p.add_argument("--demo", action="store_true", help="show a street of made-up agents")
    mod = p.add_mutually_exclusive_group()
    mod.add_argument("--sexymod", action="store_true", help="show each agent as one of your pictures (this run)")
    mod.add_argument("--kids", action="store_true", help="show the paper kids, even if sexymod is on by default")
    p.add_argument("--dry-run", action="store_true", help="don't open anything, just say what would happen")
    p.add_argument("--list", action="store_true", help="print the sessions found and exit")
    p.add_argument("--install-hooks", action="store_true",
                   help="add the status hook to ~/.claude/settings.json (shows when a session needs you)")
    p.add_argument("--uninstall-hooks", action="store_true", help="remove the status hook again")
    p.add_argument("--version", action="version", version=f"agent-town {__version__}")
    p.add_argument("--png", metavar="PATH", help=argparse.SUPPRESS)
    p.add_argument("--size", default="140x44", help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    if args.install_hooks or args.uninstall_hooks:
        from . import setup_hooks

        try:
            print(setup_hooks.install() if args.install_hooks else setup_hooks.uninstall())
        except (OSError, ValueError) as e:
            print(f"Could not update {setup_hooks.settings_path()}: {e}", file=sys.stderr)
            return 1
        return 0

    store = SessionStore(history_hours=args.hours)
    opener = Opener(dry_run=args.dry_run, resume_in=args.resume_in, focus=args.focus)

    if args.list:
        for s in demo_sessions() if args.demo else store.scan():
            print(f"{s.status:8} {s.where:5} {s.session_id[:8]}  {s.label[:40]:40}  {s.cwd}")
            if s.waiting_for:
                print(f"{'':15}needs:    {s.waiting_for}")
            if s.activity:
                print(f"{'':15}activity: {s.activity}")
            if s.focus_url:
                print(f"{'':15}focus:    {s.focus_url}")
        return 0

    pictures = args.sexymod or (sexymod.enabled_by_default() and not args.kids)
    app = App(store, opener, fps=args.fps, show_ended=not args.hide_ended, demo=args.demo,
              pictures=pictures, portrait=sexymod.default_size())
    if args.png:
        if not args.demo:
            app.sessions = store.scan()
            app.loaded = True
        cols, rows = (int(v) for v in args.size.split("x"))
        _png(app, args.png, cols, rows, ticks=1)
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("agent-town needs an interactive terminal (try --list).", file=sys.stderr)
        return 2
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
