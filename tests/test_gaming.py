"""Рішення користувача 29.12: поки він грає — Різак нічого не обробляє (пауза, а не скасування)."""
import unittest
from unittest import mock

from autocut.core import gaming
from autocut.core.pipeline import Progress


class GamingTest(unittest.TestCase):
    def setUp(self):
        gaming._cache.update(at=0.0, value=False)
        gaming.configure({})

    def tearDown(self):
        gaming._cache.update(at=0.0, value=False)

    def test_user_playing_not_our_replay(self):
        with mock.patch.object(gaming, "_game_process_running", return_value=True), \
                mock.patch.object(gaming, "_our_replay_recording", return_value=False):
            self.assertTrue(gaming.user_playing(fresh=True))
        with mock.patch.object(gaming, "_game_process_running", return_value=True), \
                mock.patch.object(gaming, "_our_replay_recording", return_value=True):
            self.assertFalse(gaming.user_playing(fresh=True))      # гру відкрив сам Різак (запис реплею)
        with mock.patch.object(gaming, "_game_process_running", return_value=True):
            self.assertFalse(gaming.user_playing({"gaming": {"pause_processing": False}}, fresh=True))

    def test_progress_waits_until_game_closed(self):
        states = iter([True, True, False])
        stages = []
        p = Progress(callback=lambda st, f: stages.append(st))
        p.stage = "Рендер"
        with mock.patch.object(gaming, "_game_process_running", side_effect=lambda: next(states)), \
                mock.patch.object(gaming, "_our_replay_recording", return_value=False), \
                mock.patch.object(gaming, "WAIT_STEP_S", 0), mock.patch.object(gaming, "CHECK_EVERY_S", 0):
            p.report(0.5)
        self.assertTrue(any("Пауза — йде гра" in s for s in stages))
        self.assertEqual(stages[-1], "Рендер")

    def test_no_game_no_wait(self):
        p = Progress()
        with mock.patch.object(gaming, "_game_process_running", return_value=False):
            p.report(0.1)
            self.assertEqual(gaming.wait_while_playing(), 0.0)


if __name__ == "__main__":
    unittest.main()


class FfmpegRunWaitsTest(unittest.TestCase):
    def test_ffmpeg_not_started_while_playing(self):
        from autocut.core import media
        calls = []
        with mock.patch.object(gaming, "wait_while_playing", side_effect=lambda *a, **k: calls.append("wait")), \
                mock.patch.object(media.subprocess, "run", return_value=mock.Mock(returncode=0)):
            media.run(["C:/ffmpeg/bin/ffmpeg.exe", "-version"])
            media.run(["ffprobe", "-version"])
        self.assertEqual(calls, ["wait"])                  # ffprobe (мить) — без очікування
