"""Назва танка з рядка над смужкою міцності."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from autocut.core.config import load_profile
from autocut.core.ocr import OcrBox
from autocut.core.vision_detector import battle_tank, effective_zones, tank_from_boxes


def box(text, x0, x1, h=12):
    return OcrBox(text, 0.9, x0, 2, x1, 2 + h)


class TankNameTest(unittest.TestCase):
    def test_rightmost_group(self):
        boxes = [box("Mr_Antibiotik_YouTub...", 2, 140), box("Victorious", 170, 222)]
        self.assertEqual(tank_from_boxes(boxes, 225), "Victorious")
        boxes = [box("Mr_Antibiotik", 2, 100), box("Object", 150, 190), box("268/4", 194, 223)]
        self.assertEqual(tank_from_boxes(boxes, 225), "Object 268/4")
        boxes = [box("Mr_Antibiotik_YouTub...", 2, 140), box("Объект", 150, 190), box("279 (р)", 194, 223)]
        self.assertEqual(tank_from_boxes(boxes, 225), "Объект 279 (р)")      # близько до ніку — нік відкинуто

    def test_nick_only_is_not_tank(self):
        self.assertEqual(tank_from_boxes([box("Mr_Antibiotik_YouTub", 2, 140)], 225), "")
        self.assertEqual(tank_from_boxes([], 225), "")

    def test_battle_vote(self):
        self.assertEqual(battle_tank(["Victorious", "Victorlous", "Victorious", ""]), "Victorious")
        self.assertEqual(battle_tank(["Victorious"]), "")       # один раз — мало

    def test_zone_from_profile(self):
        z = effective_zones(load_profile("wot"))["tank_name"]
        self.assertAlmostEqual(z[0], 0.0, places=3)
        self.assertAlmostEqual(z[0] + z[2], 0.066, places=3)   # до лівого краю блоку лічильників
        self.assertTrue(0.84 < z[1] < 0.848 and 0.012 < z[3] < 0.02)

    def test_sidecar_moves_with_mp4(self):
        from autocut.bot.telegram_bot import move_with_srt
        from autocut.core.pipeline import battle_file, write_battle_info
        d = Path(tempfile.mkdtemp())
        try:
            mp4 = d / "a" / "rec_battle_01_dmg_6133.mp4"
            mp4.parent.mkdir()
            mp4.write_bytes(b"x")
            write_battle_info(mp4, {"tank": "Victorious", "damage_total": 6133, "assist_total": 0})
            new = move_with_srt(mp4, d / "pub")
            self.assertEqual(json.loads(battle_file(new).read_text(encoding="utf-8"))["tank"], "Victorious")
            self.assertFalse(battle_file(mp4).exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
