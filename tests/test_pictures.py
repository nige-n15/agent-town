"""sexymod as real images: the monitor, in a pretend terminal that can show them (kitty graphics).

    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib.util
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
class RealImages(unittest.TestCase):
    def test_pictures_are_sent_and_placed(self):
        import fcntl
        import pty
        import struct
        import termios

        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            pics = Path(tmp) / "agent-town" / "sexymod"
            pics.mkdir(parents=True)
            cut = Image.new("RGBA", (300, 400), (0, 0, 0, 0))  # a cut-out: a figure on nothing
            cut.paste((200, 120, 90, 255), (60, 40, 240, 400))
            cut.save(pics / "someone.png")

            master, slave = pty.openpty()
            # 120 x 40 cells of 10 x 20 screen pixels
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 1200, 800))
            p = subprocess.Popen(
                [sys.executable, "-m", "agenttown", "--demo", "--sexymod"],
                stdin=slave, stdout=slave, stderr=slave, cwd=ROOT, close_fds=True,
                env={**os.environ, "XDG_CONFIG_HOME": tmp, "CLAUDE_CONFIG_DIR": tmp,
                     "TERM": "xterm-kitty", "COLORTERM": "truecolor"},
            )
            os.close(slave)
            out, answered = b"", False
            end = time.time() + 4
            try:
                while time.time() < end:
                    r, _, _ = select.select([master], [], [], 0.1)
                    if r:
                        out += os.read(master, 1 << 20)
                    if not answered and b"a=q" in out:  # yes, we can show images
                        os.write(master, b"\x1b_Gi=31;OK\x1b\\\x1b[?62;4c")
                        answered = True
                os.write(master, b"q")
                end = time.time() + 2
                while p.poll() is None and time.time() < end:
                    r, _, _ = select.select([master], [], [], 0.1)
                    if r:
                        out += os.read(master, 1 << 20)
                code = p.wait(timeout=5)
            finally:
                if p.poll() is None:
                    p.kill()
                os.close(master)

        tail = out[-1500:]
        self.assertEqual(code, 0, tail)
        self.assertNotIn(b"Traceback", out, tail)
        self.assertIn(b"\x1b_Ga=t,f=100,", out)  # sent a picture
        place = re.search(rb"\x1b_Ga=p,i=\d+,p=\d+,c=(\d+),r=(\d+),Y=\d+,C=1,z=1,q=2\x1b\\", out)
        self.assertTrue(place, "no picture placed")
        self.assertEqual((int(place[1]), int(place[2])), (32, 21))  # size M: 32 x 42 half-rows
        self.assertGreater(out.rfind(b"\x1b_Ga=d,d=A"), out.rfind(b"\x1b_Ga=p"))  # cleared on exit


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
class Shuffle(unittest.TestCase):
    def test_shuffle_deals_new_pictures_but_keeps_pinned_ones(self):
        from types import SimpleNamespace

        from agenttown import sexymod

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ["a", "b", "c", "d", "e", "f", "g", "h", "my-app"]:
                (folder / f"{name}.png").write_bytes(b"")
            sessions = [SimpleNamespace(session_id=f"s{i}", name="", cwd=f"/x/p{i}") for i in range(4)]
            sessions.append(SimpleNamespace(session_id="pinned", name="", cwd="/x/my-app"))
            g = sexymod.Gallery(folder, sync=True)
            g.picks = {}
            sexymod.PICKS_FILE = folder / "picks.json"  # keep the test away from the real one
            first = g.assign(sessions)
            deals = []
            for _ in range(5):
                g.shuffle(s.session_id for s in sessions)
                deals.append(g.assign(sessions))
            self.assertTrue(any(d != first for d in deals), "shuffling never changed anything")
            for d in [first, *deals]:
                self.assertEqual(d["pinned"].name, "my-app.png")
                self.assertEqual(len({d[s.session_id] for s in sessions}), 5)  # nobody shares


if __name__ == "__main__":
    unittest.main()
