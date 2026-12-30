"""«👥 Опрацювати реплеї підписників»: схвалені на сайті → черга запису (без порогів), «Нарізка готова» на сайті."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import replays_bot  # noqa: E402
from autocut.eu import site_replays as SR  # noqa: E402
from shorts import replay_state  # noqa: E402
from tests.test_replays import RESULTS, make_replay  # noqa: E402
from tests.test_replays_bot import FakeBot  # noqa: E402


class SiteBot(FakeBot):
    def __init__(self, settings):
        super().__init__(settings)
        self.cfg = {"token": "x"}

    def send(self, text, markup=None, ttl="auto", silent=False, html=False):
        return super().send(text, markup, ttl, silent)


class SiteReplaysTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.settings = {"paths": {"work_dir": str(self.d / "work")}}
        self.p = mock.patch.object(replay_state, "work_dir", lambda s: Path(s["paths"]["work_dir"]))
        self.p.start()
        game = self.d / "game"
        game.mkdir()
        (game / "version.xml").write_text("<version.xml><version> v.1.26.0.1 #1234</version></version.xml>")
        replay_state.save(self.settings, {"game_dir": str(game), "replays_dir": str(self.d / "replays"),
                                          "min_damage": 9000, "version": "1.26", "version_v": 2})  # поріг вище бою
        self.bot = SiteBot(self.settings)
        self.rb = replays_bot.ReplaysBot(self.bot)
        self.rb.start = lambda manual: "ok"
        self.saved = []
        self.p2 = mock.patch("autocut.bot.telegram_bot.save_cfg", side_effect=lambda c: self.saved.append(dict(c)))
        self.p2.start()
        self.data = make_replay(self.d / "g.bin").read_bytes()
        weak = [dict(RESULTS[0], personal={"1": {"damageDealt": 900}})]
        self.weak = make_replay(self.d / "w.bin", results=weak).read_bytes()

    def tearDown(self):
        self.p.stop()
        self.p2.stop()
        self.tmp.cleanup()

    def items(self):
        return [{"id": "111-5", "url": "https://a.blob.vercel-storage.com/replays/a.wotreplay", "nick": "Sub1",
                 "tank": "Leopard 1"}]

    def test_key_created_and_help_when_site_refuses(self):
        with mock.patch.object(SR, "feed", side_effect=SR.KeyError_("no")):
            self.rb.process_subs()
        key = self.bot.cfg["site_key"]
        self.assertGreaterEqual(len(key), 24)
        self.assertEqual(self.saved[-1]["site_key"], key)
        self.assertIn("RIZAK_KEY", self.bot.sent[-1][0])
        self.assertIn(key, self.bot.sent[-1][0])
        with mock.patch.object(SR, "feed", side_effect=SR.KeyError_("no")):
            self.rb.process_subs()
        self.assertEqual(self.bot.cfg["site_key"], key)                 # ключ не міняється

    def test_approved_go_to_queue_without_thresholds_once(self):
        with mock.patch.object(SR, "feed", return_value=self.items()), \
             mock.patch.object(SR, "download", return_value=self.data):
            self.rb.process_subs()
            rp = self.d / "replays" / "sub_111-5.wotreplay"
            self.assertTrue(rp.exists())                                 # 7412 < порогу 9000 — все одно взято
            self.assertEqual(SR.rid_of(rp), "111-5")
            self.assertIn("у черзі 1", self.bot.sent[-1][0])
            self.rb.process_subs()                                       # другий раз — не дублюється
            self.assertIn("Нових схвалених", self.bot.sent[-1][0])

    def test_mark_cut_after_short(self):
        rp = self.d / "replays" / "sub_111-5.wotreplay"
        SR.remember(rp.parent, rp.stem, "111-5")
        self.bot.cfg["site_key"] = "k" * 32
        info = mock.Mock(path=str(rp))
        with mock.patch.object(SR, "mark_cut") as mc:
            self.rb.mark_site_cut(info)
            mc.assert_called_once_with(self.bot.cfg, "k" * 32, "111-5")
            self.rb.mark_site_cut(mock.Mock(path=str(rp.parent / "other.wotreplay")))   # не з сайту — нічого
            mc.assert_called_once()

    def test_download_only_from_site_storage(self):
        with self.assertRaises(RuntimeError):
            SR.download("https://evil.example.com/x.wotreplay")

    def test_button_in_menu(self):
        self.rb.show()
        cbs = [b.get("callback_data") for row in self.bot.sent[-1][1]["inline_keyboard"] for b in row]
        self.assertIn("F|subs", cbs)


if __name__ == "__main__":
    unittest.main()


class RecutTest(SiteReplaysTest):
    def _recorded(self, stem="sub_111-5"):
        rdir = self.d / "replays"
        rdir.mkdir(parents=True, exist_ok=True)
        rp = rdir / f"{stem}.wotreplay"
        rp.write_bytes(self.data)
        video = self.d / "rec.mkv"
        video.write_bytes(b"x")
        rp.with_suffix(".recorded").write_text(str(video), encoding="utf-8")
        rp.with_suffix(".json").write_text('{"player": "Sub1", "vehicle": "PTZ 78", "damage": 10096}', encoding="utf-8")
        SR.remember(rdir, stem, "111-5")
        poster = self.d / "poster_ready"
        (poster / "WoT").mkdir(parents=True, exist_ok=True)
        old = poster / "WoT" / f"replay_{stem}_short1.mp4"
        old.write_bytes(b"v")
        old.with_suffix(".json").write_text("{}", encoding="utf-8")
        return rp, old, poster

    def test_recut_button_under_ready_short_drops_old(self):
        rp, old, poster = self._recorded()
        got = []
        self.rb._retry_work = lambda st, cut_only: got.append(cut_only)
        with mock.patch("autocut.bot.telegram_bot.make_preview", side_effect=RuntimeError("no ffmpeg")), \
             mock.patch.object(SR, "mark_cut") as mc, \
             mock.patch("autocut.eu.replay_job.target_dir", return_value=poster):
            from autocut.eu.replay_meta import ReplayInfo
            self.rb.on_eu_short(old, ReplayInfo(path=str(rp), vehicle="PTZ 78", damage=10096))
            cbs = [b["callback_data"] for row in self.bot.sent[-1][1]["inline_keyboard"] for b in row]
            self.assertIn("F|eurc:0", cbs)
            toast = self.rb.on_callback({"message": {"message_id": 7}}, "eurc:0")
        self.rb.thread.join(2)
        self.assertEqual(toast, "✂ Нарізаю заново")
        self.assertEqual(got, [[rp]])                       # лише нарізка, без нового запису
        self.assertFalse(old.exists())                      # старий шортс — з черги Poster
        self.assertFalse(old.with_suffix(".json").exists())
        mc.assert_not_called()                              # без ключа на сайт не стукаємо

    def test_subs_screen_lists_recorded_with_recut(self):
        rp, old, poster = self._recorded()
        got = []
        self.rb._retry_work = lambda st, cut_only: got.append(cut_only)
        self.rb.show_subs()
        text, markup = self.bot.sent[-1][:2]
        self.assertIn("PTZ 78", text)
        cbs = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
        self.assertEqual(cbs[0], "F|subs")
        with mock.patch("autocut.eu.replay_job.target_dir", return_value=poster):
            self.rb.on_callback({"message": {"message_id": 8}}, cbs[1][2:])
        self.rb.thread.join(2)
        self.assertEqual(got, [[rp]])
        self.assertFalse(old.exists())

    def test_main_menu_button(self):
        from autocut.bot import telegram_bot as tb
        self.assertEqual(tb.Bot.MENU_CMDS["👥 Реплеї підписників"], "/subs")
        from autocut.bot.access import OWNER_CMDS
        self.assertIn("/subs", OWNER_CMDS)


class RerecordTest(RecutTest):
    def test_subs_screen_rerecord(self):
        rp, old, poster = self._recorded()
        got = []
        self.rb._retry_work = lambda st, cut_only: got.append(cut_only)
        self.rb.show_subs()
        cbs = [b["callback_data"] for row in self.bot.sent[-1][1]["inline_keyboard"] for b in row]
        rr = [c for c in cbs if c.startswith("F|srr:")]
        self.assertEqual(len(rr), 1)
        with mock.patch("autocut.eu.replay_job.target_dir", return_value=poster):
            toast = self.rb.on_callback({"message": {"message_id": 9}}, rr[0][2:])
        self.rb.thread.join(2)
        self.assertEqual(toast, "🎥 Записую заново")
        self.assertEqual(got, [[]])                         # не «лише нарізка» — гра запише бій заново
        self.assertFalse(rp.with_suffix(".recorded").exists())
        self.assertFalse(old.exists())


class CamReportTest(SiteReplaysTest):
    def test_sends_frame_when_camera_not_fixed(self):
        import os
        from autocut.eu.replay_record import cam_frame_path
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            p = cam_frame_path("sub_1-1")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"jpg")
            self.bot.api = mock.Mock()
            self.bot.cid = 42
            self.rb.cam_report(Path("sub_1-1.wotreplay"), "cam", "skip", "напис не розпізнано")
            args = self.bot.api.send_file.call_args
            self.assertEqual(args[0][:2], ("sendPhoto", "photo"))
            self.assertIn("не зафіксувалась", args[1]["caption"])
            self.bot.api.reset_mock()
            self.rb.cam_report(Path("sub_1-1.wotreplay"), "cam", "done", "від гравця")
            self.bot.api.send_file.assert_not_called()
        finally:
            os.chdir(cwd)
