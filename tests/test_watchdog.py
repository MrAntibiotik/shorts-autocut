import socket
import sys
import unittest
from unittest import mock

from autocut.bot import telegram_bot, watchdog


class WatchdogTest(unittest.TestCase):
    def test_watchdog_run_exits_quietly_when_bot_runs(self):
        held = socket.socket()
        try:
            held.bind(("127.0.0.1", telegram_bot.LOCK_PORT))
            held.listen(1)
        except OSError:
            self.skipTest("порт бота зайнятий")
        try:
            with mock.patch.object(sys, "argv", ["telegram_bot.py", "--watchdog"]), \
                 mock.patch.object(telegram_bot, "setup_logging") as sl, \
                 mock.patch.object(telegram_bot, "Bot") as bot:
                self.assertEqual(telegram_bot.main(), 0)
            sl.assert_not_called()                 # без нового файлу журналу щогодини
            bot.assert_not_called()
        finally:
            held.close()

    def test_task_command(self):
        calls = []
        with mock.patch.object(watchdog.os, "name", "nt"), \
             mock.patch.object(watchdog, "_schtasks", side_effect=lambda *a: calls.append(a) or
                               mock.Mock(returncode=0)):
            self.assertTrue(watchdog.ensure(True))
        every, logon = calls[-2], calls[-1]
        self.assertIn("/Create", every)
        tr = every[every.index("/TR") + 1]
        self.assertTrue(tr.endswith("telegram_bot.py\" --watchdog"))
        self.assertEqual(every[every.index("/SC") + 1], "HOURLY")
        self.assertEqual(every[every.index("/MO") + 1], "6")              # раз на 6 годин
        self.assertEqual(logon[logon.index("/SC") + 1], "ONLOGON")          # одразу після входу у Windows
        self.assertIn("--delay 30", logon[logon.index("/TR") + 1])

    def test_autostart_respects_user_off(self):
        with mock.patch.object(watchdog.os, "name", "nt"), \
             mock.patch.object(telegram_bot, "load_cfg", return_value={"token": "x", "autostart_off": True}), \
             mock.patch.object(watchdog, "ensure") as ens, mock.patch.object(watchdog, "make_lnk") as lnk:
            watchdog.ensure_autostart()
        ens.assert_not_called()
        lnk.assert_not_called()
        with mock.patch.object(watchdog.os, "name", "nt"), \
             mock.patch.object(telegram_bot, "load_cfg", return_value={"token": "x"}), \
             mock.patch.object(watchdog, "STARTUP_LNK", mock.Mock(exists=lambda: False)), \
             mock.patch.object(watchdog, "ensure") as ens, mock.patch.object(watchdog, "make_lnk") as lnk:
            watchdog.ensure_autostart()
        ens.assert_called_once_with(True)
        lnk.assert_called_once()

    def test_highlight_title_like_shorts(self):
        from autocut.main.highlights import poster_texts
        t = poster_texts({}, {"damage_total": 7412, "assist_total": 900, "tank": "Victorious"})
        self.assertEqual(t["title"], "Victorious — 7 412 шкоди")
        self.assertEqual(poster_texts({}, {"damage_total": 1000, "assist_total": 6100})["title"], "6 100 засвіту")

    def test_not_windows_noop(self):
        with mock.patch.object(watchdog.os, "name", "posix"):
            self.assertFalse(watchdog.ensure(True))


if __name__ == "__main__":
    unittest.main()
