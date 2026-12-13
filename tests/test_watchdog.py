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
        args = calls[-1]
        self.assertIn("/Create", args)
        tr = args[args.index("/TR") + 1]
        self.assertTrue(tr.endswith("telegram_bot.py\" --watchdog"))
        self.assertEqual(args[args.index("/MO") + 1], str(watchdog.EVERY_MIN))

    def test_not_windows_noop(self):
        with mock.patch.object(watchdog.os, "name", "posix"):
            self.assertFalse(watchdog.ensure(True))


if __name__ == "__main__":
    unittest.main()
