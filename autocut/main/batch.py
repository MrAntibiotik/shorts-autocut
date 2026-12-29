"""Нарізка всіх необроблених стрімів (кнопка в боті «✂ Нарізати необроблені стріми»).

Необроблений стрім — відео в папці стрімів (settings.paths.recordings_dir), якого немає в жодному результаті
(job_*/job.json → recordings[].path). Не беремо: файли вебкамери («…_webcam.mkv»), записи реплеїв EU,
файли, що ще пишуться (змінювались < 5 хв тому), і дрібні (< 100 МБ).

Записи нарізаються по одному окремим процесом `tools\\run_job.py --auto --cli <запис>` — з тими самими
налаштуваннями, що востаннє були у вікні програми (заклик, хайлайти, субтитри…). Черга зберігається у
work\\batch_queue.json: якщо бот перезапуститься, нарізка продовжиться з наступного запису.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("batch")

ROOT = Path(__file__).resolve().parents[2]
VIDEO_EXTS = (".mkv", ".mp4", ".mov", ".flv")
MIN_BYTES = 100 * 1024 * 1024
MIN_AGE_S = 300
_NO_WINDOW = 0x08000000


def queue_file(settings: dict) -> Path:
    from autocut.core.config import work_dir
    return work_dir(settings) / "batch_queue.json"


def processed_names(settings: dict) -> set[str]:
    """Імена записів, з яких уже є результат (у будь-якій папці результатів)."""
    from autocut.bot.telegram_bot import list_jobs, load_job
    names = set()
    for jd in list_jobs(settings):
        for rec in (load_job(jd) or {}).get("recordings", []):
            p = rec.get("path") if isinstance(rec, dict) else None
            if p:
                names.add(Path(p).name.casefold())
    return names


def _replay_videos(settings: dict) -> set[str]:
    """Відео EU-реплеїв (шлях записано в <реплей>.recorded) — це не стріми."""
    out = set()
    try:
        from autocut.eu.replay_state import load
        d = Path(load(settings).get("replays_dir") or "")
        for m in d.glob("*.recorded") if d.is_dir() else []:
            txt = m.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                out.add(Path(txt).name.casefold())
    except Exception as e:  # noqa: BLE001
        log.debug("Реплеї: %s", e)
    return out


def unprocessed(settings: dict, now: float | None = None) -> list[Path]:
    """Необроблені стріми, від старіших до новіших."""
    from autocut.core.config import recordings_dir
    d = recordings_dir(settings)
    if not d.is_dir():
        return []
    now = now or time.time()
    suffix = str(((settings.get("recording") or {}).get("separate") or {}).get("webcam_file_suffix")
                 or "_webcam").casefold()
    skip = processed_names(settings) | _replay_videos(settings)
    out = []
    for p in d.iterdir():
        try:
            if (not p.is_file() or p.suffix.lower() not in VIDEO_EXTS or suffix in p.stem.casefold()
                    or p.name.casefold() in skip):
                continue
            st = p.stat()
            if st.st_size < MIN_BYTES or now - st.st_mtime < MIN_AGE_S:
                continue
        except OSError:
            continue
        out.append(p)
    return sorted(out, key=lambda p: p.stat().st_mtime)


def load_queue(settings: dict) -> dict:
    try:
        return json.loads(queue_file(settings).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_queue(settings: dict, q: dict | None) -> None:
    f = queue_file(settings)
    if not q:
        f.unlink(missing_ok=True)
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def job_cmd(rec: Path) -> list[str]:
    exe = ROOT / "venv" / "Scripts" / "python.exe"
    if not exe.exists():
        import sys
        exe = Path(sys.executable)
    return [str(exe), str(ROOT / "tools" / "run_job.py"), "--auto", "--cli", str(rec)]


def cli_job_running() -> bool:
    """Чи працює вже нарізка без вікна (run_job.py --cli). Потрібно після перезапуску бота (оновлення):
    стрім, який різався, доробляється сам, і його не можна запускати вдруге паралельно."""
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
                              "ForEach-Object { $_.CommandLine }"],
                             capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW).stdout or ""
    except Exception as e:  # noqa: BLE001
        log.debug("Список процесів: %s", e)
        return False
    return any("run_job.py" in line and "--cli" in line for line in out.splitlines())


def processing_busy(settings: dict) -> bool:
    """Іде інша обробка: у вікні програми або нарізка, що лишилась від попереднього запуску бота."""
    from autocut.core.resolve_export import read_status
    st = read_status(settings) or {}
    if st.get("status") == "running" and time.time() - float(st.get("heartbeat") or 0) < 120:
        return True
    if replay_recording(settings):
        return True
    return cli_job_running()


def replay_recording(settings: dict) -> bool:
    """Іде запис реплею (гра + OBS + розпізнавання екрана). Нарізка стріму в цей час забирає відеокарту —
    розпізнавання напису камери й кінця бою не встигає, тож новий стрім не починаємо, поки запис не скінчиться."""
    try:
        from autocut.eu.replay_state import busy, effective
        return busy(Path(effective(settings)["replays_dir"]))
    except Exception:  # noqa: BLE001
        return False


class BatchRunner:
    """Нарізає записи з черги по одному. notify(text) — повідомлення власнику."""

    def __init__(self, settings: dict, notify=None, run=None):
        self.settings = settings
        self.notify = notify or (lambda text: None)
        self.run = run or self._run_process          # підміняється в тестах
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.current: str = ""

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, files: list[Path] | None = None) -> bool:
        """Нова черга (files) або продовження збереженої. False — уже йде."""
        if self.running():
            return False
        if files is not None:
            save_queue(self.settings, {"files": [str(f) for f in files], "done": [], "failed": [],
                                       "started": time.time()})
        if not load_queue(self.settings).get("files"):
            return False
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        """Після поточного запису — не брати наступний (поточний доробиться)."""
        self.stop_flag.set()
        q = load_queue(self.settings)
        if q:
            q["files"] = []
            save_queue(self.settings, q)

    def status(self) -> tuple[int, int, str]:
        q = load_queue(self.settings)
        done = len(q.get("done", [])) + len(q.get("failed", []))
        return done, done + len(q.get("files", [])), self.current

    def _run_process(self, rec: Path) -> int:
        kw = {"cwd": str(ROOT)}
        if os.name == "nt":
            kw["creationflags"] = _NO_WINDOW
        return subprocess.run(job_cmd(rec), **kw).returncode

    def _loop(self) -> None:
        while not self.stop_flag.is_set():
            q = load_queue(self.settings)
            files = q.get("files") or []
            if not files:
                break
            if processing_busy(self.settings):         # у вікні програми йде інша обробка — чекаємо
                time.sleep(30)
                continue
            from autocut.core import gaming
            if gaming.user_playing(self.settings):    # рішення користувача 29.12: поки він грає — не нарізаємо
                time.sleep(30)
                continue
            rec = Path(files[0])
            total = len(files) + len(q.get("done", [])) + len(q.get("failed", []))
            n = total - len(files) + 1
            self.current = rec.name
            ok = False
            if rec.name.casefold() in processed_names(self.settings):   # уже нарізано (напр. до перезапуску бота)
                ok = True
            elif rec.exists():
                self.notify(f"✂ Нарізаю стрім {n} з {total}: {rec.name}")
                log.info("Пакетна нарізка %d/%d: %s", n, total, rec)
                try:
                    ok = self.run(rec) == 0
                except Exception as e:  # noqa: BLE001
                    log.warning("Нарізка %s: %s", rec.name, e)
            if not ok:
                self.notify(f"⚠️ Стрім {rec.name} нарізати не вдалося — беру наступний. Деталі — у журналі run_job.")
            q = load_queue(self.settings)
            q["files"] = [f for f in q.get("files", []) if f != str(rec)]
            q.setdefault("done" if ok else "failed", []).append(str(rec))
            save_queue(self.settings, q)
        self.current = ""
        q = load_queue(self.settings)
        if q and not q.get("files"):
            done, failed = len(q.get("done", [])), len(q.get("failed", []))
            self.notify(f"✅ Нарізку стрімів завершено: готово {done}"
                        + (f", не вдалося {failed}" if failed else "") + ". Шортси — у «📋 Нові шортси на перевірку».")
            save_queue(self.settings, None)
