import unittest

from autocut.main.opener import DEFAULTS, pick_moments

SEGS = [(0.0, 300.0)]


class PickMomentsTest(unittest.TestCase):
    def test_kill_is_peak_and_death_never_hook_or_peak(self):
        pts = [(20, 1.0, "hit"), (60, 2.5, "hit"), (100, 3.0, "kill"), (140, 9.0, "death"), (180, 1.5, "hit")]
        starts = pick_moments(pts, SEGS, DEFAULTS)
        self.assertEqual(starts[-1], 99.5)                       # пік — знищення
        self.assertEqual(starts[0], 59.5)                        # хук — найсильніший з решти
        self.assertNotIn(139.5, (starts[0], starts[-1]))         # смерть — лише всередині

    def test_combo_beats_single_hit(self):
        pts = [(20, 1.2, "hit"), (50, 1.0, "hit"), (51.5, 1.0, "hit"), (52.5, 1.0, "hit"), (90, 1.1, "hit"),
               (130, 1.15, "hit")]
        starts = pick_moments(pts, SEGS, DEFAULTS)
        self.assertIn(starts[-1], (49.5, 51.0, 52.0))           # серія пострілів — пік

    def test_old_two_tuple_points_still_work(self):
        self.assertEqual(len(pick_moments([(10, 1), (30, 2), (60, 3)], SEGS, DEFAULTS)), 3)

    def test_needs_two_strong(self):
        self.assertEqual(pick_moments([(10, 1, "hit"), (30, 5, "death"), (60, 4, "damage_taken")], SEGS, DEFAULTS), [])


if __name__ == "__main__":
    unittest.main()
