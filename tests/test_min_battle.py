"""Межа «бій від 5000» (шкода або засвіт): нарізка і перевірка в боті."""
import unittest
from pathlib import Path

from autocut.bot.telegram_bot import weak_short
from autocut.core import events as E
from autocut.core.events import Event
from autocut.core.selection import battle_strength


class MinBattleTest(unittest.TestCase):
    def test_strength(self):
        self.assertEqual(battle_strength({"damage_total": 4200, "assist_total": 5100, "events": []}), 5100)
        evs = [Event(1, E.HIT, "x", value=3000), Event(2, E.HIT, "x", value=2500)]
        self.assertEqual(battle_strength({"damage_total": None, "events": evs}), 5500)

    def test_weak_short(self):
        def s(name):
            return {"mp4": Path(f"C:/x/{name}.mp4")}
        self.assertTrue(weak_short(s("rec_battle_01_dmg_4999"), 5000))
        self.assertFalse(weak_short(s("rec_battle_01_dmg_5000"), 5000))
        self.assertFalse(weak_short(s("rec_battle_02_dmg_1200_assist_6100"), 5000))   # засвіт від 5000
        self.assertTrue(weak_short(s("rec_battle_02_assist_4100_dmg_900"), 5000))
        self.assertFalse(weak_short(s("my_clip"), 5000))
        self.assertFalse(weak_short(s("rec_battle_01_dmg_100"), 0))


if __name__ == "__main__":
    unittest.main()
