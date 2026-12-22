"""wotlytics.com: розбір сторінки списку, фільтр, адреса, скачування, і сайт у боті (мережу підмінено)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from autocut.eu import replay_wotlytics as WL  # noqa: E402
from autocut.eu.replay_site import SiteError  # noqa: E402


def rec(rid, tank, tier, ttype, nation, dmg, assist=0, frags=2, mastery=4, ver="2.4.2.2"):
    return {"id": rid, "slug": f"{tank.lower()}-player-map-{rid}", "title": "Nice", "map_name": "Karelia",
            "player_name": "player", "tier": tier, "damage": dmg, "frags": frags, "assist": assist,
            "mark_of_mastery": mastery, "client_version": ver, "server": "EU", "xp": 1000,
            "tank": {"name": tank, "tier": tier, "type": ttype, "nation": nation}}


def page(results) -> str:
    """Сторінка як у Next.js: дані списку — в рядку self.__next_f.push([1,"…"]), розбитому на шматки."""
    payload = '5:["$","$L61",null,{"initialData":' + json.dumps({"count": 2, "next": None, "results": results}) + "}]"
    half = len(payload) // 2
    chunks = "".join(f"<script>self.__next_f.push([1,{json.dumps(p)}])</script>" for p in (payload[:half], payload[half:]))
    return f"<html><body><a href='/ru/replays/x/'>x</a>{chunks}</body></html>"


ITEMS = [rec(2873, "T-54", 9, "medium-tank", "ussr", 6241, frags=6),
         rec(2872, "Maus", 10, "heavy-tank", "germany", 9000, assist=500, mastery=3),
         rec(2871, "Bat", 10, "spg", "france", 2000, assist=100, mastery=0)]


class WotlyticsTest(unittest.TestCase):
    def test_parse_list(self):
        items = WL.parse_list(page(ITEMS))
        self.assertEqual([i["id"] for i in items], ["wl2873", "wl2872", "wl2871"])
        it = items[0]
        self.assertEqual((it["tank"], it["map"], it["damage"], it["kills"], it["mastery"], it["tier"], it["type"],
                          it["nation"], it["version"]),
                         ("T-54", "Karelia", 6241, 6, 4, 9, "medium-tank", "ussr", "2.4.2.2"))
        with self.assertRaises(SiteError):
            WL.parse_list("<html>інша сторінка</html>")

    def test_url_and_filter(self):
        self.assertEqual(WL.list_url({}, "recent"), "https://wotlytics.com/ru/replays/?server=EU")
        self.assertEqual(WL.list_url({"tier": ["10"], "type": ["3"]}, "damage", "2.4.2.2"),
                         "https://wotlytics.com/ru/replays/?server=EU&tier=10&type=heavy-tank&version=2.4.2&sort=damage")
        u = WL.list_url({"tier": ["9", "10"], "type": ["2", "3"]}, "recent", "2.4")   # кілька — фільтруємо самі
        self.assertEqual(u, "https://wotlytics.com/ru/replays/?server=EU")
        self.assertEqual(WL.page_url(u, 3), u + "&page=3")
        items = WL.parse_list(page(ITEMS))
        f = WL.filter_items(items, {"tier": ["9", "10"], "type": ["2", "3"], "mastery": ["4", "3"]})
        self.assertEqual([i["id"] for i in f], ["wl2873", "wl2872"])
        self.assertEqual([i["id"] for i in WL.filter_items(items, {"nation": ["1"]})], ["wl2872"])
        self.assertEqual([i["id"] for i in WL.filter_items(items, {"mastery": ["4"]})], ["wl2873"])

    def test_download_via_battle_page_not_api(self):
        replay = b"\x12\x32\x34\x11" + b"\0" * 100
        file_url = "https://sfo3.digitaloceanspaces.com/wotlytics-bucket/replays/2026/12/a.wotreplay"
        det = page([])[:-len("</body></html>")] + \
            f"<script>self.__next_f.push([1,{json.dumps(json.dumps({'file_url': file_url}))}])</script></body></html>"
        calls = []

        def getter(url, referer=""):
            calls.append(url)
            return det.encode() if url.endswith("/") else replay
        self.assertEqual(WL.download("t-54-player-map-2873", getter), replay)
        self.assertEqual(calls, ["https://wotlytics.com/ru/replays/t-54-player-map-2873/", file_url])
        self.assertFalse(any("/api/" in c for c in calls))                    # /api/ заборонено robots.txt
        with self.assertRaises(SiteError):
            WL.download("x", lambda url, referer="": b"<html>no file</html>")
        with self.assertRaises(SiteError):
            WL.download("../api", getter)


class WotlyticsBotTest(unittest.TestCase):
    def setUp(self):
        from tests.test_replays_bot import ReplaysBotTest
        self.base = ReplaysBotTest("test_menu_and_filter_buttons")
        self.base.setUp()
        self.rb, self.bot, self.settings, self.d = self.base.rb, self.base.bot, self.base.settings, self.base.d

    def tearDown(self):
        self.base.tearDown()

    def test_switch_site_list_and_download(self):
        from shorts import replay_state

        from tests.test_replays import FIRST, make_replay
        from tests.test_replays_bot import buttons
        self.rb.start = lambda manual: "ok"
        self.rb.show()
        self.assertIn("F|site", [b.get("callback_data") for b in buttons(self.bot.sent[-1][1])])
        toast = self.rb.on_callback({"message": {"message_id": 5, "text": "🎮"}}, "site")
        self.assertIn("wotlytics", toast)
        st = replay_state.effective(self.settings)
        self.assertEqual(st["site"], "wotlytics")
        self.rb.on_callback({"message": {"message_id": 5, "text": "🎮"}}, "s")       # сортування wotlytics
        self.assertEqual(replay_state.effective(self.settings)["wl_sort"], "damage")
        self.rb.show()
        text, markup = self.bot.sent[-1][:2]
        self.assertIn("Сайт: wotlytics.com (EU)", text)
        self.assertIn("Сортування: Шкода", text)
        url = next(b["url"] for b in buttons(markup) if "url" in b)
        self.assertTrue(url.startswith("https://wotlytics.com/ru/replays/?server=EU"))
        self.assertIn("sort=damage", url)
        replay_state.save(self.settings, {**replay_state.load(self.settings), "min_damage": 5000,
                                          "wr_sel": {"tier": ["9", "10"]}})
        with mock.patch.object(WL, "_get", create=True), \
                mock.patch.object(WL, "fetch_list", return_value=WL.parse_list(page(ITEMS))) as fl:
            self.rb.on_callback({"message": {"message_id": 6, "text": "🎮"}}, "list:2")
        self.assertEqual(fl.call_args[0][1], 2)
        text, markup = self.bot.sent[-1][:2]
        self.assertIn("Бої з wotlytics.com — сторінка 2", text)
        self.assertIn("сховано слабших за пороги: 1", text)                      # 2000 шкоди < 5000
        self.assertEqual([b.get("callback_data") for b in buttons(markup)][:2], ["F|dl:wl2873", "F|dl:wl2872"])
        good = make_replay(self.d / "g.bin", first=dict(FIRST, clientVersionFromXml="1.26.0.1")).read_bytes()
        with mock.patch.object(WL, "download", return_value=good) as dl:
            toast = self.rb.on_callback({"message": {"message_id": 7, "text": "📋 Бої"}}, "dl:wl2873")
        self.assertEqual(toast, "⬇ Скачано")
        self.assertEqual(dl.call_args[0][0], "t-54-player-map-2873")
        self.assertTrue(list((self.d / "replays").glob("wl_2873_*.wotreplay")))
        with mock.patch.object(WL, "download") as dl:                              # вдруге — без запиту
            self.assertEqual(self.rb.on_callback({"message": {}}, "dl:wl2873"), "✅ Уже скачано")
        dl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
