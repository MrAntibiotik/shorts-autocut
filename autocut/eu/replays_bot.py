"""Реплеї в Telegram-боті автонарізки (кнопка «🇬🇧 EU: реплеї»).

• Фільтр сайту wot-record.com кнопками: рівень, тип, майстерність, нації, сортування, мінімальна шкода.
  Кнопка «🌐 Відкрити підбірку» відкриває сайт з цим фільтром прямо на телефоні.
• Реплей, скачаний на телефоні, просто перешліть боту файлом (.wotreplay) — бот перевірить його
  (версія гри, бій дограно, шкода/фраги) і покладе в чергу на ПК.
• «🎬 Записати зібрані» — запис через гру й OBS на ПК, нарізка, передача в Poster EN-каналу.
  Або сам, коли нових реплеїв не було N хв (як у вкладці).
Фільтр і налаштування — спільні з вкладкою «🇬🇧 EU: реплеї» (work/replays_state.json).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

from autocut.eu.replay_filter import build_url, load_filters
from autocut.eu import replay_wotlytics as WL
from autocut.eu.replay_state import Busy, busy, cta_text, effective, load, save

log = logging.getLogger("replays")

TIERS = ["5", "6", "7", "8", "9", "10", "11"]
TYPES = [("1", "ЛТ"), ("2", "СТ"), ("3", "ТТ"), ("4", "ПТ"), ("5", "САУ")]
MASTERY = [("4", "Ace"), ("3", "I"), ("2", "II"), ("1", "III")]
QUICK = {"min_damage": [0, 3000, 4000, 5000, 6000, 8000], "min_assist": [0, 2000, 3000, 4000, 5000, 7000]}
LIMIT_NAMES = {"min_damage": "шкоду", "min_assist": "засвіт (асист)"}


def parse_number(text: str) -> int | None:
    """«5500», «5 500», «5.5k», «7к» → число (0…30000); інше — None."""
    t = (text or "").strip().lower().replace(" ", "").replace("\u00a0", "")
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([kк])?", t)
    if not m:
        return None
    num = m.group(1).replace(",", ".")
    if m.group(2):
        v = float(num) * 1000
    elif "." in num:       # «5.500» — тисячі через крапку
        whole, frac = num.split(".")
        if len(frac) != 3:
            return None
        v = float(whole + frac)
    else:
        v = float(num)
    return int(round(v)) if 0 <= v <= 30000 else None


def fmt_n(v: int) -> str:
    return f"{int(v):,}".replace(",", " ")
NATION_SHORT = {"0": "СРСР", "1": "Німеччина", "2": "США", "3": "Китай", "4": "Франція", "5": "Британія",
                "6": "Японія", "7": "Чехословаччина", "8": "Швеція", "9": "Польща", "10": "Італія"}
MAX_FILE = 20 * 1024 * 1024        # Bot API віддає файли до 20 МБ (реплеї — 1–5 МБ)


SITES = {"wot-record": "wot-record.com", "wotlytics": "wotlytics.com (EU)"}


def is_wl(st: dict) -> bool:
    return st.get("site") == "wotlytics"


def _toggle(lst: list, v: str) -> list:
    return [x for x in lst if x != v] if v in lst else lst + [v]


class ReplaysBot:
    def __init__(self, bot):
        self.bot = bot
        self.settings = bot.settings
        self.view = "main"
        self.thread: threading.Thread | None = None
        self.last_received = 0.0
        self.awaiting: str | None = None     # «min_damage» / «min_assist» — чекаємо число від вас
        self.cancel = threading.Event()      # «⏹ Зупинити запис»
        self.hold_until = 0.0                # після помилки — пауза автозапуску черги (щоб не засипати помилками)
        self.user_stopped = False            # натиснули «⏹» — автозапуск лише після «🎬» або нового реплею
        self.listing: dict = {}              # останній список боїв: {"page", "items", "url", "hidden"}
        self.got: set[str] = set()           # номери реплеїв, скачаних зі списку (перевіряється за файлами)
        from autocut.eu.replay_cards import Cards
        self.cards = Cards(bot)              # живі картки: етапи від скачування до публікації

    # -------------------------------------------------------------- стан
    def cleanup_records(self, st: dict, now: float | None = None) -> bool:
        """Раз на keep_records_days днів (типово 3) видаляє записи реплеїв, старші за цей термін.
        Час останнього прибирання — у replays_state.json, тож перезапуск бота відлік не скидає.
        Під час запису не прибирає — дочекається, поки запис закінчиться."""
        days = float(st.get("keep_records_days", 3) or 0)
        now = now or time.time()
        if days <= 0 or now - float(st.get("last_records_cleanup") or 0) < days * 86400:
            return False
        if self.recording_now():
            return False
        self.update(last_records_cleanup=now)
        try:
            from autocut.eu.replay_job import cleanup_recordings
            from autocut.eu.replay_record import default_record_dir
            cleanup_recordings(Path(st.get("record_dir") or default_record_dir()), days, now=now)
        except Exception as e:  # noqa: BLE001
            log.warning("Прибирання записів реплеїв: %s", e)
        return True

    def state(self) -> dict:
        return effective(self.settings)

    def update(self, **changes) -> None:
        save(self.settings, {**load(self.settings), **changes})

    def client_version(self, st: dict) -> tuple:
        from autocut.eu.replay_record import client_version
        return client_version(Path(st["game_dir"]))

    def version_info(self, st: dict) -> tuple[str, tuple, str]:
        """(«2.4», кортеж для перевірки, звідки): вибрана → ваша гра → найновіша."""
        from autocut.eu.replay_filter import effective_version
        # за замовчуванням — завжди найновіша версія з сайту (версія гри — лише для попередження)
        return effective_version(st.get("version") or "", (), replays_dir=st["replays_dir"])

    def version(self, st: dict) -> str:
        return self.version_info(st)[0]

    def selection(self, st: dict) -> dict:
        from autocut.eu.replay_filter import latest_version, site_knows
        sel = {k: list(v) for k, v in (st.get("wr_sel") or {}).items()}
        ver = self.version(st)
        if ver and not site_knows(ver) and latest_version(replays_dir=st["replays_dir"]) not in ("", ver):
            ver = ""          # версії немає на сайті — без неї в адресі (інакше сайт падає з помилкою 500)
        sel["version"] = [ver] if ver else []
        return sel

    def pending(self, st: dict) -> int:
        from autocut.eu.replay_job import pending_replays
        try:
            return len(pending_replays(Path(st["replays_dir"])))
        except OSError:
            return 0

    # -------------------------------------------------------------- меню
    def text(self, st: dict) -> str:
        sel = st.get("wr_sel") or {}
        parts = []
        if sel.get("tier"):
            parts.append("рівень " + ", ".join(sorted(sel["tier"], key=int)))
        if sel.get("type"):
            parts.append(" ".join(dict(TYPES).get(t, t) for t in sel["type"]))
        if sel.get("mastery"):
            parts.append("майстерність " + " ".join(dict(MASTERY).get(m, m) for m in sel["mastery"]))
        if sel.get("nation"):
            parts.append(", ".join(NATION_SHORT.get(n, n) for n in sel["nation"]))
        if sel.get("tank"):
            parts.append(f"танків: {len(sel['tank'])}")
        if sel.get("map"):
            parts.append(f"карт: {len(sel['map'])}")
        ver = self.version(st)
        state = ("⏺ Зараз іде запис/нарізка на ПК" if (self.thread and self.thread.is_alive()) or
                 busy(Path(st["replays_dir"])) else f"Зібрано до запису: {self.pending(st)}")
        idle = int(st.get("idle_min") or 0)
        md, ma = int(st.get("min_damage") or 0), int(st.get("min_assist") or 0)
        limits = " або ".join(x for x in ((f"шкода від {fmt_n(md)}" if md else ""),
                                           (f"засвіт від {fmt_n(ma)}" if ma else "")) if x) or "будь-які"
        from autocut.eu.replay_filter import latest_version, site_knows
        src = self.version_info(st)[2]
        newest = latest_version(replays_dir=st["replays_dir"])
        no_game = ""
        cv = self.client_version(st)
        game_ver = f"{cv[0]}.{cv[1]}" if len(cv) >= 2 else ""
        if game_ver and ver and game_ver != ver:
            no_game += (f"⚠️ Ваша гра — {game_ver}, а реплеї — {ver}: реплеї іншої версії гра не відкриває. "
                        "Оновіть гру (або виберіть свою версію у вкладці «🇬🇧 EU: реплеї»).\n")
        if ver and src != "найновіша" and not site_knows(ver) and newest and newest != ver:
            no_game += (f"⚠️ {'Ваша гра' if src == 'ваша гра' else 'Вибрана версія'} — {ver}, а на сайті такої версії "
                        f"немає (найновіша там {newest}). Список показую без фільтра версії; реплеї з сайту у вашій грі "
                        "можуть не відкритися — бот відхилятиме їх як «інша версія гри».\n")
        return ("🎮 Шортси з реплеїв → основний канал (YouTube, Instagram…) через Poster\n\n"
                f"Фільтр: {' · '.join(parts) or 'усі бої'}\n"
                f"Сайт: {SITES.get(st.get('site') or 'wot-record', st.get('site'))}\n"
                f"Сортування: {self.sort_label(st)} · версія: "
                f"{ver + ' (' + self.version_info(st)[2] + ')' if ver else 'будь-яка'}\n"
                f"Беру бої: {limits}\n"
                f"{no_game}"
                f"{state}\n\n"
                "Як: 🌐 Відкрити підбірку → скачайте реплей → перешліть файл сюди "
                "(або скачайте на ПК — вкладка забере з «Завантажень»). "
                + (f"Запис почнеться сам через {idle} хв без нових реплеїв або кнопкою." if idle else
                   "Запис — кнопкою «🎬 Записати зібрані»."))

    def sort_label(self, st: dict) -> str:
        if is_wl(st):
            return dict(WL.SORTS).get(st.get("wl_sort") or "recent", "Нові")
        sorts = {o["value"]: o["label"] for o in load_filters().get("sorts", [])}
        return sorts.get(st.get("sort") or "date", st.get("sort") or "Нові")

    def markup(self, st: dict) -> dict:
        sel = st.get("wr_sel") or {}

        def b(label, data, on=False):
            return {"text": ("✓" if on else "") + label, "callback_data": f"F|{data}"}  # коротко — щоб не обрізалось

        if self.view == "nation":
            nats = [o["value"] for o in load_filters().get("nation", [])]
            rows, row = [], []
            for n in nats:
                row.append(b(NATION_SHORT.get(n, n), f"n:{n}", n in (sel.get("nation") or [])))
                if len(row) == 3:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            rows.append([b("⬅ Готово", "v:main")])
            return {"inline_keyboard": rows}
        sort_label = self.sort_label(st)
        n_nat = len(sel.get("nation") or [])
        md, ma = int(st.get("min_damage") or 0), int(st.get("min_assist") or 0)
        rows = [
            [b(t, f"t:{t}", t in (sel.get("tier") or [])) for t in TIERS],
            [b(lbl, f"y:{v}", v in (sel.get("type") or [])) for v, lbl in TYPES],
            [b(lbl, f"m:{v}", v in (sel.get("mastery") or [])) for v, lbl in MASTERY],
            [b(f"🌍 Нації{f' ({n_nat})' if n_nat else ''}", "v:nation"), b(f"↕ {sort_label}", "s")],
            [b(f"💥 Шкода від {fmt_n(md) if md else '—'}", "ask:min_damage"),
             b(f"🔦 Засвіт від {fmt_n(ma) if ma else '—'}", "ask:min_assist")],
            [b(f"🌐 Сайт: {'wotlytics' if is_wl(st) else 'wot-record'}", "site")],
            [b("👥 Опрацювати реплеї підписників", "subs")],
            [b("📋 Бої за фільтром", "list:1"),
             {"text": "🌐 Відкрити на сайті", "url": self.list_url(st)}],
            [b(f"🎬 EU: записати й нарізати зібрані ({self.pending(st)})", "go")],
            *([[b(f"♻ Не вдалися ({n_bad}) — повторити", "probs")]] if (n_bad := self.n_problems(st)) else []),
            [b("🔄 Оновити цей екран", "ref"), b("♻ Скинути фільтр", "r")],
        ]
        return {"inline_keyboard": rows}

    def show(self):
        st = self.state()
        self.view = "main"
        self.bot.send(self.text(st), self.markup(st))
        if not busy(Path(st["replays_dir"])):          # під час запису «доганяє» сам цикл запису
            from autocut.eu.replay_job import ReplayJobOptions
            jopts = ReplayJobOptions(replays_dir=Path(st["replays_dir"]),
                                     publish_dir=Path(st["publish_dir"]) if str(st.get("publish_dir") or "").strip()
                                     else None, cta_text=cta_text(st), credit_author=bool(st.get("credit", True)))
            threading.Thread(target=self.catch_up, args=(jopts,), daemon=True, name="replays-catch-up").start()

    def redraw(self, msg: dict):
        if hasattr(self.bot, "chat"):
            self.bot.chat.touch(msg.get("message_id"))          # з екраном реплеїв працюють — не прибирати
        st = self.state()
        try:
            self.bot.api.call("editMessageText", chat_id=self.bot.owner, message_id=msg["message_id"],
                              text=self.text(st), reply_markup=self.markup(st), disable_web_page_preview=True)
        except RuntimeError as e:
            if "not modified" not in str(e):
                raise

    def on_callback(self, cq: dict, key: str) -> str | None:
        """Кнопки фільтра. Повертає текст спливаючого повідомлення."""
        st = self.state()
        sel = {k: list(v) for k, v in (st.get("wr_sel") or {}).items()}
        msg = cq.get("message") or {}
        kind, _, val = key.partition(":")
        toast = None
        if kind in ("t", "y", "m", "n"):
            field = {"t": "tier", "y": "type", "m": "mastery", "n": "nation"}[kind]
            sel[field] = _toggle(sel.get(field) or [], val)
            if field in ("tier", "type", "nation"):
                sel.pop("tank", None)          # вибрані у вкладці танки могли вже не підходити
            self.update(wr_sel=sel)
        elif kind == "v":
            self.view = val or "main"
        elif kind == "site":
            self.update(site="wot-record" if is_wl(st) else "wotlytics")
            self.listing = {}
            toast = "Сайт: " + ("wot-record.com" if is_wl(st) else "wotlytics.com (сервер EU)")
        elif kind == "s" and is_wl(st):
            keys = [k for k, _ in WL.SORTS]
            cur = st.get("wl_sort") or "recent"
            self.update(wl_sort=keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0])
        elif kind == "s":
            sorts = [o["value"] for o in load_filters().get("sorts", [])] or ["date"]
            cur = st.get("sort") or "date"
            self.update(sort=sorts[(sorts.index(cur) + 1) % len(sorts)] if cur in sorts else sorts[0])
        elif kind == "ask" and val in QUICK:
            self.awaiting = val
            cur = int(st.get(val) or 0)
            quick = [{"text": ("✓" if v == cur else "") + (fmt_n(v) if v else "без порогу"),
                      "callback_data": f"F|set:{val}={v}"} for v in QUICK[val]]
            self.bot.send(f"✍️ Напишіть мінімальну {LIMIT_NAMES[val]} числом — напр. 5500 або 5.5k "
                          f"(зараз: {fmt_n(cur) if cur else 'без порогу'}). Або виберіть:",
                          {"inline_keyboard": [quick[:3], quick[3:]]})
            return None
        elif kind == "set":
            field, _, num = val.partition("=")
            if field in QUICK and num.isdigit():
                self.update(**{field: int(num)})
                self.awaiting = None
                if msg and "Напишіть мінімальну" in (msg.get("text") or ""):
                    self.bot.delete_msg(msg.get("message_id"))     # підказку прибираємо, показуємо меню знову
                    self.show()
                    return f"{LIMIT_NAMES[field].capitalize()} від {fmt_n(int(num))}" if int(num) else "Без порогу"
        elif kind == "eudel":                    # «🗑 Не публікувати» під готовим шортсом EU
            return self.drop_eu_short(val, msg)
        elif kind in ("eurc", "eurr"):           # «✂ Нарізати / 🎥 Записати заново» під готовим шортсом
            return self.recut_eu_short(val, msg, "recut" if kind == "eurc" else "rerec")
        elif kind in ("src", "srr"):             # «✂» / «🎥 Записати заново» на екрані «👥 Реплеї підписників»
            stem = (getattr(self, "redo", {}) or {}).get(val)
            st = self.state()
            if stem and not ((self.thread and self.thread.is_alive())
                             or busy(Path(st["replays_dir"]), own_running=False)):
                self.bot.delete_msg(msg.get("message_id"))
                self.drop_poster_copies(stem)
            return self.redo_replay("recut" if kind == "src" else "rerec", val)
        elif kind == "probs":                    # «♻ Не вдалися» — список із причинами
            self.show_problems()
            return None
        elif kind == "again":                    # «🔁» — повторити один (номер) або всі («*»)
            self.bot.delete_msg(msg.get("message_id"))
            return self.retry_problems(val)
        elif kind in ("recut", "rerec"):         # реплей надіслали вдруге — «✂ Нарізати / 🎥 Записати заново»
            self.bot.delete_msg(msg.get("message_id"))
            return self.redo_replay(kind, val)
        elif kind == "retry":                    # «🔁 Перезапустити запис» під помилкою чи «завис»
            self.bot.delete_msg(msg.get("message_id"))
            return self.restart(val)
        elif kind == "skip":
            self.bot.delete_msg(msg.get("message_id"))
            return "⏭ Пропущено — реплей не записуватиметься (повернути: «🎬 Записати зібрані»)"
        elif kind == "list":
            return self.show_list(int(val or 1), msg if "📋 Бої" in (msg.get("text") or "") else None)
        elif kind == "dl":
            return self.download(val, msg)
        elif kind == "r":
            self.update(wr_sel={}, sort="date", wl_sort="recent", min_damage=0, min_assist=0)
            toast = "♻ Фільтр скинуто"
        elif kind == "go":
            toast = self.start(manual=True)
        elif kind == "subs":
            threading.Thread(target=self.process_subs, daemon=True, name="subs-replays").start()
            return "👥 Забираю з сайту схвалені реплеї підписників…"
        elif kind == "stop":
            return self.stop()
        if msg:
            self.redraw(msg)
        return toast

    def on_text(self, text: str) -> bool:
        """Число після «💥 Шкода від» / «🔦 Засвіт від». True — повідомлення оброблено."""
        if not self.awaiting:
            return False
        v = parse_number(text)
        if v is None:
            self.bot.send("Не схоже на число. Напишіть, напр., 5500 або 5.5k (0 — без порогу).")
            return True
        field, self.awaiting = self.awaiting, None
        self.update(**{field: v})
        self.show()
        return True

    # -------------------------------------------------------------- файли реплеїв
    def on_document(self, m: dict, by: str = "") -> None:
        """Файл реплею в чаті. by — ім'я адміна, якщо надіслав не власник (картка й запис — у чаті власника)."""
        doc = m.get("document") or {}
        name = str(doc.get("file_name") or "replay.wotreplay")
        if not name.lower().endswith(".wotreplay"):
            self.bot.send("Це не реплей. Надішліть файл .wotreplay (скачаний з wot-record.com).")
            return
        if int(doc.get("file_size") or 0) > MAX_FILE:
            self.bot.send("Файл завеликий для Telegram-бота (понад 20 МБ). Скачайте його на ПК — "
                          "вкладка «🇬🇧 EU: реплеї» забере з «Завантажень».")
            return
        info_ = self.bot.api.call("getFile", file_id=doc["file_id"])
        url = self.bot.api.base.replace("/bot", "/file/bot", 1) + info_["file_path"]
        with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 — адреса Telegram
            data = r.read()
        self.accept(name, data, by=by)

    def _owner_chat(self, by: str):
        """Від адміна — картка етапів і кнопки запису йдуть власнику (адміну — коротке «прийнято»)."""
        import contextlib
        as_chat = getattr(self.bot, "as_chat", None)
        return as_chat(self.bot.owner) if by and as_chat else contextlib.nullcontext()

    def accept(self, name: str, data: bytes, by: str = "", limits: bool = True) -> bool:
        """Перевіряє реплей (версія, дограно, пороги) і кладе в чергу. True — прийнято.
        limits=False — без порогів шкоди / фрагів / засвіту (реплей уже схвалено вручну, напр. на сайті)."""
        st = self.state()
        replays_dir = Path(st["replays_dir"])
        replays_dir.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^\w\-]+", "_", Path(name).stem)[:80] or f"tg_{int(time.time())}"
        target = replays_dir / f"{stem}.wotreplay"
        if target.with_suffix(".failed").exists() and target.exists():   # раніше не вдався — ще раз
            target.with_suffix(".failed").unlink(missing_ok=True)
            self.bot.send(f"🔁 «{name}» раніше не записався — ставлю в чергу ще раз.")
            if st.get("instant", True) and not ((self.thread and self.thread.is_alive()) or busy(replays_dir)):
                self.start(manual=False)
            return True
        if not target.exists():                 # реплей видалили — службові залишки теж прибрати
            for ext in (".recorded", ".failed", ".json", ".part"):
                target.with_suffix(ext).unlink(missing_ok=True)
        if target.exists():
            self.offer_redo(target, name)
            return True
        tmp = replays_dir / f"{stem}.part"
        tmp.write_bytes(data)
        from autocut.eu.replay_download import ImportOptions, check_replay
        opts = ImportOptions(src=replays_dir, dest=replays_dir, client_version=self.version_info(st)[1],
                             min_damage=int(st.get("min_damage") or 0) if limits else 0,
                             min_kills=int(st.get("min_kills") or 0) if limits else 0,
                             min_assist=int(st.get("min_assist") or 0) if limits else 0)
        info, why = check_replay(tmp, opts)
        if why:
            tmp.unlink(missing_ok=True)
            self.bot.send(f"✖ {name}: не беру — {why}.")
            return False
        tmp.replace(target)
        info.path = str(target)
        target.with_suffix(".json").write_text(json.dumps(info.to_dict(), ensure_ascii=False, indent=1),
                                               encoding="utf-8")
        mine = bool(self.thread and self.thread.is_alive())
        foreign = not mine and busy(replays_dir, own_running=False)    # залишки обірваного запису знімаються
        running = mine or foreign
        ahead = self.pending(st) - 1
        queue = ("чекає: запис іде з вкладки «🇬🇧 EU: реплеї» на ПК — почнеться, щойно та закінчить "
                 "(або «⏹ Зупинити запис»)" if foreign else
                 f"у черзі на запис, перед ним: {ahead}" if running and ahead > 0 else
                 "чекає, доки закінчиться запис іншого бою" if running else "")
        self.user_stopped = False            # новий реплей — знову можна автоматично
        if by:
            self.bot.send(f"✅ «{name}» прийнято — у черзі на запис. Шортс прийде на перевірку, як завжди.")
        with self._owner_chat(by):
            if by:
                self.bot.send(f"📥 Реплей від адміна {by}: «{name}».")
            self.cards.create(stem, info, version=info.version, queue=queue)   # жива картка етапів
            if st.get("instant", True):        # одразу: OBS → запис → нарізка → Poster
                if not running:
                    self.start(manual=False)
                return True
            self.last_received = time.time()
            idle = int(st.get("idle_min") or 0)
            n = self.pending(st)
            self.bot.send(f"У черзі на запис: {n}."
                          + (f" Запис почнеться сам через {idle} хв без нових реплеїв." if idle else ""),
                          {"inline_keyboard": [[{"text": f"🎬 Записати зібрані ({n})", "callback_data": "F|go"}]]})
        return True

    # -------------------------------------------------------------- список боїв з сайту (на ваше натискання)
    def passes(self, it: dict, st: dict) -> bool:
        """Пороги «шкода від X або засвіт від Y» — ті самі, що для файлів."""
        md, ma = int(st.get("min_damage") or 0), int(st.get("min_assist") or 0)
        if ma > 0:
            return (md > 0 and it["damage"] >= md) or it["assist"] >= ma
        return it["damage"] >= md

    def list_url(self, st: dict) -> str:
        if is_wl(st):            # версію — лише вибрану вами (найновішу wot-record сайт може ще не мати)
            return WL.list_url(st.get("wr_sel") or {}, st.get("wl_sort") or "recent", st.get("version") or "")
        return build_url(self.selection(st), sort=st.get("sort") or "date")

    def has(self, rid: str) -> bool:
        """Чи є реплей у папці реплеїв зараз (видалили файл — можна скачати знову)."""
        d = Path(self.state()["replays_dir"])
        mask = f"wl_{rid[2:]}_*.wotreplay" if rid.startswith("wl") else f"wr_{rid}_*.wotreplay"
        found = any(d.glob(mask)) if d.is_dir() else False
        if not found:
            self.got.discard(rid)
        return found

    def list_text(self) -> str:
        L = self.listing
        from autocut.eu.replay_site import line
        lines = [f"📋 Бої з {L.get('site') or 'wot-record.com'} — сторінка {L['page']}"]
        if L["hidden"]:
            lines.append(f"(сховано слабших за пороги: {L['hidden']})")
        lines.append("")
        for n, it in enumerate(L["items"], 1):
            mark = "✅" if self.has(it["id"]) else f"{n}."
            title = f" — «{it['title'][:40]}»" if it["title"] else ""
            lines.append(f"{mark} {line(it)}{title}")
        if not L["items"]:
            lines.append("На цій сторінці немає боїв під ваші пороги — гляньте «➡ Далі».")
        lines += ["", "⬇ N — скачати бій N і поставити в чергу на запис."]
        return "\n".join(lines)

    def list_markup(self) -> dict:
        L = self.listing
        btns = [{"text": ("✅" if self.has(it["id"]) else "⬇") + str(n), "callback_data": f"F|dl:{it['id']}"}
                for n, it in enumerate(L["items"], 1)]
        rows = [btns[i:i + 5] for i in range(0, len(btns), 5)]
        nav = []
        if L["page"] > 1:
            nav.append({"text": "⬅ Назад", "callback_data": f"F|list:{L['page'] - 1}"})
        nav.append({"text": "➡ Далі", "callback_data": f"F|list:{L['page'] + 1}"})
        rows.append(nav)
        st = self.state()
        rows.append([{"text": f"🎬 Записати зібрані ({self.pending(st)})", "callback_data": "F|go"},
                     {"text": "🌐 На сайті", "url": self.list_url(st)}])
        return {"inline_keyboard": rows}

    def show_list(self, page: int, msg: dict | None) -> str | None:
        """Одна сторінка списку з сайту — лише на ваше натискання (один запит)."""
        from autocut.eu.replay_site import SiteError, fetch_list
        st = self.state()
        url = self.list_url(st)
        try:
            if is_wl(st):
                items = WL.filter_items(WL.fetch_list(url, page), st.get("wr_sel") or {})
            else:
                items = fetch_list(url, page)
        except SiteError as e:
            self.bot.send(f"❌ Список не завантажився: {e}.")
            return "Не вдалося"
        good = [it for it in items if self.passes(it, st)]
        self.listing = {"page": page, "items": good, "url": url, "hidden": len(items) - len(good),
                        "site": "wotlytics.com" if is_wl(st) else "wot-record.com"}
        if msg:
            try:
                self.bot.api.call("editMessageText", chat_id=self.bot.owner, message_id=msg["message_id"],
                                  text=self.list_text(), reply_markup=self.list_markup(),
                                  disable_web_page_preview=True)
                return f"Сторінка {page}"
            except RuntimeError as e:
                if "not modified" in str(e):
                    return None
        self.bot.send(self.list_text(), self.list_markup())
        return f"Сторінка {page}"

    def download(self, rid: str, msg: dict) -> str:
        """Один реплей зі списку (один запит) → перевірка → черга на запис."""
        from autocut.eu.replay_site import SiteError, download
        if self.has(rid):
            return "✅ Уже скачано"
        wl = rid.startswith("wl")
        if not (rid[2:] if wl else rid).isdigit():
            return "?"
        it = next((x for x in self.listing.get("items", []) if x["id"] == rid), {})
        try:
            if wl:
                if not it.get("slug"):
                    return "Список застарів — відкрийте «📋 Бої» ще раз"
                data = WL.download(it["slug"])
            else:
                site = re.match(r"https?://[^/]+", self.listing.get("url") or self.list_url(self.state())).group(0)
                data = download(site, rid, referer=f"{site}/replay/{rid}/{it.get('slug', '')}")
        except SiteError as e:
            self.bot.send(f"❌ #{rid}: {e}.")
            return "Не вдалося"
        prefix = f"wl_{rid[2:]}" if wl else f"wr_{rid}"
        name = f"{prefix}_{it.get('tank', '')}_{it.get('map', '')}.wotreplay"
        if self.accept(name, data):
            self.got.add(rid)
        if msg and self.listing:
            try:
                self.bot.api.call("editMessageText", chat_id=self.bot.owner, message_id=msg["message_id"],
                                  text=self.list_text(), reply_markup=self.list_markup(),
                                  disable_web_page_preview=True)
            except RuntimeError as e:
                if "not modified" not in str(e):
                    log.warning("Список: %s", e)
        return "⬇ Скачано" if rid in self.got else "✖ Не підходить"

    # -------------------------------------------------------------- запис і нарізка
    def tick(self) -> None:
        """Раз на ~10 с: (0) сторож: запис завис / впав — сповістити; (1) у черзі є реплеї, запис вільний —
        починаємо (режим «одразу»); (2) режим очікування: реплеї прийшли через бота і нових не було idle_min хвилин."""
        try:
            self.watchdog()
        except Exception as e:  # noqa: BLE001
            log.warning("Сторож запису: %s", e)
        st = self.state()
        self.cleanup_records(st)
        from autocut.core import gaming
        if not (self.thread and self.thread.is_alive()) and gaming.user_playing(self.bot.settings):
            return            # рішення користувача 29.12: ви граєте — реплеї запишемо й наріжемо після гри
        if (st.get("instant", True) and not self.user_stopped and time.time() >= self.hold_until
                and not (self.thread and self.thread.is_alive()) and self.pending(st)
                and not busy(Path(st["replays_dir"]), own_running=False)):
            self.start(manual=False)
            return
        if not self.last_received:
            return
        idle = int(st.get("idle_min") or 0)
        if idle and time.time() - self.last_received >= idle * 60:
            self.last_received = 0.0
            self.start(manual=False)

    EU_SHORT_TTL = 24 * 3600                 # відео готового шортса EU — у чаті добу, далі зникає саме

    # -------------------------------------------------------------- реплеї підписників з сайту (лише на натискання)
    KEY_HELP = ("🔑 Щоб Різак бачив реплеї підписників, один раз додайте ключ на сайт:\n"
                "1. vercel.com → проєкт сайту → Settings → Environment Variables.\n"
                "2. Name: <code>RIZAK_KEY</code>, Value: <code>{key}</code> (торкніться — скопіюється).\n"
                "3. Save, потім Deployments → «⋯» біля останнього → Redeploy.\n"
                "Після цього знову «👥 Опрацювати реплеї підписників». Ключ — секрет: нікому не пересилайте.")

    def process_subs(self) -> None:
        """«👥 Опрацювати реплеї підписників»: схвалені на сайті й ще не нарізані — скачати і в чергу запису."""
        from autocut.bot.telegram_bot import save_cfg
        from autocut.eu import site_replays as SR
        cfg = self.bot.cfg
        key, _new = SR.ensure_key(cfg, save_cfg)
        rdir = Path(self.state()["replays_dir"])
        try:
            items = SR.feed(cfg, key)
        except SR.KeyError_:
            self.bot.send(self.KEY_HELP.format(key=key), ttl=3600, html=True)
            return
        except Exception as e:  # noqa: BLE001
            self.bot.send(f"⚠️ Сайт з реплеями підписників недоступний: {e}")
            return
        taken = set(SR.load_map(rdir).values())
        fresh = [it for it in items if str(it.get("id")) not in taken]
        if not fresh:
            self.bot.send("👥 Нових схвалених реплеїв підписників немає"
                          + (f" (ще в роботі: {len(items)})." if items else "."))
            return
        self.bot.send(f"👥 Схвалених реплеїв підписників: {len(fresh)}. Скачую і ставлю в чергу запису.")
        ok = bad = 0
        for it in fresh:
            rid, who = str(it["id"]), f"{it.get('nick') or '?'} · {it.get('tank') or '?'}"
            name = SR.file_name(rid)
            try:
                data = SR.download(str(it.get("url") or ""))
            except Exception as e:  # noqa: BLE001
                bad += 1
                self.bot.send(f"✖ {who}: не вдалося скачати — {e}")
                continue
            SR.remember(rdir, Path(name).stem, rid)
            if self.accept(name, data, limits=False):
                ok += 1
            else:                                      # напр. інша версія гри — спробуємо після оновлення
                bad += 1
                m = SR.load_map(rdir)
                m.pop(Path(name).stem, None)
                (rdir / SR.MAP_FILE).write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        self.bot.send(f"👥 Реплеї підписників: у черзі {ok}" + (f", не взято {bad}" if bad else "")
                      + ". Після нарізки на сайті з'явиться «✓ Нарізка готова».")

    def mark_site_cut(self, info) -> None:
        """Шортс із реплею підписника готовий — позначити на сайті «Нарізка готова»."""
        from autocut.eu import site_replays as SR
        rid = SR.rid_of(info.path) if info is not None and getattr(info, "path", "") else None
        if not rid or len(str(self.bot.cfg.get("site_key") or "")) < 24:
            return
        try:
            SR.mark_cut(self.bot.cfg, str(self.bot.cfg.get("site_key") or ""), rid)
            log.info("Сайт: реплей підписника %s — нарізка готова", rid)
        except Exception as e:  # noqa: BLE001
            log.warning("Сайт: не вдалося позначити нарізку %s: %s", rid, e)

    def on_eu_short(self, path, info) -> None:
        """Готовий шортс з реплею — одразу відео в чат (раніше лише текст, а відео надсилав Poster EU перед
        публікацією). «🗑 Не публікувати» — прибрати з черги EU-каналу."""
        from autocut.bot.telegram_bot import MAX_UPLOAD, make_preview
        from autocut.eu.replay_cards import Cards
        threading.Thread(target=self.mark_site_cut, args=(info,), daemon=True).start()
        p = Path(path)
        if not hasattr(self, "eu_shorts"):
            self.eu_shorts = {}
        key = str(len(self.eu_shorts))
        self.eu_shorts[key] = str(p)
        in_poster = p.parent.name.lower() == "wot"        # копія в черзі Poster EU: <папка каналу>\\WoT\\
        cap = (f"🎮 Готовий шортс з реплею\n{Cards.head(info)[2:]}\n"
               + ("📤 У черзі Poster (основний канал) — він поставить його в розклад і надішле перед публікацією."
                  if in_poster else f"📁 {p.parent}"))
        row = [{"text": "🗑 Не публікувати", "callback_data": f"F|eudel:{key}"}]
        rp = Path(info.path) if info is not None and getattr(info, "path", "") else None
        if rp is not None and rp.with_suffix(".recorded").exists():
            if not hasattr(self, "eu_replays"):
                self.eu_replays = {}
            self.eu_replays[key] = rp.stem
            row.append({"text": "✂ Нарізати заново", "callback_data": f"F|eurc:{key}"})
            row.append({"text": "🎥 Записати заново", "callback_data": f"F|eurr:{key}"})
        kb = {"inline_keyboard": [row]}
        try:
            prev = make_preview(self.settings, p)
            if prev.stat().st_size > MAX_UPLOAD:
                raise RuntimeError("завеликий")
            res = self.bot.api.send_file("sendVideo", "video", prev, chat_id=self.bot.owner, caption=cap,
                                         supports_streaming="true", width=480, height=854, reply_markup=kb)
            if hasattr(self.bot, "track"):
                self.bot.track(res, self.EU_SHORT_TTL)
        except Exception as e:  # noqa: BLE001
            log.warning("Відео шортса EU не надіслано: %s", e)
            self.bot.send(cap, kb, ttl=self.EU_SHORT_TTL)

    def drop_eu_short(self, key: str, msg: dict) -> str:
        """Прибрати готовий шортс EU з черги Poster (файл і json); Poster сам зсуне чергу."""
        path = (getattr(self, "eu_shorts", {}) or {}).get(key)
        self.bot.delete_msg(msg.get("message_id"))
        if not path:
            return "Не знайшов цей шортс (бот перезапускався) — приберіть його в боті Poster"
        p = Path(path)
        if p.parent.name.lower() != "wot":               # не копія в черзі Poster — нічого не чіпаємо
            return "Цей шортс не в черзі Poster"
        for f in (p, p.with_suffix(".json")):
            f.unlink(missing_ok=True)
        return "🗑 Прибрано з черги Poster — не публікуватиметься"

    def cam_report(self, rp=None, stage=None, state=None, detail="", *_):
        """Камеру не зафіксовано — власнику в Telegram кадр, який бачив Різак у момент кліку, і що прочитав.
        Так причину видно з телефона, без доступу до ПК."""
        if stage != "cam" or state != "skip" or rp is None:
            return
        try:
            from autocut.eu.replay_record import cam_frame_path
            p = cam_frame_path(rp)
            cap = (f"📷 Камера в реплеї «{Path(rp).stem}» не зафіксувалась: {detail}\n"
                   "Це кадр, який бачив Різак після кліку. Перешли його в чат із Claude — так видно причину.")[:1000]
            if p.exists() and time.time() - p.stat().st_mtime < 3600 and hasattr(self.bot, "api"):
                self.bot.api.send_file("sendPhoto", "photo", p, chat_id=self.bot.cid, caption=cap)
            else:
                self.bot.send(cap.replace("Це кадр, який бачив Різак після кліку. ", "Кадру немає (OBS не віддав "
                                                                                         "знімок). "))
        except Exception as e:  # noqa: BLE001
            log.warning("Кадр камери не надіслано: %s", e)

    def recut_eu_short(self, key: str, msg: dict, how: str = "recut") -> str:
        """«✂ Нарізати заново» під готовим шортсом: з готового запису (гра не потрібна). Старий шортс — з черги
        Poster, щоб не було двох; на його місце прийде новий."""
        stem = (getattr(self, "eu_replays", {}) or {}).get(key)
        if not stem:
            return "Кнопка застаріла (бот перезапускався) — надішліть реплей ще раз: буде «✂ Нарізати заново»"
        st = self.state()
        if (self.thread and self.thread.is_alive()) or busy(Path(st["replays_dir"]), own_running=False):
            return "⏺ Зараз іде запис — натисніть ще раз, коли закінчиться"
        self.drop_eu_short(key, msg)                        # старий шортс — з черги Poster і з чату
        self.drop_poster_copies(stem)
        self.redo = getattr(self, "redo", {}) or {}
        rkey = str(len(self.redo) + 1)
        self.redo[rkey] = stem
        return self.redo_replay(how, rkey)

    def drop_poster_copies(self, stem: str) -> int:
        """Шортси цього реплею, що ще чекають у черзі Poster (replay_<реплей>_*.mp4 + json), — прибрати."""
        from autocut.eu.replay_job import ReplayJobOptions, target_dir
        st = self.state()
        try:
            root = target_dir(ReplayJobOptions(replays_dir=Path(st["replays_dir"]),
                                               publish_dir=Path(st["publish_dir"])
                                               if str(st.get("publish_dir") or "").strip() else None))
        except Exception as e:  # noqa: BLE001
            log.warning("Папка Poster: %s", e)
            return 0
        if root is None:
            return 0
        n = 0
        for mp4 in (root / "WoT").glob(f"replay_{stem}_*.mp4"):
            for f in (mp4, mp4.with_suffix(".json")):
                f.unlink(missing_ok=True)
            n += 1
        if n:
            log.info("З черги Poster прибрано старі шортси реплею %s: %d", stem, n)
        return n

    # -------------------------------------------------------------- «👥 Реплеї підписників» (головне меню)
    def show_subs(self) -> None:
        """Екран реплеїв підписників: забрати схвалені з сайту + останні нарізані — «✂ Нарізати заново»."""
        from autocut.eu import site_replays as SR
        rdir = Path(self.state()["replays_dir"])
        m = SR.load_map(rdir)
        self.redo = getattr(self, "redo", {}) or {}
        rows = [[{"text": "▶ Опрацювати схвалені на сайті", "callback_data": "F|subs"}]]
        lines = []
        done = [s for s in m if (rdir / f"{s}.recorded").exists()]
        for stem in reversed(done[-6:]):
            try:
                d = json.loads((rdir / f"{stem}.json").read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                d = {}
            label = f"{d.get('vehicle') or stem} · {fmt_n(int(d.get('damage') or 0))} шкоди"
            key = str(len(self.redo) + 1)
            self.redo[key] = stem
            lines.append(f"• {d.get('player') or '?'} — {label}")
            rows.append([{"text": f"✂ {label}"[:40], "callback_data": f"F|src:{key}"},
                         {"text": "🎥 Записати заново", "callback_data": f"F|srr:{key}"}])
        text = ("👥 Реплеї підписників (сайт, розділ «Реплеї підписників»).\n"
                "«▶ Опрацювати схвалені» — забрати з сайту схвалені вами й ще не нарізані: запис і нарізка.")
        if lines:
            text += ("\n\nОстанні записані: «✂» — нарізати заново з готового запису (гра не потрібна); "
                     "«🎥 Записати заново» — гра відтворить бій ще раз (напр. не зафіксувалась камера). "
                     "Старий шортс прибирається з черги Poster:\n" + "\n".join(lines))
        self.bot.send(text, {"inline_keyboard": rows}, ttl=15 * 60)

    KIND_ICON = {"failed": "⏺ не записався", "lost": "📼 запис зник", "uncut": "✂ шортса немає"}

    def n_problems(self, st: dict) -> int:
        try:
            from autocut.eu.replay_job import problem_replays
            return len(problem_replays(self.settings, Path(st["replays_dir"])))
        except Exception:  # noqa: BLE001
            return 0

    def show_problems(self) -> None:
        """Реплеї, з яких не вийшов шортс: причина й кнопки повтору (усі / по одному)."""
        from autocut.eu.replay_job import problem_replays
        st = self.state()
        items = problem_replays(self.settings, Path(st["replays_dir"]))
        if not items:
            self.bot.send("👍 Невдалих реплеїв немає: з усіх записаних вийшли шортси.")
            return
        self.problems = {str(i): it["rp"].stem for i, it in enumerate(items)}
        lines = [f"♻ Реплеї без шортса: {len(items)}", ""]
        rows = [[{"text": f"🔁 Повторити всі ({len(items)})", "callback_data": "F|again:*"}]]
        for i, it in enumerate(items):
            name = it["rp"].stem.removeprefix("wr_")[:40]
            lines.append(f"{i + 1}. {name}\n   {self.KIND_ICON[it['kind']]}: {str(it['reason'])[:120]}")
            if i < 10:
                rows.append([{"text": f"🔁 {i + 1}. {name}"[:60], "callback_data": f"F|again:{i}"}])
        lines += ["", "Повтор: не записані — запис знову; запис є, шортса немає — лише нарізка (без гри)."]
        self.bot.send("\n".join(lines), {"inline_keyboard": rows})

    def offer_redo(self, rp: Path, name: str) -> None:
        """Реплей уже був: у черзі — так і кажемо; записаний — пропонуємо нарізати / записати заново."""
        marker = rp.with_suffix(".recorded")
        if not marker.exists() and not rp.with_suffix(".failed").exists():
            self.bot.send(f"«{name}» уже в черзі на запис.")
            return
        self.redo = getattr(self, "redo", {}) or {}
        key = str(len(self.redo) + 1)                       # коротко: callback_data у Telegram — до 64 байтів
        self.redo[key] = rp.stem
        row = []
        video = Path(marker.read_text(encoding="utf-8").strip()) if marker.exists() else None
        if video and video.exists():
            row.append({"text": "✂ Нарізати заново", "callback_data": f"F|recut:{key}"})
        row.append({"text": "🎥 Записати заново", "callback_data": f"F|rerec:{key}"})
        self.bot.send(f"«{name}» уже записаний. Зробити шортс ще раз?\n"
                      + ("✂ Нарізати заново — з готового запису, гра не потрібна (швидко).\n" if len(row) > 1 else "")
                      + "🎥 Записати заново — гра відтворить бій ще раз.", {"inline_keyboard": [row]})

    def redo_replay(self, kind: str, key: str) -> str:
        stem = (getattr(self, "redo", {}) or {}).get(key)
        if not stem:
            return "Кнопка застаріла — надішліть реплей ще раз"
        st = self.state()
        rp = Path(st["replays_dir"]) / f"{stem}.wotreplay"
        if not rp.exists():
            return "Реплею вже немає в папці — надішліть його ще раз"
        if (self.thread and self.thread.is_alive()) or busy(Path(st["replays_dir"]), own_running=False):
            return "⏺ Зараз іде запис — натисніть ще раз, коли закінчиться"
        if kind == "recut":
            items = [{"rp": rp, "kind": "uncut"}]
        else:
            rp.with_suffix(".recorded").unlink(missing_ok=True)
            items = [{"rp": rp, "kind": "failed"}]
        from autocut.eu.replay_job import prepare_retry
        cut_only = prepare_retry(items)
        self.cancel = threading.Event()
        self.last_beat, self.stall_warned = time.time(), False
        self.user_stopped = False
        self.hold_until = 0.0
        self.thread = threading.Thread(target=self._retry_work, args=(st, cut_only), daemon=True, name="replays-redo")
        self.thread.start()
        return "✂ Нарізаю заново" if cut_only else "🎥 Записую заново"

    def retry_problems(self, val: str) -> str:
        from autocut.eu.replay_job import prepare_retry, problem_replays
        st = self.state()
        items = problem_replays(self.settings, Path(st["replays_dir"]))
        if val != "*":
            stem = (getattr(self, "problems", {}) or {}).get(val)
            items = [it for it in items if it["rp"].stem == stem]
            if not items:
                return "Список застарів — відкрийте «♻ Не вдалися» ще раз"
        if (self.thread and self.thread.is_alive()) or busy(Path(st["replays_dir"]), own_running=False):
            return "⏺ Зараз іде запис — повторю, коли закінчиться (натисніть ще раз пізніше)"
        cut_only = prepare_retry(items)
        self.cancel = threading.Event()
        self.last_beat, self.stall_warned = time.time(), False
        self.user_stopped = False
        self.hold_until = 0.0
        self.thread = threading.Thread(target=self._retry_work, args=(st, cut_only), daemon=True, name="replays-retry")
        self.thread.start()
        n_rec = len(items) - len(cut_only)
        return (f"🔁 Повторюю: {len(cut_only)} — лише нарізка" + (f", {n_rec} — запис знову" if n_rec else ""))

    def _retry_work(self, st: dict, cut_only: list) -> None:
        """Спершу — нарізка з готових записів (без гри), потім — запис тих, що не записались."""
        import dataclasses

        from autocut.eu.replay_job import run
        if cut_only:
            _ropts, jopts = self._opts(st)
            jopts = dataclasses.replace(jopts, record=False, cut=True, only=[str(p) for p in cut_only])
            self.bot.send(f"✂ Нарізаю заново {len(cut_only)} реплеїв із готових записів (гра не потрібна)…")
            try:
                cancel = self.cancel

                def on_stage(*a, _cards=self.cards):
                    self.beat()
                    _cards.stage(*a)
                    self.cam_report(*a)
                summary = run(self.settings, jopts, None, who="Telegram-бот", on_stage=on_stage,
                              progress=self.beat, cancel=cancel.is_set, on_short=self.on_eu_short)
                lines = [f"✂ Нарізку повторено: шортсів {len(summary['shorts'])}, у Poster {len(summary['published'])}."]
                lines += [f"❌ {e}" for e in summary["errors"][:5]]
                self.bot.send("\n".join(lines))
            except Exception as e:  # noqa: BLE001
                log.exception("Повтор нарізки")
                self.bot.send(f"❌ Повтор нарізки не вдався: {e}")
        if self.pending(st):
            self._work(st)

    STALL_S = 240                         # стільки без ознак життя — запис завис

    def beat(self, *_a) -> None:
        self.last_beat = time.time()

    def restart(self, key: str = "") -> str:
        """Перезапуск запису після помилки або «завис»: зупинити те, що лишилось (гра, позначка), і почати знову —
        реплей, що не вдався, — першим."""
        from autocut.eu.replay_record import kill_game
        from autocut.eu.replay_state import clear_lock
        st = self.state()
        if self.thread and self.thread.is_alive():
            self.cancel.set()                 # старий запис (якщо ще живий) — зупинити; йому лишається старий прапор
            self.thread = None
        kill_game()
        clear_lock(Path(st["replays_dir"]))
        if key:
            Path(st["replays_dir"], f"{key}.failed").unlink(missing_ok=True)
        self.stall_warned = False
        return self.start(manual=True)

    def watchdog(self) -> None:
        """Запис «іде», а ознак життя немає (завис) або робота впала без звіту — сповістити з кнопками."""
        alive = bool(self.thread and self.thread.is_alive())
        active = [c for c in self.cards.cards.values() if "run" in (c["st"].get("rec"), c["st"].get("obs"))]
        if alive and active and time.time() - float(getattr(self, "last_beat", 0) or time.time()) > self.STALL_S:
            if not getattr(self, "stall_warned", False):
                self.stall_warned = True
                mins = int((time.time() - self.last_beat) / 60)
                for c in active:
                    c["st"]["rec"] = "err"
                    c["det"]["rec"] = f"завис: {mins} хв без ознак життя"
                    self.cards._edit(c, True)
                self.bot.send(f"⚠️ Запис реплею завис: {mins} хв без ознак життя (гра чи OBS закрились або не "
                              "відповідають). Перезапустити?",
                              {"inline_keyboard": [[{"text": "🔁 Перезапустити запис", "callback_data": "F|retry:"},
                                                    {"text": "⏹ Зупинити", "callback_data": "F|stop"}]]},
                              ttl=2 * 3600)
        elif not alive and active:            # робота впала, а картки лишились «іде»
            for c in active:
                c["st"]["rec"] = "err"
                c["det"]["rec"] = "запис перервався"
                self.cards._edit(c, True)
            self.bot.send("⚠️ Запис реплею перервався без звіту. Перезапустити?",
                          {"inline_keyboard": [[{"text": "🔁 Перезапустити запис", "callback_data": "F|retry:"},
                                                {"text": "⏭ Пропустити", "callback_data": "F|skip:"}]]},
                          ttl=2 * 3600)

    def start(self, manual: bool) -> str:
        st = self.state()
        replays_dir = Path(st["replays_dir"])
        mine = bool(self.thread and self.thread.is_alive())
        if manual:
            self.user_stopped = False
            self.hold_until = 0.0
        if mine or busy(replays_dir, own_running=False):     # обірвані залишки busy() знімає сам
            if manual:
                self.bot.send("⏺ Запис уже йде" + ("" if mine else " (з вкладки на ПК)") + ". Зупинити?",
                              {"inline_keyboard": [[{"text": "⏹ Зупинити запис", "callback_data": "F|stop"}]]})
            return "⏺ Запис уже йде"
        self.cancel = threading.Event()       # новий прапор: зупинений/завислий старий запис його не «оживить»
        self.last_beat, self.stall_warned = time.time(), False
        if manual:                        # «🎬 Записати зібрані» — і ті, що раніше не вдалися
            from autocut.eu.replay_job import retry_failed
            retry_failed(replays_dir)
        n = self.pending(st)
        if not n:
            return "Черга порожня — спершу надішліть реплеї"
        self.thread = threading.Thread(target=self._work, args=(st,), daemon=True, name="replays-bot")
        self.thread.start()
        return f"🎬 Починаю запис: {n}"

    def recording_now(self) -> bool:
        """Чи йде зараз запис/нарізка реплеїв (з бота чи з вкладки на ПК)."""
        try:
            return bool(self.thread and self.thread.is_alive()) or busy(Path(self.state()["replays_dir"]))
        except Exception:  # noqa: BLE001
            return False

    def recover(self) -> None:
        """Після запуску бота: запис реплею обірвався (оновлення, збій, вимкнули світло) — зупинити OBS, повернути
        його профіль / сцени / папку, закрити гру, прибрати недописаний файл; реплей лишається в черзі."""
        from autocut.eu.replay_record import kill_game, recover_obs
        from autocut.eu.replay_state import lock_path, lock_pid, pid_alive
        st = self.state()
        rdir = Path(st["replays_dir"])
        pid = lock_pid(rdir)
        orphan = lock_path(rdir).exists() and not (pid and pid_alive(pid))   # замок від процесу, якого вже немає
        if lock_path(rdir).exists() and not orphan:      # запис іде з вкладки на ПК (живий процес) — не чіпаємо
            return
        res = recover_obs(st["obs_host"], int(st["obs_port"]), st.get("obs_password") or "")
        if not (orphan or res["stopped"] or res["restored"]):
            return
        if res["stopped"] or orphan:
            kill_game()
        from autocut.eu.replay_state import clear_lock
        clear_lock(rdir)
        part = Path(res["stopped"]) if res["stopped"] and res["stopped"] != "?" else None
        if part is not None and part.exists():
            try:
                part.unlink()                            # недописаний бій — у шортс не годиться
            except OSError:
                pass
        self.bot.send("⚠️ Запис реплею обірвався (бот перезапускався)."
                      + (" OBS зупинено." if res["stopped"] else "")
                      + (" Профіль, сцени й папку запису OBS повернуто." if res["restored"] else "")
                      + " Гру закрито. Реплей лишився в черзі — запишеться знову.", ttl=60 * 60)

    def stop(self) -> str:
        """«⏹ Зупинити запис»: OBS зупиняється, гра закривається, позначка «іде запис» знімається."""
        from autocut.eu.replay_record import kill_game
        from autocut.eu.replay_state import clear_lock
        st = self.state()
        self.cancel.set()
        self.user_stopped = True             # сам не перезапускаю — чекаю «🎬 Записати зібрані»
        running = bool(self.thread and self.thread.is_alive())
        if not running:                      # запис ішов не з бота або обірвався — прибираємо самі
            kill_game()
            clear_lock(Path(st["replays_dir"]))
            try:                             # і запис OBS, якщо він досі пише реплей (+ його налаштування)
                from autocut.eu.replay_record import recover_obs
                recover_obs(st["obs_host"], int(st["obs_port"]), st.get("obs_password") or "")
            except Exception as e:  # noqa: BLE001
                log.warning("OBS при зупинці: %s", e)
            self.bot.send("⏹ Позначку «іде запис» знято, гру закрито. Можна знову «🎬 Записати зібрані».")
            return "⏹ Зупинено"
        return "⏹ Зупиняю… (до кількох секунд)"

    def catch_up(self, jopts) -> int:
        """Шортси з реплеїв, що змонтувались, але не потрапили в чергу EN-каналу Poster, — віддати зараз."""
        try:
            from autocut.eu.replay_job import publish_unpublished
            caught = publish_unpublished(self.settings, jopts)
        except Exception as e:  # noqa: BLE001
            self.bot.send(f"⚠️ Шортси з реплеїв не віддано в EN-канал: {e}")
            return 0
        if caught:
            self.bot.send(f"🎮 У чергу Poster (основний канал) віддано {len(caught)} шортсів з реплеїв, змонтованих раніше "
                          "(тоді папку EU-каналу ще не було видно). У твій канал вони не потрапляють.")
        return len(caught)

    def _opts(self, st: dict):
        from autocut.eu.replay_job import ReplayJobOptions
        from autocut.eu.replay_record import RecordOptions
        ropts = RecordOptions(game_dir=Path(st["game_dir"]), obs_host=st["obs_host"], obs_port=int(st["obs_port"]),
                              obs_password=st["obs_password"], load_s=float(st["load_s"]),
                              click_at=(str(int(st.get("click_s") or 0)),) if int(st.get("click_s") or 0) else (),
                              obs_exe=str(st.get("obs_exe") or ""), obs_profile=str(st.get("obs_profile") or ""),
                              obs_collection=str(st.get("obs_collection") or ""),
                              record_dir=str(st.get("record_dir") or ""))
        jopts = ReplayJobOptions(replays_dir=Path(st["replays_dir"]),
                                 publish_dir=Path(st["publish_dir"]) if str(st.get("publish_dir") or "").strip() else None,
                                 cta_text=cta_text(st), credit_author=bool(st.get("credit", True)),
                                 record=bool(st.get("do_record", True)), cut=bool(st.get("do_cut", True)))
        return ropts, jopts

    def _work(self, st: dict) -> None:
        from autocut.eu.replay_job import run
        from autocut.eu.replay_record import RecordError
        n = self.pending(st)
        if not st.get("instant", True) or n > 1:
            self.bot.send(f"🎬 Почав запис {n} реплеїв на ПК: гра відкриється на весь екран, OBS записує. "
                          "Готові шортси підуть у Poster EN-каналу, сюди — коротко про кожен.")
        ropts, jopts = self._opts(st)

        total = {"recorded": 0, "shorts": 0, "published": 0, "errors": []}
        self.catch_up(jopts)
        for _ in range(100):               # реплеї, скачані під час запису, — одразу слідом
            if not self.pending(st):
                break
            try:
                from autocut.eu.replay_job import pending_replays
                self.cards.set_queue([p.stem for p in pending_replays(Path(st["replays_dir"]))])
                cancel = self.cancel
                def on_stage(*a, _cards=self.cards):
                    self.beat()
                    _cards.stage(*a)
                    self.cam_report(*a)
                summary = run(self.settings, jopts, ropts, who="Telegram-бот", on_stage=on_stage,
                              progress=self.beat, cancel=cancel.is_set, on_short=self.on_eu_short)
            except Busy as e:
                self.bot.send(f"⏺ Не починаю: {e}.")
                return
            except RecordError as e:
                self.hold_until = time.time() + 600        # автоповтор черги — не раніше ніж за 10 хв
                self.cards.stage(None, "obs", "err", str(e)[:200])
                self.bot.send(f"❌ Запис не почався: {e}\n\nВиправте й натисніть «🎬 Записати зібрані» "
                              "(сам спробую ще раз за 10 хв).")
                return
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ != "Cancelled" and not self.cancel.is_set():
                    self.hold_until = time.time() + 600
                if type(e).__name__ == "Cancelled" or self.cancel.is_set():
                    self.cards.stage(None, "rec", "skip", "зупинено вами — реплей лишився в черзі")
                    self.bot.send("⏹ Запис зупинено. Реплей лишився в черзі — «🎬 Записати зібрані», щоб почати знову.")
                    return
                log.exception("Реплеї з бота")
                self.bot.send(f"❌ Помилка: {type(e).__name__}: {e}")
                return
            total["recorded"] += summary["recorded"]
            total["shorts"] += len(summary["shorts"])
            total["published"] += len(summary["published"])
            total["errors"] += summary["errors"]
            if not summary["recorded"] and not summary["shorts"] and not summary["errors"]:
                break
        lines = [f"🏁 Готово: записано {total['recorded']}, шортсів {total['shorts']}, "
                 f"у Poster {total['published']}."]
        if total["published"]:
            lines.append("Poster EN-каналу поставить їх у розклад і перед публікацією надішле в Telegram.")
        lines += [f"❌ {e}" for e in total["errors"][:5]]
        self.bot.send("\n".join(lines))


__all__ = ["ReplaysBot"]
