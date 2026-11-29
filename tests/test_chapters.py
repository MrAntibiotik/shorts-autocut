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
                self.assertTrue(bot.send_chapters())                       # з останньої нарізки
                sent = [p for m, p in api.calls if m == "sendMessage"]
                self.assertIn("<pre>00:00 — Початок\n03:40 — Бій 1 — 3 567 шкоди · 700 засвіту</pre>", sent[-1]["text"])
                self.assertEqual(sent[-1]["parse_mode"], "HTML")            # блок копіюється одним натиском
                # нові таймкоди (напр. «Лише таймкоди» у вікні) — бот сам надсилає, але не старі після запуску
                bot.watch_chapters()
                n = len(api.calls)
                chapters.publish_latest(st, "00:00 — Початок\n05:00 — Бій 1 — 1 000 шкоди", "стрім", "")
                bot.watch_chapters()
                new = [p for m, p in api.calls[n:] if m == "sendMessage"]
                self.assertEqual(len(new), 1)
                self.assertIn("05:00 — Бій 1 — 1 000 шкоди", new[0]["text"])
                bot.watch_chapters()
                self.assertEqual(len([1 for m, p in api.calls[n:] if m == "sendMessage"]), 1)   # один раз


if __name__ == "__main__":
    unittest.main()


class ChaptersOnlyJobTest(unittest.TestCase):
    def test_only_vision_no_render_no_job_dir(self):
        from autocut.core import pipeline
        from autocut.core.config import load_settings
        from autocut.core.media import VideoInfo
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            st = copy.deepcopy(load_settings())
            st["paths"]["output_dir"], st["paths"]["work_dir"] = str(d / "output"), str(d / "work")
            rec = d / "2026-11-29 20-00-00.mkv"
            rec.write_bytes(b"x")
            info = mock.Mock(spec=VideoInfo, duration=5400.0, width=2560, height=1440, fps=60.0, audio_streams=3)
            battles = [{"index": 1, "start": 220.0, "end": 600.0, "damage_total": 3567, "assist_total": 700},
                       {"index": 2, "start": 900.0, "end": 1300.0, "damage_total": 800, "assist_total": 4100}]
            with mock.patch.object(pipeline, "probe", return_value=info), \
                    mock.patch.object(pipeline, "resolve_recording", side_effect=lambda s, i: s), \
                    mock.patch("autocut.core.vision_detector.detect", return_value=([], battles, [])), \
                    mock.patch.object(pipeline, "AudioPrep", side_effect=AssertionError("звук не потрібен")), \
                    mock.patch.object(pipeline, "write_status"):
                res = pipeline.Job(st, pipeline.JobOptions(recordings=[rec], profile_id="wot",
                                                           chapters_only=True)).run()
            self.assertTrue(res["chapters_only"])
            self.assertEqual(res["chapters"].splitlines()[1:], ["03:40 — Бій 1 — 3 567 шкоди · 700 засвіту",
                                                                "15:00 — Бій 2 — 4 100 засвіту · 800 шкоди"])
            f = Path(res["chapters_file"])
            self.assertTrue(f.exists())
            self.assertEqual(f.name, "Таймкоди — 2026-11-29 20-00-00.txt")
            self.assertFalse(list((d / "output").glob("job_*")))           # нарізки й job.json немає
