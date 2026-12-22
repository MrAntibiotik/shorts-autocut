"""Напис на першому кадрі (обкладинка): «6 500 шкоди» / «6 133 засвіту», центр — 30 % від низу."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from autocut.core.config import DEFAULT_SETTINGS
from autocut.core.layout import Layout
from autocut.core.pipeline import build_overlays, cover_cue, cover_text


class CoverTextTest(unittest.TestCase):
    def test_text(self):
        self.assertEqual(cover_text({"damage_total": 6500, "assist_total": 900}), "6 500 шкоди")
        self.assertEqual(cover_text({"damage_total": 1200, "assist_total": 6133}), "6 133 засвіту")
        self.assertEqual(cover_text({"damage_total": 0, "assist_total": 0, "events": []}), "")
        self.assertIsNone(cover_cue({"cover_text": {"enabled": False}}, {"damage_total": 6500}))

    def test_overlay_position_and_time(self):
        lay = Layout(width=1080, height=1920, fps=60, preset="x", layers=[], subtitles_y=1500, warnings=[])
        d = Path(tempfile.mkdtemp())
        try:
            ov = build_overlays(DEFAULT_SETTINGS, [], None, lay, d, cover_cue(DEFAULT_SETTINGS, {"damage_total": 6500}))
            self.assertEqual(len(ov), 1)
            from PIL import Image
            h = Image.open(ov[0].png).height
            self.assertAlmostEqual(ov[0].y + h / 2, 1920 * 0.7, delta=2)       # 30 % від низу
            self.assertEqual((ov[0].start, ov[0].end), (0.0, 0.1))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg"), "немає ffmpeg")
    def test_only_first_frames(self):
        """Справжній ffmpeg: напис є на кадрі 0 і зникає далі."""
        from PIL import Image
        d = Path(tempfile.mkdtemp())
        try:
            lay = Layout(width=360, height=640, fps=30, preset="x", layers=[], subtitles_y=500, warnings=[])
            s = {**DEFAULT_SETTINGS, "cover_text": {**DEFAULT_SETTINGS["cover_text"], "font_size": 50}}
            ov = build_overlays(s, [], None, lay, d, cover_cue(s, {"damage_total": 6500}))[0]
            out = d / "o.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x404040:s=360x640:r=30:d=1",
                            "-i", str(ov.png), "-filter_complex",
                            f"[0][1]overlay={ov.x}:{ov.y}:enable='between(t,{ov.start},{ov.end})'",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
            for n in (0, 15):
                subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                                str(d / f"f{n}.png")], check=True)
            cy = ov.y + Image.open(ov.png).height // 2

            def yellow(n):
                im = Image.open(d / f"f{n}.png").convert("RGB")
                return sum(1 for x in range(0, 360, 2) for y in range(cy - 30, cy + 30, 2)
                           if (lambda p: p[0] > 200 and p[1] > 180 and p[2] < 120)(im.getpixel((x, y))))
            self.assertGreater(yellow(0), 50)
            self.assertEqual(yellow(15), 0)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
