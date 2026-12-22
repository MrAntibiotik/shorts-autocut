"""Вікно запуску автонарізки: вибір запису, профіль гри, текст заклику -> обробка з прогресом.

Відкривається кнопкою в DaVinci (Workspace → Scripts → Shorts Autocut) або через extra\\run_job.bat.
Після завершення поверніться в DaVinci і натисніть ту саму кнопку ще раз — вона збере таймлайни.

Без вікна (для перевірки): python tools/run_job.py --cli ЗАПИС.mp4 --profile wot --cta "Підпишись!"
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import sys
import threading
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from autocut.core.config import (list_profiles, load_profile_raw, load_settings, reset_profile,  # noqa: E402
                           strip_comments, work_dir)
from autocut.core.errors import UserError  # noqa: E402
from autocut.core.logs import setup_logging  # noqa: E402
from autocut.core.pipeline import Cancelled, Job, JobOptions, Progress  # noqa: E402
from autocut.core.resolve_export import read_status, write_status  # noqa: E402
from autocut.core.util import fmt_time, parse_time  # noqa: E402

VIDEO_TYPES = [("Відео", "*.mp4 *.mkv *.mov *.flv *.ts"), ("Усі файли", "*.*")]


def state_path(settings) -> Path:
    return work_dir(settings) / "ui_state.json"


def load_state(settings) -> dict:
    try:
        return json.loads(state_path(settings).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(settings, data: dict):
    state_path(settings).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def request_from_resolve(settings) -> list[str]:
    """Шлях до кліпу, вибраного в медіапулі DaVinci (кнопка пише його в work/jobs/request.json)."""
    p = work_dir(settings) / "jobs" / "request.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        p.unlink()
        return [x for x in data.get("selected", []) if x and Path(x).exists()]
    except Exception:
        return []


class Heartbeat(threading.Thread):
    """Поки йде обробка, раз на 10 с оновлює статус (щоб кнопка в DaVinci бачила, що процес живий)."""

    def __init__(self, settings, info: dict):
        super().__init__(daemon=True)
        self.settings, self.info, self.stop = settings, info, False
        self.every = 10.0

    def run(self):
        while not self.stop:
            try:
                if (read_status(self.settings) or {}).get("status") == "running":   # «готово» / помилку не чіпаємо
                    write_status(self.settings, stage=self.info.get("stage", ""), percent=self.info.get("percent", 0))
            except Exception:
                pass
            t = time.time() + self.every
            while not self.stop and time.time() < t:      # зупинка — одразу, а не через 10 с
                time.sleep(min(0.2, self.every))


class QueueHandler(logging.Handler):
    def __init__(self, q: queue.Queue):
        super().__init__(logging.INFO)
        self.q = q
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record):
        self.q.put(("log", self.format(record)))


def run_job_thread(settings, opts: JobOptions, q: queue.Queue, cancel: threading.Event):
    info = {"stage": "", "percent": 0}
    hb = Heartbeat(settings, info)
    if opts.chapters_only:                 # лише таймкоди — стан обробки для бота й DaVinci не чіпаємо
        hb.stop = True
        def write_status(*a, **k):  # noqa: E306
            return None
    else:
        from autocut.core.resolve_export import write_status
        hb.start()

    def cb(stage, frac):
        info["stage"], info["percent"] = stage, int(frac * 100)
        q.put(("progress", (stage, frac)))

    try:
        res = Job(settings, opts, Progress(callback=cb, cancel_flag=cancel.is_set)).run()
        q.put(("done", res))
    except Cancelled:
        write_status(settings, status="error", message="Скасовано користувачем")
        q.put(("cancelled", None))
    except UserError as e:
        write_status(settings, status="error", message=str(e))
        logging.getLogger("run_job").error("[ПОМИЛКА] %s", e)
        q.put(("error", str(e)))
    except Exception as e:  # непередбачена помилка — повний текст у лог
        logging.getLogger("run_job").error("Непередбачена помилка:\n%s", traceback.format_exc())
        write_status(settings, status="error", message=f"{type(e).__name__}: {e}")
        tb = traceback.extract_tb(e.__traceback__)
        where = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else "?"
        q.put(("error", f"Непередбачена помилка: {type(e).__name__}: {e}\nМісце: {where}\n"
                        "Повний текст — у лог-файлі (Режим розробника → «Останній лог»)."))
    finally:
        hb.stop = True


# ============================================================================== вікно

def gui(settings, log_file: Path):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    state = load_state(settings)
    profiles = list_profiles()
    names = {}
    for p in profiles:
        try:
            names[p] = strip_comments(load_profile_raw(p)).get("name", p)
        except UserError:
            names[p] = p

    try:   # один раз: старі папки з відео → Робочий стіл\Контент (і для Poster — карта перенесень)
        from autocut.bot.telegram_bot import load_cfg, save_cfg
        from autocut.core.content import ensure_migrated
        from autocut.eu.replay_state import load as load_replays
        bcfg = load_cfg()
        before = bcfg.get("publish_dir")
        rdir = Path(load_replays(settings).get("replays_dir") or "") or None
        if ensure_migrated(settings, bcfg, rdir) and bcfg.get("publish_dir") != before:
            save_cfg(bcfg)
    except Exception as e:  # noqa: BLE001
        logging.getLogger("run_job").warning("Перенесення в «Контент»: %s", e)

    def keep_bot_alive():
        """Бот Різака має працювати завжди: вікно програми запускає його, якщо він не працює
        (і вмикає автозапуск з Windows + сторожа раз на 6 год), — крім випадку «⏹ Зупинити» в програмі."""
        try:
            from autocut.bot import watchdog
            from autocut.bot.setup_telegram import bot_running
            from autocut.bot.telegram_bot import load_cfg
            c = load_cfg()
            if not c.get("token"):
                return
            watchdog.ensure_autostart()
            if not c.get("paused") and not bot_running():
                watchdog.launch()
                logging.getLogger("run_job").info("Telegram-бот не працював — запущено")
        except Exception as e:  # noqa: BLE001
            logging.getLogger("run_job").warning("Запуск бота: %s", e)
    threading.Thread(target=keep_bot_alive, daemon=True).start()

    root = tk.Tk()
    root.title("Автонарізка шортсів")
    from autocut.app import theme
    from autocut.cli import update as _upd
    term = theme.on()
    if term:
        theme.fit_window(root, 1040, 880)
    else:
        root.geometry("780x760")
        root.minsize(640, 520)
    pad = {"padx": 10, "pady": 4}
    set_status = theme.banner(root, "Різак", f"Shorts Autocut · v{_upd.code_version()}") if term else (lambda *a, **k: None)

    # ---------------------------------------------------------------- екран налаштувань
    # вкладки: «Автонарізка» і «Telegram-бот»
    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True)
    # вкладка прокручується (малий екран чи масштаб Windows 125–150 %), кнопки «Почати»/«Закрити» — завжди внизу
    setup_outer = tk.Frame(nb)
    nb.add(setup_outer, text="  Автонарізка шортсів  ")
    s_canvas = tk.Canvas(setup_outer, highlightthickness=0, borderwidth=0)
    s_sb = ttk.Scrollbar(setup_outer, orient="vertical", command=s_canvas.yview)
    setup = tk.Frame(s_canvas)
    s_win = s_canvas.create_window((0, 0), window=setup, anchor="nw")
    setup.bind("<Configure>", lambda e: s_canvas.configure(scrollregion=s_canvas.bbox("all")))
    s_canvas.bind("<Configure>", lambda e: s_canvas.itemconfigure(s_win, width=e.width))
    s_canvas.configure(yscrollcommand=s_sb.set)
    s_canvas.pack(side="left", fill="both", expand=True)
    s_sb.pack(side="right", fill="y")

    def _wheel(e):
        w = str(e.widget)
        if w.startswith(str(setup_outer)) and not isinstance(e.widget, (tk.Listbox, tk.Text)):
            if s_canvas.bbox("all") and s_canvas.bbox("all")[3] > s_canvas.winfo_height():
                s_canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")
    root.bind_all("<MouseWheel>", _wheel, add="+")
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        from autocut.bot.bot_panel import build_bot_tab
        nb.add(build_bot_tab(nb, settings), text="  Telegram-бот  ")
    except Exception as e:  # вкладка бота не повинна ламати основне вікно
        logging.getLogger("run_job").warning("Вкладка Telegram-бота недоступна: %s", e)
    try:
        from autocut.eu.replays_tab import build_replays_tab
        nb.add(build_replays_tab(nb, settings), text="  EU-канал · реплеї  ")
    except Exception as e:  # так само: вкладка реплеїв не повинна ламати основне вікно
        logging.getLogger("run_job").warning("Вкладка «Реплеї» недоступна: %s", e)
    tk.Label(setup, text="Автонарізка шортсів", font=("Segoe UI", 15, "bold")).pack(anchor="w", **pad)

    # папка зі стрімами OBS: звідси «Додати…», пошук перенесених записів і файлів вебки
    from autocut.core.config import recordings_dir, save_setting
    rd_row = tk.Frame(setup)
    rd_row.pack(fill="x", **pad)
    tk.Label(rd_row, text="Папка зі стрімами:", font=("Segoe UI", 10, "bold")).pack(side="left")
    rd_var = tk.StringVar(value=str(recordings_dir(settings)))
    tk.Entry(rd_row, textvariable=rd_var, state="readonly", font=("Segoe UI", 9)).pack(
        side="left", fill="x", expand=True, padx=6)

    def pick_rec_dir():
        d = filedialog.askdirectory(title="Папка, куди OBS записує стріми", initialdir=rd_var.get())
        if not d:
            return
        d = str(Path(d))
        settings["paths"]["recordings_dir"] = d
        rd_var.set(d)
        try:
            save_setting(("paths", "recordings_dir"), d)
        except Exception as e:
            messagebox.showerror("Помилка", f"Не вдалося зберегти в settings.json: {e}")

    tk.Button(rd_row, text="Відкрити", command=lambda: open_folder(rd_var.get())).pack(side="right")
    tk.Button(rd_row, text="Огляд…", command=pick_rec_dir).pack(side="right", padx=4)

    # уся папка з відео (обидва канали): Робочий стіл\Контент\{Мій канал, EU-канал}\…
    from autocut.core.content import content_dir
    hd_row = tk.Frame(setup)
    hd_row.pack(fill="x", **pad)
    tk.Label(hd_row, text="Папка контенту:", font=("Segoe UI", 10, "bold")).pack(side="left")
    hd_var = tk.StringVar(value=str(content_dir(settings)))
    tk.Entry(hd_row, textvariable=hd_var, state="readonly", font=("Segoe UI", 9)).pack(
        side="left", fill="x", expand=True, padx=6)

    def pick_content_dir():
        d = filedialog.askdirectory(title="Де тримати все відео (Мій канал і EU-канал)", initialdir=hd_var.get())
        if not d:
            return
        d = str(Path(d))
        from autocut.core.content import in_onedrive
        if in_onedrive(Path(d)) and not messagebox.askyesno(
                "Папка контенту — OneDrive", f"{d}\nсинхронізується з OneDrive: гігабайти відео підуть у хмару "
                "(може закінчитись місце OneDrive й інтернет-трафік). Усе одно класти відео сюди?", icon="warning"):
            return
        if not messagebox.askyesno("Папка контенту", f"Нове відео класти в\n{d}\n\nУже готові файли лишаться на "
                                   "старому місці (їх можна перенести вручну). Продовжити?"):
            return
        settings["paths"]["content_dir"] = d
        hd_var.set(d)
        try:
            save_setting(("paths", "content_dir"), d)
        except Exception as e:
            messagebox.showerror("Помилка", f"Не вдалося зберегти в settings.json: {e}")

    tk.Button(hd_row, text="Відкрити", command=lambda: open_folder(hd_var.get())).pack(side="right")
    tk.Button(hd_row, text="Огляд…", command=pick_content_dir).pack(side="right", padx=4)
    tk.Label(setup, text="    Мій канал: Нарізки · Хайлайти · До публікації        EU-канал: Нарізки · Записи реплеїв",
             fg="#666", font=("Segoe UI", 9)).pack(anchor="w", padx=10)

    tk.Label(setup, text="Запис(и) стріму:", font=("Segoe UI", 10, "bold")).pack(anchor="w", **pad)
    lst_frame = tk.Frame(setup)
    lst_frame.pack(fill="x", **pad)
    files = tk.Listbox(lst_frame, height=4, font=("Segoe UI", 9))
    files.pack(side="left", fill="x", expand=True)
    bcol = tk.Frame(lst_frame)
    bcol.pack(side="left", padx=6)

    recs_prof: list[tuple[str, str, str | None]] = []   # (запис, профіль гри, режим) — як у списку
    rec_zones: dict[str, dict] = {}                      # запис -> його підтверджені рамки
    rec_cams: dict[str, str] = {}                        # запис -> файл вебки ("" — з кадру)

    def add_paths(paths):
        """Для кожного запису: вибір гри + обов'язкова перевірка рамок (майстер)."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        from autocut.app.video_wizard import VideoWizard
        def add(f, pid, mode):
            recs_prof.append((f, pid, mode))
            mname = ""
            if mode:
                mname = " · " + ("Засвіт" if mode == "assist" else "Шкода" if mode == "damage" else mode)
            files.insert("end", f"[{names.get(pid, pid)}{mname}]  {Path(f).name}    —  {Path(f).parent}")

        paths = list(paths)
        for i, f in enumerate(paths):
            wiz = VideoWizard(root, settings, f, profiles, names, state,
                              others_same=lambda pid: sum(1 for _, p, _m in recs_prof if p == pid),
                              remaining=len(paths) - i - 1)
            if not wiz.result:
                continue
            add(f, wiz.result, wiz.mode)
            rec_zones[str(Path(f))] = wiz.zones
            rec_cams[str(Path(f))] = wiz.webcam
            save_state(settings, state)
            if wiz.apply_rest.get():
                for g in paths[i + 1:]:
                    add(g, wiz.result, wiz.mode)
                    rec_zones[str(Path(g))] = wiz.zones
                break

    preselected = request_from_resolve(settings)
    if preselected:
        root.after(300, lambda: add_paths(preselected))

    def add_files():
        sel = filedialog.askopenfilenames(title="Оберіть запис(и) стріму", filetypes=VIDEO_TYPES,
                                          initialdir=rd_var.get())
        if sel:
            add_paths(list(sel))

    tk.Button(bcol, text="Додати…", width=12, command=add_files).pack(pady=2)
    def remove_sel():
        for i in reversed(files.curselection()):
            files.delete(i)
            rec_zones.pop(str(Path(recs_prof[i][0])), None)
            rec_cams.pop(str(Path(recs_prof[i][0])), None)
            del recs_prof[i]

    tk.Button(bcol, text="Прибрати", width=12, command=remove_sel).pack(pady=2)

    row = tk.Frame(setup)
    row.pack(fill="x", **pad)
    tk.Label(row, text="Налаштування гри:", font=("Segoe UI", 10, "bold")).pack(side="left")
    prof_var = tk.StringVar()
    combo = ttk.Combobox(row, state="readonly", width=30, values=[f"{names[p]}  ({p})" for p in profiles],
                         textvariable=prof_var)
    combo.pack(side="left", padx=8)

    def reset_settings():
        if combo.current() < 0:
            return
        prof = profiles[combo.current()]
        ans = messagebox.askyesnocancel(
            "Скинути налаштування гри",
            f"Повернути стандартні налаштування для «{names.get(prof, prof)}»?\n\n"
            "«Так» — скинути все, але ЗАЛИШИТИ ваші обведені рамки.\n"
            "«Ні» — скинути все, разом із рамками (їх доведеться обвести знову).\n"
            "«Скасувати» — нічого не міняти.\n\n"
            "Поточна версія збережеться як .json.bak.")
        if ans is None:
            return
        try:
            path = reset_profile(prof, keep_zones=ans)
        except UserError as e:
            messagebox.showerror("Помилка", str(e))
            return
        messagebox.showinfo("Готово", f"Налаштування «{names.get(prof, prof)}» скинуто"
                                      f"{' (рамки збережено)' if ans else ''}.\n{path}")

    tk.Button(row, text="Скинути налаштування…", command=reset_settings).pack(side="left")

    def clear_cache_ui():
        from autocut.core.cleanup import cache_size, clear_cache, human_size
        c, r = cache_size(settings, False), cache_size(settings, True)
        ans = messagebox.askyesnocancel(
            "Очистити кеш",
            f"Кеш і тимчасові файли: {human_size(c)}\n"
            f"Звіти тестів і debug-картинки: {human_size(r - c)}\n\n"
            "«Так» — видалити все це.\n"
            "«Ні» — видалити лише кеш (звіти й debug залишити).\n"
            "«Скасувати» — нічого не міняти.\n\n"
            "Готові шортси, налаштування, рамки й оригінали записів НЕ видаляються.\n"
            "Наступний запуск розпізнає записи заново (довше), далі — знову швидко.")
        if ans is None:
            return
        freed, failed = clear_cache(settings, with_reports=ans)
        messagebox.showinfo("Готово", f"Звільнено {human_size(freed)}."
                            + (f"\nНе вдалося видалити {failed} (файл відкритий в іншій програмі)." if failed else ""))

    tk.Button(row, text="Очистити кеш…", command=clear_cache_ui).pack(side="left", padx=6)
    last = state.get("profile", "wot")
    if last in profiles:
        combo.current(profiles.index(last))
    elif profiles:
        combo.current(0)

    row2 = tk.Frame(setup)
    row2.pack(fill="x", **pad)
    tk.Label(row2, text="Відрізок (необов'язково):  з").pack(side="left")
    e_from = tk.Entry(row2, width=10)
    e_from.pack(side="left", padx=4)
    tk.Label(row2, text="до").pack(side="left")
    e_to = tk.Entry(row2, width=10)
    e_to.pack(side="left", padx=4)
    tk.Label(row2, text="(напр. 1:20:00; порожньо = весь запис)", fg="#666").pack(side="left", padx=4)

    tk.Label(setup, text="Заклик у кінці шортсу (порожньо = без заклику):",
             font=("Segoe UI", 10, "bold")).pack(anchor="w", **pad)
    cta = tk.Text(setup, height=2, font=("Segoe UI", 11), wrap="word")
    cta.pack(fill="x", **pad)
    OLD_CTA, NEW_CTA = "Підписуйся, далі буде ще більше! 🔥", "Підпишись — підтримай ветерана 🛡️"
    cta.insert("1.0", NEW_CTA if state.get("cta", OLD_CTA) == OLD_CTA else state["cta"])

    # номер дня для {день} у заклику (сам росте щодня) і висота заклику в кадрі
    from datetime import date
    crow = tk.Frame(setup)
    crow.pack(fill="x", **pad)
    try:
        passed = (date.today() - date.fromisoformat(state.get("day_date", ""))).days
    except ValueError:
        passed = 0
    v_day = tk.IntVar(value=max(1, int(state.get("day_n", 1)) + max(0, passed)))
    tk.Label(crow, text="{день} =").pack(side="left")
    tk.Spinbox(crow, from_=1, to=9999, width=5, textvariable=v_day).pack(side="left", padx=(2, 4))
    tk.Label(crow, text="(напр. «День {день} шляху до 10 000 😎»)", fg="#666").pack(side="left")
    v_cta_y = tk.IntVar(value=int(state.get("cta_y_pct", 93)))
    yrow = tk.Frame(setup)
    yrow.pack(fill="x", **pad)
    tk.Label(yrow, text="Висота заклику в кадрі:").pack(side="left")
    lbl_y = tk.Label(yrow, width=16, anchor="w")

    def show_y(_=None):
        p_ = v_cta_y.get()
        lbl_y.config(text=("вгорі" if p_ < 34 else "посередині" if p_ < 67 else "внизу") + f" {p_} %")

    tk.Label(yrow, text="верх").pack(side="left", padx=(8, 2))
    tk.Scale(yrow, from_=5, to=95, orient="horizontal", variable=v_cta_y, showvalue=False, length=260,
             command=show_y).pack(side="left")
    tk.Label(yrow, text="низ").pack(side="left", padx=(2, 8))
    lbl_y.pack(side="left")
    show_y()

    opts_frame = tk.Frame(setup)
    opts_frame.pack(fill="x", **pad)
    v_render = tk.BooleanVar(value=state.get("render", True))
    v_subs = tk.BooleanVar(value=state.get("subtitles_on", bool(settings["whisper"]["enabled"])))
    v_sep = tk.BooleanVar(value=state.get("separation", settings["separation"]["enabled"]))
    tk.Checkbutton(opts_frame, text="Рендерити готові MP4", variable=v_render).pack(anchor="w")
    tk.Checkbutton(opts_frame, text="Субтитри через whisper.cpp (експериментально; спершу extra\\setup_whisper.bat)", variable=v_subs).pack(anchor="w")
    v_sai = tk.BooleanVar(value=state.get("speech_ai_on", bool(settings.get("speech_ai", {}).get("enabled", False))))
    tk.Checkbutton(opts_frame, text="Повні фрази + субтитри (експериментально; спершу extra\\setup_speech_ai.bat)", variable=v_sai).pack(anchor="w")
    tk.Checkbutton(opts_frame, text="Відділяти голос від гри (нейромережа)", variable=v_sep).pack(anchor="w")
    v_hl = tk.BooleanVar(value=state.get("highlights_on", True))
    hl_row = tk.Frame(opts_frame)
    hl_row.pack(anchor="w")
    tk.Checkbutton(hl_row, text="Хайлайти (7–8 хв, увесь кадр стріму) для боїв зі шкодою або засвітом від",
                   variable=v_hl).pack(side="left")
    v_hl_min = tk.IntVar(value=int(state.get("hl_min_v2", 6500)))   # v2: поріг 7000 → 6500 (21.12)
    tk.Spinbox(hl_row, from_=0, to=20000, increment=500, width=6, textvariable=v_hl_min).pack(side="left", padx=4)
    v_hl_best = tk.BooleanVar(value=state.get("hl_best", True))
    tk.Checkbutton(opts_frame, text="    + найкращий бій кожного запису — хайлайт завжди (навіть нижче порогу)",
                   variable=v_hl_best).pack(anchor="w")
    hc_row = tk.Frame(opts_frame)
    hc_row.pack(anchor="w", fill="x")
    tk.Label(hc_row, text="    Напис у хайлайті (на 30-й с і в кінці; порожньо — без напису):").pack(side="left")
    v_hl_cta = tk.StringVar(value=(settings.get("highlight_cta") or {}).get("text", ""))
    tk.Entry(hc_row, textvariable=v_hl_cta, width=40, font=("Segoe UI", 10)).pack(side="left", padx=4, fill="x",
                                                                                  expand=True)

    def save_hl_cta(*_):
        t = v_hl_cta.get().strip()
        if t != (settings.get("highlight_cta") or {}).get("text", ""):
            settings.setdefault("highlight_cta", {})["text"] = t
            try:
                save_setting(("highlight_cta", "text"), t)    # і для кнопки «Хайлайт» у боті
            except Exception as e:
                messagebox.showerror("Помилка", f"Не вдалося зберегти в settings.json: {e}")

    st = read_status(settings)
    if st and st.get("status") == "done" and not (work_dir(settings) / "jobs" / f"{st.get('job_id')}.imported").exists():
        tk.Label(setup, text="Є готовий результат, ще не імпортований у DaVinci — натисніть кнопку в DaVinci.",
                 fg="#a05a00", wraplength=700, justify="left").pack(anchor="w", **pad)

    btns = tk.Frame(root)                    # унизу вікна, поза прокруткою — завжди видно (на вкладці нарізки)
    btns.pack(fill="x", side="bottom", padx=6, pady=10, before=nb)

    def on_tab(_e=None):
        if prog.winfo_ismapped():
            return
        if nb.index("current") == 0:
            btns.pack(fill="x", side="bottom", padx=6, pady=10, before=nb)
        else:
            btns.pack_forget()
    nb.bind("<<NotebookTabChanged>>", on_tab, add="+")

    # ---------------------------------------------------------------- екран прогресу
    # «повний візуальний контроль»: дошка етапів (кожен запис × кожен етап), загальна смуга, журнал
    prog = tk.Frame(root)
    stage_lbl = tk.Label(prog, text="", font=("Segoe UI", 12, "bold"), anchor="w", justify="left", wraplength=900)
    stage_lbl.pack(fill="x", padx=16, pady=(12, 4))
    top = tk.Frame(prog)
    top.pack(fill="x", padx=16, pady=(0, 8))
    pct_lbl = tk.Label(top, text="0%", font=("Segoe UI", 24, "bold"), fg="#3fb96b", width=5, anchor="w")
    pct_lbl.pack(side="left")
    tcol = tk.Frame(top)
    tcol.pack(side="left", fill="x", expand=True, padx=(8, 0))
    bar = ttk.Progressbar(tcol, maximum=1000)
    bar.pack(fill="x", pady=(10, 4))
    total_lbl = tk.Label(tcol, text="", anchor="w", fg="#888")
    total_lbl.pack(fill="x")
    body = tk.Frame(prog)                     # етапи зліва, журнал справа — під широкий екран 16:10 / 16:9
    body.pack(fill="both", expand=True, padx=16)
    body.columnconfigure(0, weight=5, uniform="c")
    body.columnconfigure(1, weight=6, uniform="c")
    body.rowconfigure(1, weight=1)
    tk.Label(body, text="ЕТАПИ", anchor="w", fg="#888", font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w")
    tk.Label(body, text="ЖУРНАЛ", anchor="w", fg="#888", font=("Segoe UI", 9, "bold")).grid(row=0, column=1, sticky="w", padx=(12, 0))
    board_box = tk.Frame(body)
    board_box.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
    board = [None]
    log_frame, append = theme.console(body, height=14)
    log_frame.grid(row=1, column=1, sticky="nsew", padx=(12, 0), pady=(4, 0))
    pbtns = tk.Frame(prog)
    pbtns.pack(fill="x", padx=6, pady=10)

    q: queue.Queue = queue.Queue()
    cancel = threading.Event()
    t_start = [0.0]
    result = {}

    def show_total(frac: float):
        el = time.time() - t_start[0]
        left = f"   ·   залишилось ≈ {theme.mmss(el / frac - el)}" if 0.02 < frac < 1 else ""
        pct_lbl.config(text=f"{int(frac * 100)}%")
        total_lbl.config(text=f"Минуло {theme.mmss(el)}{left}")

    def tick_total():
        if result or not prog.winfo_exists():
            return
        if board[0] is not None:
            show_total(board[0].frac)
        root.after(1000, tick_total)

    def poll():
        try:
            while True:
                kind, data = q.get_nowait()
                if kind == "log":
                    append(data)
                elif kind == "botbtn":
                    bot_btn.config(text="🤖 Перезапустити Telegram-бота", state="normal")
                elif kind == "progress":
                    stage, frac = data
                    stage_lbl.config(text="▶ " + stage)
                    set_status("Працюю", "busy")
                    bar["value"] = frac * 1000
                    if board[0] is not None:
                        board[0].update(stage, frac)
                    show_total(frac)
                elif kind == "done":
                    result.update(data)
                    total = sum(len(r["shorts"]) for r in data["recordings"])
                    bar["value"] = 1000
                    if board[0] is not None:
                        board[0].finish(True)
                    show_total(1.0)
                    set_status(f"Готово · шортсів: {total}", "ok")
                    append(f"✓ Готово. Шортсів: {total}")
                    if data.get("chapters"):
                        append("— Таймкоди для YouTube (кнопка «📋 Копіювати таймкоди» внизу):")
                        append(data["chapters"])
                    total_lbl.config(text=f"Готово за {fmt_time(time.time() - t_start[0], 0)}")
                    if data.get("chapters_only"):
                        set_status("Таймкоди готові" if data.get("chapters") else "Боїв не знайдено",
                                   "ok" if data.get("chapters") else "warn")
                        stage_lbl.config(text=("✓ Таймкоди готові — «📋 Копіювати таймкоди» внизу.\n"
                                               f"Файл: {data.get('chapters_file')}") if data.get("chapters") else
                                         "Боїв на записі не знайдено — таймкодів немає.")
                    else:
                        stage_lbl.config(text=f"✓ Готово! Шортсів: {total}.\nПоверніться в DaVinci і натисніть "
                                              "Workspace → Scripts → Shorts Autocut ще раз — таймлайни зберуться.")
                    finish()
                elif kind in ("error", "cancelled"):
                    if board[0] is not None:
                        board[0].finish(False)
                    set_status("Скасовано" if kind == "cancelled" else "Помилка", "warn" if kind == "cancelled" else "err")
                    stage_lbl.config(text="Скасовано." if kind == "cancelled" else "✗ Помилка — див. журнал нижче.",
                                     fg="#a05a00" if kind == "cancelled" else "#b00020")
                    if kind == "error":
                        append("[ПОМИЛКА] " + data)
                        messagebox.showerror("Помилка", data)
                    finish()
        except queue.Empty:
            pass
        root.after(200, poll)

    def finish():
        stop_btn.pack_forget()
        if result.get("job_dir"):
            tk.Button(pbtns, text="Відкрити папку з результатами", command=lambda: open_folder(result["job_dir"])
                      ).pack(side="left", padx=10)

            def edit_subs():
                sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
                from autocut.main.subs_editor import SubsEditor
                SubsEditor(root, settings, Path(result["job_dir"]))

            tk.Button(pbtns, text="Редагувати субтитри…", command=edit_subs).pack(side="left")
        if result.get("chapters"):
            def copy_chapters():
                root.clipboard_clear()
                root.clipboard_append(result["chapters"])
                chap_btn.config(text="✓ Скопійовано — вставте в опис відео на YouTube")
            chap_btn = tk.Button(pbtns, text="📋 Копіювати таймкоди", command=copy_chapters)
            chap_btn.pack(side="left", padx=10)
            if result.get("chapters_file"):
                tk.Button(pbtns, text="📄 Відкрити файл", command=lambda: open_folder(result["chapters_file"])
                          ).pack(side="left")
        tk.Button(pbtns, text="Закрити", command=root.destroy).pack(side="right", padx=10)

    def start(only_chapters: bool = False):
        recs = [r for r, _, _m in recs_prof]
        if not recs:
            messagebox.showwarning("Немає запису", "Додайте хоча б один файл запису.")
            return
        missing = [r for r in recs if not Path(r).exists()]
        if missing:
            messagebox.showerror("Файл не знайдено", "\n".join(missing))
            return
        if v_sai.get() and not only_chapters:
            from autocut.core.speech_ai import available
            ok, why = available()
            if not ok:
                ans = messagebox.askyesnocancel(
                    "Повні фрази + субтитри — не встановлено",
                    "Для цієї галочки ще не встановлено бібліотеки (Silero VAD, faster-whisper).\n\n"
                    "«Так» — відкрити встановлення зараз (extra\\setup_speech_ai.bat, ~3 ГБ моделі); "
                    "після нього натисніть «Почати» ще раз.\n"
                    "«Ні» — почати без цієї функції (без субтитрів, межі мови — як раніше).\n"
                    "«Скасувати» — нічого не робити.")
                if ans is None:
                    return
                if ans:
                    bat = Path(__file__).resolve().parents[2] / "extra" / "setup_speech_ai.bat"
                    if os.name == "nt":
                        import subprocess
                        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(bat.parent.parent),
                                         creationflags=subprocess.CREATE_NEW_CONSOLE)  # type: ignore[attr-defined]
                    return
                v_sai.set(False)
        if not only_chapters and not v_sep.get() and (v_sai.get() or v_subs.get()):
            if not messagebox.askyesno(
                    "Субтитри без відділення голосу",
                    "Вимкнено «Відділяти голос від гри» — субтитри розпізнаватимуться з міксу разом зі "
                    "звуками гри, помилок буде набагато більше.\n\nВсе одно продовжити?"):
                return
        used = sorted({p for _, p, _m in recs_prof})
        if len(used) > 1:
            messagebox.showerror("Різні ігри", "В одному запуску — записи однієї гри. Зараз у списку: "
                                 + ", ".join(names.get(p, p) for p in used) + ". Приберіть зайві.")
            return
        prof = used[0]
        try:
            a = parse_time(e_from.get())
            b = parse_time(e_to.get())
        except ValueError as e:
            messagebox.showerror("Відрізок", str(e))
            return
        text_tpl = cta.get("1.0", "end").strip()
        try:
            day_n = int(v_day.get())
        except (tk.TclError, ValueError):
            day_n = 1
        text = text_tpl.replace("{день}", str(day_n)).replace("{day}", str(day_n))
        try:
            hl_min = max(0, int(v_hl_min.get()))
        except (tk.TclError, ValueError):
            hl_min = 6500
        state.update(day_n=day_n, day_date=date.today().isoformat(), cta_y_pct=int(v_cta_y.get()), hl_min_v2=hl_min)
        state.update(profile=prof, cta=text_tpl, render=v_render.get(), subtitles_on=v_subs.get(),
                     speech_ai_on=v_sai.get(), highlights_on=v_hl.get(), hl_best=v_hl_best.get(), separation=v_sep.get(), last_dir=state.get("last_dir") or str(Path(recs[0]).parent))
        save_state(settings, state)
        save_hl_cta()
        opts = JobOptions(recordings=[Path(r) for r in recs], profile_id=prof, cta_text=text, start=a, end=b,
                          render=v_render.get(), subtitles=v_subs.get(), separation=v_sep.get(),
                          speech_ai=v_sai.get(), highlights=v_hl.get(), hl_min=hl_min, hl_best=v_hl_best.get(),
                          cta_y=int(v_cta_y.get()) / 100,
                          modes={str(Path(r)): m for r, _, m in recs_prof if m},
                          zones={str(Path(r)): rec_zones[str(Path(r))] for r, _, _m in recs_prof
                                 if rec_zones.get(str(Path(r)))},
                          webcams={k: v for k, v in rec_cams.items()}, chapters_only=only_chapters)
        nb.pack_forget()
        btns.pack_forget()
        board[0] = theme.StageBoard([str(r) for r in recs])
        theme.board_widget(board_box, board[0], height=10).pack(fill="both", expand=True)
        prog.pack(fill="both", expand=True)
        root.after(1000, tick_total)
        h = QueueHandler(q)
        logging.getLogger().addHandler(h)
        append(f"Лог-файл: {log_file}")
        t_start[0] = time.time()
        threading.Thread(target=run_job_thread, args=(settings, opts, q, cancel), daemon=True).start()

    def stop():
        if messagebox.askyesno("Зупинити", "Зупинити обробку? Уже оброблені частини збережуться, "
                                           "наступний запуск продовжить з них."):
            cancel.set()
            stage_lbl.config(text="Зупиняю…")

    tk.Button(btns, text="Почати", font=("Segoe UI", 11, "bold"), bg="#3a7d44", fg="white", width=16,
              command=start).pack(side="right", padx=10)
    # лише таймкоди для YouTube: розпізнати бої на записі — без звуку, моментів і рендеру (швидше)
    tk.Button(btns, text="🕘 Лише таймкоди", width=16,
              command=lambda: start(only_chapters=True)).pack(side="right", padx=(0, 10))
    tk.Button(btns, text="Закрити", width=12, command=root.destroy).pack(side="right")

    # версія програми і відкат на збережену (backups\)
    tk.Label(btns, text=f"Версія {_upd.code_version()}", fg="#777").pack(side="left")

    def rollback_ui():
        from autocut.app.rollback_dialog import RollbackDialog
        RollbackDialog(root)
    tk.Button(btns, text="⏪ Відкат…", command=rollback_ui).pack(side="left", padx=6)

    def toggle_look():
        theme.set_enabled(not term)
        if messagebox.askyesno("Вигляд", ("Звичайний вигляд" if term else "Сучасний темний вигляд")
                               + " — після перезапуску вікна.\n\nЗакрити вікно зараз?"):
            root.destroy()
    tk.Button(btns, text="◐ Вигляд", command=toggle_look).pack(side="left", padx=6)

    # ---------------------------------------------------------------- режим розробника («antibiotik»)
    def selected_recording():
        sel = files.curselection()
        items = [r for r, _, _m in recs_prof]
        return items[sel[0]] if sel else (items[0] if items else None)

    dev_btn = tk.Button(btns, text="🛠 Розробник", width=14)

    def set_dev(on: bool):
        state["dev_mode"] = on
        save_state(settings, state)
        if on and not dev_btn.winfo_ismapped():
            dev_btn.pack(side="left", padx=10)
        elif not on:
            dev_btn.pack_forget()

    def show_dev():
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
        from autocut.app.dev_panel import open_dev_panel
        set_dev(True)
        open_dev_panel(root, settings, selected_recording, on_disable=lambda: set_dev(False))

    dev_btn.config(command=show_dev)
    if state.get("dev_mode"):
        dev_btn.pack(side="left", padx=10)
    key_buf = [""]

    def on_key(event):
        ch = (event.char or "").lower()
        if not ch or not ch.isprintable():
            return
        key_buf[0] = (key_buf[0] + ch)[-20:]
        from autocut.app.dev_panel import is_secret
        if is_secret(key_buf[0]):
            key_buf[0] = ""
            show_dev()

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
    root.bind_all("<Key>", on_key, add="+")
    stop_btn = tk.Button(pbtns, text="Зупинити", command=stop)
    stop_btn.pack(side="right", padx=10)

    # Telegram-бот під час обробки: вкладки сховані — тож перезапуск бота тут (обробку не перериває)
    def restart_bot():
        bot_btn.config(text="⏳ Перезапускаю бота…", state="disabled")

        def work():
            try:
                from autocut.bot.setup_telegram import bot_running, start_bot
                start_bot()
                for _ in range(40):
                    time.sleep(0.25)
                    if bot_running():
                        break
                ok = bot_running()
                q.put(("log", "🤖 Telegram-бот перезапущено — натисніть кнопку в боті" if ok else
                       "[ПОМИЛКА] Telegram-бот не запустився — див. C:\\ShortsTool\\work\\logs\\telegram_bot*.log"))
            except Exception as e:  # noqa: BLE001
                q.put(("log", f"[ПОМИЛКА] Перезапуск Telegram-бота: {e}"))
            q.put(("botbtn", None))                   # кнопку повертає головний потік (poll)
        threading.Thread(target=work, daemon=True).start()
    bot_btn = tk.Button(pbtns, text="🤖 Перезапустити Telegram-бота", command=restart_bot)
    bot_btn.pack(side="right")

    def on_close():
        if prog.winfo_ismapped() and not result and not cancel.is_set() and stop_btn.winfo_ismapped():
            if not messagebox.askyesno("Вийти", "Обробка ще триває. Перервати й закрити?"):
                return
            cancel.set()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(200, poll)
    if preselected:
        root.after(300, lambda: stage_lbl.config(text=""))
    root.mainloop()


def open_folder(path: str):
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]


def rec_day(state: dict, rec: Path) -> int:
    """Номер дня для заклику ({день}) — як у вікні: день із вікна + скільки днів минуло до дати запису."""
    from datetime import date, datetime
    from autocut.core.recording import _stamp
    try:
        base = date.fromisoformat(state.get("day_date", ""))
    except ValueError:
        return max(1, int(state.get("day_n", 1) or 1))
    t = _stamp(rec.stem)
    try:
        d = t.date() if t else datetime.fromtimestamp(rec.stat().st_mtime).date()
    except OSError:
        d = date.today()
    return max(1, int(state.get("day_n", 1) or 1) + (d - base).days)


def auto_options(settings: dict, recs: list[Path], state: dict | None = None) -> JobOptions:
    """Налаштування, які востаннє були у вікні програми (для нарізки з бота: «✂ Нарізати необроблені стріми»).
    Рамки — з профілю (підтверджені раніше), режим — «Шкода», вебка — як знайде програма."""
    state = load_state(settings) if state is None else state
    tpl = str(state.get("cta") or "")
    day = rec_day(state, recs[0]) if recs else 1
    cta_y = state.get("cta_y_pct")
    return JobOptions(
        recordings=recs, profile_id=state.get("profile") or "wot",
        cta_text=tpl.replace("{день}", str(day)).replace("{day}", str(day)),
        render=bool(state.get("render", True)), subtitles=bool(state.get("subtitles_on", False)),
        separation=bool(state.get("separation", True)), speech_ai=bool(state.get("speech_ai_on", False)),
        highlights=bool(state.get("highlights_on", True)), hl_min=int(state.get("hl_min_v2", 6500)),
        hl_best=bool(state.get("hl_best", True)), cta_y=(int(cta_y) / 100 if cta_y else None))


def run_cli(settings, opts: JobOptions, hb_every: float = 10.0) -> int:
    """Обробка без вікна (з бота: «✂ Нарізати необроблені стріми»). Як у вікні — статус з відсотком раз на 10 с,
    щоб бот не думав, що обробка зупинилась (довге «Розпізнавання екрану»); будь-яка помилка — у статус."""
    info = {"stage": "", "percent": 0}
    hb = Heartbeat(settings, info)
    hb.every = hb_every

    def cb(stage, frac):
        info["stage"], info["percent"] = stage, int(frac * 100)

    hb.start()
    try:
        res = Job(settings, opts, Progress(callback=cb)).run()
    except UserError as e:
        write_status(settings, status="error", message=str(e))
        print(f"\n[ПОМИЛКА] {e}")
        return 1
    except Exception as e:  # noqa: BLE001
        logging.getLogger("run_job").error("Непередбачена помилка:\n%s", traceback.format_exc())
        write_status(settings, status="error", message=f"{type(e).__name__}: {e}")
        return 1
    finally:
        hb.stop = True
        hb.join(hb_every + 5)
    print(f"\nРезультат: {res['job_dir']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Автонарізка шортсів")
    ap.add_argument("--cli", nargs="*", help="без вікна: файли записів")
    ap.add_argument("--auto", action="store_true", help="з --cli: налаштування, як востаннє у вікні програми")
    ap.add_argument("--profile", default="wot")
    ap.add_argument("--cta", default="")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--subtitles", action="store_true", help="зробити субтитри (експериментально)")
    ap.add_argument("--no-separation", action="store_true")
    args = ap.parse_args()
    settings = load_settings()
    log_file = setup_logging("run_job", work_dir(settings) / "logs")

    st = read_status(settings)
    if st and st.get("status") == "running" and time.time() - st.get("heartbeat", 0) < 60:
        msg = f"Обробка вже йде ({st.get('stage', '')}, {st.get('percent', 0)} %). Дочекайтесь завершення."
        if args.cli is None:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo("Автонарізка шортсів", msg)
            r.destroy()
        else:
            print(msg)
        return 1

    if args.cli is not None:
        if args.auto:
            opts = auto_options(settings, [Path(p) for p in args.cli])
        else:
            opts = JobOptions(recordings=[Path(p) for p in args.cli], profile_id=args.profile, cta_text=args.cta,
                              start=parse_time(args.start), end=parse_time(args.end), render=not args.no_render,
                              subtitles=args.subtitles, separation=not args.no_separation,
                              speech_ai=bool(settings.get("speech_ai", {}).get("enabled", False)))
        return run_cli(settings, opts)
    gui(settings, log_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
