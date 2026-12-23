"""«✂ Нарізати необроблені стріми»: що вважається необробленим, черга по одному, налаштування з вікна."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from autocut.bot import telegram_bot as tb
from autocut.main import batch


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.rec = self.d / "Videos"
        self.rec.mkdir()
        self.settings = {"paths": {"recordings_dir": str(self.rec), "work_dir": str(self.d / "work")},
                         "recording": {"separate": {"webcam_file_suffix": "_webcam"}}}
        old = time.time() - 3600
        for name, size in (("2026-12-20 20-00-00.mkv", 150), ("2026-12-21 20-00-00.mkv", 150),
                           ("2026-12-21 20-00-00_webcam.mkv", 150), ("small.mkv", 5), ("done.mkv", 150),
                           ("notes.txt", 150)):
            p = self.rec / name
            with open(p, "wb") as f:
                f.truncate(size * 1024 * 1024)
            os.utime(p, (old, old))
        with open(self.rec / "recording_now.mkv", "wb") as f:      # ще пишеться
            f.truncate(150 * 1024 * 1024)
        self.p1 = mock.patch.object(tb, "list_jobs", return_value=[self.d / "job_1"])
        self.p2 = mock.patch.object(tb, "load_job", return_value={"recordings": [{"path": str(self.rec / "done.mkv")}]})
        self.p3 = mock.patch("autocut.core.config.work_dir", return_value=self.d / "work")
        self.p4 = mock.patch.object(batch, "processing_busy", return_value=False)
        for p in (self.p1, self.p2, self.p3, self.p4):
            p.start()

    def tearDown(self):
        for p in (self.p1, self.p2, self.p3, self.p4):
            p.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_unprocessed(self):
        names = [p.name for p in batch.unprocessed(self.settings)]
        self.assertEqual(sorted(names), ["2026-12-20 20-00-00.mkv", "2026-12-21 20-00-00.mkv"])

    def test_runner_one_by_one(self):
        ran, msgs = [], []
        r = batch.BatchRunner(self.settings, notify=msgs.append, run=lambda p: ran.append(p.name) or 0)
        self.assertTrue(r.start(batch.unprocessed(self.settings)))
        r.thread.join(5)
        self.assertEqual(len(ran), 2)
        self.assertTrue(any("1 з 2" in m for m in msgs) and any("2 з 2" in m for m in msgs))
        self.assertIn("готово 2", msgs[-1])
        self.assertFalse(batch.queue_file(self.settings).exists())

    def test_failed_goes_on_and_resume(self):
        msgs = []
        files = batch.unprocessed(self.settings)
        batch.save_queue(self.settings, {"files": [str(f) for f in files], "done": [], "failed": []})
        r = batch.BatchRunner(self.settings, notify=msgs.append, run=lambda p: 1)   # продовження після перезапуску
        self.assertTrue(r.start())
        r.thread.join(5)
        self.assertIn("не вдалося 2", msgs[-1])

    def test_stop(self):
        r = batch.BatchRunner(self.settings, run=lambda p: (r.stop(), 0)[1])
        r.start(batch.unprocessed(self.settings))
        r.thread.join(5)
        self.assertFalse(batch.queue_file(self.settings).exists())

    def test_auto_options_from_window(self):
        from autocut.app.run_job import auto_options
        st = {"cta": "День {день} марафону", "day_n": 5, "day_date": "2026-12-19", "highlights_on": True,
              "hl_min_v2": 6500, "hl_best": False, "subtitles_on": True, "cta_y_pct": 80, "profile": "wot"}
        o = auto_options({}, [self.rec / "2026-12-21 20-00-00.mkv"], st)
        self.assertEqual(o.cta_text, "День 7 марафону")
        self.assertTrue(o.highlights and o.subtitles and not o.hl_best)
        self.assertEqual((o.hl_min, o.cta_y, o.profile_id), (6500, 0.8, "wot"))

    def test_bot_button(self):
        class Api:
            sent = []

            def call(self, m, **k):
                Api.sent.append((m, k))
                return {"message_id": len(Api.sent)}

        bot = tb.Bot({"paths": {"work_dir": str(self.d / "work")}, **self.settings},
                     {"token": "1:x", "owner_id": 42}, api=Api())
        bot.batch.run = lambda p: 0
        with mock.patch.object(batch, "unprocessed", return_value=batch.unprocessed(self.settings)):
            with bot.as_chat(42):
                bot.cmd_cutall()
                text = Api.sent[-1][1].get("text", "")
                self.assertIn("Необроблених стрімів: 2", text)
                self.assertIn("Q|go", json.dumps(Api.sent[-1][1].get("reply_markup")))
                bot.cutall_action("go")
        bot.batch.thread.join(5)
        texts = " ".join(k.get("text", "") for _, k in Api.sent)
        self.assertIn("Починаю нарізку 2", texts)
        self.assertIn("Нарізку стрімів завершено", texts)
        with bot.as_chat(42):
            self.assertIn("✂ Нарізати необроблені стріми", json.dumps(bot.menu(), ensure_ascii=False))   # власнику
        self.assertEqual(tb.Bot.MENU_CMDS["✂ Нарізати необроблені стріми"], "/cutall")


if __name__ == "__main__":
    unittest.main()


class CliHeartbeatTest(unittest.TestCase):
    """Без вікна статус оновлюється сам (бот не пише «схоже, зупинилась»), помилка — у статус."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.settings = {"paths": {"work_dir": str(self.d)}}
        self.p = mock.patch("autocut.core.resolve_export.work_dir", return_value=self.d)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_heartbeat_during_long_stage(self):
        from autocut.app import run_job
        from autocut.core.resolve_export import read_status
        settings = self.settings
        real = run_job.write_status
        calls = []

        class SlowJob:
            def __init__(self, s, opts, progress):
                self.p = progress

            def run(self):
                real(settings, status="running", stage="Розпізнавання екрану", percent=10)
                self.p.set_stage("Розпізнавання екрану", 0.1, 0.5)
                self.p.report(0.5)
                time.sleep(0.5)                                  # довгий етап без нових етапів
                return {"job_dir": "x"}

        with mock.patch.object(run_job, "Job", SlowJob), \
             mock.patch.object(run_job, "write_status", side_effect=lambda *a, **k: (calls.append(k), real(*a, **k))):
            self.assertEqual(run_job.run_cli(settings, object(), hb_every=0.05), 0)
        self.assertGreaterEqual(len(calls), 3)                   # статус оновлювався сам
        st = read_status(settings)
        self.assertEqual((st["status"], st["percent"]), ("running", 35))

    def test_heartbeat_keeps_done(self):
        from autocut.app import run_job
        from autocut.core.resolve_export import read_status, write_status
        settings = self.settings

        class QuickJob:
            def __init__(self, s, opts, progress):
                self.p = progress

            def run(self):
                write_status(settings, status="running", stage="Рендер", percent=90)
                self.p.set_stage("Рендер", 0.9, 0.1)
                write_status(settings, status="done", stage="готово", percent=100)
                time.sleep(0.2)
                return {"job_dir": "x"}

        with mock.patch.object(run_job, "Job", QuickJob):
            run_job.run_cli(settings, object(), hb_every=0.05)
        st = read_status(settings)
        self.assertEqual((st["status"], st["stage"], st["percent"]), ("done", "готово", 100))

    def test_unexpected_error_written(self):
        from autocut.app import run_job
        from autocut.core.resolve_export import read_status

        class Broken:
            def __init__(self, *a):
                pass

            def run(self):
                raise RuntimeError("CUDA зламалась")

        with mock.patch.object(run_job, "Job", Broken):
            self.assertEqual(run_job.run_cli(self.settings, object(), hb_every=0.05), 1)
        st = read_status(self.settings)
        self.assertEqual(st["status"], "error")
        self.assertIn("CUDA", st["message"])



class ResumeTest(BatchTest):
    def test_already_done_not_cut_again(self):
        files = batch.unprocessed(self.settings)
        batch.save_queue(self.settings, {"files": [str(f) for f in files], "done": [], "failed": []})
        ran = []
        r = batch.BatchRunner(self.settings, run=lambda p: ran.append(p.name) or 0)
        done = {"recordings": [{"path": str(files[0])}]}               # перший дорізався, поки бот перезапускався
        with mock.patch.object(tb, "load_job", return_value=done):
            r.start()
            r.thread.join(5)
        self.assertEqual(ran, [files[1].name])

    def test_waits_for_leftover_cli_job(self):
        self.p4.stop()
        try:
            with mock.patch.object(batch, "cli_job_running", return_value=True):
                self.assertTrue(batch.processing_busy(self.settings))
            with mock.patch.object(batch, "cli_job_running", return_value=False):
                self.assertFalse(batch.processing_busy(self.settings))
        finally:
            self.p4.start()


class ReplayBusyTest(unittest.TestCase):
    def test_replay_recording_blocks_batch(self):
        from unittest import mock
        from autocut.main import batch
        with mock.patch.object(batch, "read_status", create=True), \
             mock.patch("autocut.core.resolve_export.read_status", return_value={}), \
             mock.patch.object(batch, "cli_job_running", return_value=False), \
             mock.patch.object(batch, "replay_recording", return_value=True):
            self.assertTrue(batch.processing_busy({}))
        with mock.patch("autocut.core.resolve_export.read_status", return_value={}), \
             mock.patch.object(batch, "cli_job_running", return_value=False), \
             mock.patch.object(batch, "replay_recording", return_value=False):
            self.assertFalse(batch.processing_busy({}))
