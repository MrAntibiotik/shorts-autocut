import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from autocut.eu import game_area

FF = shutil.which("ffmpeg")


def make(path: Path, pad: bool):
    """Тестовий запис 640×360: гра (кольорова) — на весь кадр або 400×226 у лівому верхньому куті, решта чорна."""
    src = "testsrc2=s=400x226:r=10:d=6" if pad else "testsrc2=s=640x360:r=10:d=6"
    vf = ["-vf", "pad=640:360:0:0:black"] if pad else []
    subprocess.run([FF, "-y", "-loglevel", "error", "-f", "lavfi", "-i", src,
                    "-f", "lavfi", "-i", "sine=d=6"] + vf + ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                                                            "-shortest", str(path)], check=True)


@unittest.skipUnless(FF and shutil.which("ffprobe"), "немає ffmpeg")
class GameAreaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.st = {"paths": {}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_frame_untouched(self):
        make(self.d / "full.mp4", pad=False)
        self.assertIsNone(game_area.crop_to_game(self.st, self.d / "full.mp4"))

    def test_windowed_game_cropped(self):
        rec = self.d / "rec.mp4"
        make(rec, pad=True)
        box = game_area.detect(self.st, rec)
        self.assertIsNotNone(box)
        w, h, x, y = box
        self.assertLessEqual(abs(w - 400), 4)
        self.assertLessEqual(abs(h - 226), 4)
        self.assertEqual((x, y), (0, 0))
        out = game_area.crop_to_game(self.st, rec)
        self.assertEqual(out.name, "rec.mp4")                       # та сама назва (в підпапці)
        info = game_area.probe(self.st, out)
        self.assertEqual((info.width, info.height), (640, 360))     # 16:9 → розмір кадру
        self.assertEqual(info.audio_streams, 1)
        game_area.remove(out)
        self.assertFalse(out.parent.exists())
        self.assertTrue(rec.exists())                               # оригінал на місці

    def test_out_size(self):
        self.assertEqual(game_area.out_size(1280, 720, 1920, 1080), (1920, 1080))
        self.assertEqual(game_area.out_size(1280, 800, 1920, 1080), (1728, 1080))   # 16:10 — пропорції гри


if __name__ == "__main__":
    unittest.main()
