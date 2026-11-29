import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autocut.main import chapters


class ChaptersTest(unittest.TestCase):
    def test_format_and_bigger_first(self):
        rows = chapters.build([{"duration": 3000, "battles": [
            {"start": 220, "damage": 3567, "assist": 700},
            {"start": 665, "damage": 900, "assist": 4120},
            {"start": 1300, "damage": 0, "assist": 0}]}])
        self.assertEqual(chapters.text(rows),
                         "00:00 — Початок\n"
                         "03:40 — Бій 1 — 3 567 шкоди · 700 засвіту\n"
                         "11:05 — Бій 2 — 4 120 засвіту · 900 шкоди\n"
                         "21:40 — Бій 3")

    def test_several_recordings_continue_and_long_format(self):
        rows = chapters.build([
            {"duration": 3700, "battles": [{"start": 100, "damage": 2000, "assist": 0}]},
            {"duration": 1000, "battles": [{"start": 5, "damage": 0, "assist": 3000}]}])
        self.assertEqual(chapters.text(rows).splitlines(),
                         ["0:00:00 — Початок", "0:01:40 — Бій 1 — 2 000 шкоди", "1:01:45 — Бій 2 — 3 000 засвіту"])

    def test_min_gap_for_youtube(self):
        rows = chapters.build([{"duration": 100, "battles": [{"start": 3, "damage": 1, "assist": 0},
                                                             {"start": 15, "damage": 2, "assist": 0}]}])
        self.assertEqual([t for t, _ in rows], [0, 10, 20])                  # ≥ 10 с між розділами

    def test_written_and_sent_by_bot(self):
        from autocut.bot import telegram_bot as tb
        from autocut.core.config import load_settings
        from tests.test_bot_chat import FakeApi
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            st = copy.deepcopy(load_settings())
            st["paths"]["output_dir"], st["paths"]["work_dir"] = str(d / "output"), str(d / "work")
            job = d / "output" / "job_20261129_120000"
            recs = [{"path": "x.mkv", "duration": 1800, "shorts": [],
                     "battles": [{"index": 1, "start": 220, "end": 600, "damage": 3567, "assist": 700}]}]
            body = chapters.write(job, recs)
            self.assertTrue((job / chapters.FILE_NAME).exists())
            (job / "job.json").write_text(json.dumps({"recordings": recs, "chapters": body}), encoding="utf-8")
            api = FakeApi()
            with mock.patch.object(tb, "save_cfg"):
                bot = tb.Bot(st, {"token": "t", "owner_id": 42}, api=api)
                bot.replays = None
                self.assertTrue(bot.send_chapters())
            sent = [p["text"] for m, p in api.calls if m == "sendMessage"]
            self.assertIn("03:40 — Бій 1 — 3 567 шкоди · 700 засвіту", sent[-1])


if __name__ == "__main__":
    unittest.main()
