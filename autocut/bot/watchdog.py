"""Бот працює завжди: незалежний від вікна запуск і «сторож» у Планувальнику завдань Windows.

* launch() — бот стартує окремим процесом, не дочірнім для вікна програми (DETACHED + вихід із Job-об'єкта):
  закриття вікна, DaVinci чи консолі його не зупиняє.
* Сторож — завдання Планувальника «Rizak Telegram Bot»: раз на 6 годин запускає бота з --watchdog. Якщо бот уже
  працює — новий процес одразу виходить (замок на порту), тож дубля не буває; якщо бот упав — він знову працює.
* Після перезавантаження ПК: ярлик в автозапуску і завдання «… (вхід у Windows)» — бот стартує одразу після входу.
* Автозапуск увімкнено завжди (рішення користувача 21.12), поки його не вимкнули галочкою в програмі
  («autostart_off» у config/telegram.json). «⏹ Зупинити» — до наступного «▶ Запустити» або перезавантаження.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

log = logging.getLogger("bot.watchdog")

ROOT = Path(__file__).resolve().parents[2]
STARTUP_LNK = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/Shorts Telegram Bot.lnk"
TASK = "Rizak Telegram Bot"
TASK_LOGON = "Rizak Telegram Bot (logon)"
EVERY_H = 6                            # рішення користувача 21.12: перевірка раз на 6 годин
_NO_WINDOW = 0x08000000
_DETACHED, _NEW_GROUP, _BREAKAWAY = 0x00000008, 0x00000200, 0x01000000


def bot_cmd(*args: str) -> list[str]:
    exe = ROOT / "venv" / "Scripts" / ("pythonw.exe" if os.name == "nt" else "python")
    return [str(exe), str(ROOT / "tools" / "telegram_bot.py"), *args]


def launch(*args: str) -> None:
    """Запуск бота окремо від вікна програми."""
    cmd = bot_cmd(*args)
    if os.name != "nt":
        subprocess.Popen(cmd, cwd=str(ROOT), start_new_session=True)
        return
    try:
        subprocess.Popen(cmd, cwd=str(ROOT), creationflags=_DETACHED | _NEW_GROUP | _BREAKAWAY, close_fds=True)
    except OSError:                       # Job-об'єкт не дозволяє вийти — хоча б окрема група процесів
        subprocess.Popen(cmd, cwd=str(ROOT), creationflags=_DETACHED | _NEW_GROUP, close_fds=True)


def _schtasks(*args: str) -> subprocess.CompletedProcess | None:
    if os.name != "nt":
        return None
    try:
        return subprocess.run(["schtasks", *args], capture_output=True, creationflags=_NO_WINDOW, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("Планувальник завдань: %s", e)
        return None


def installed() -> bool:
    r = _schtasks("/Query", "/TN", TASK)
    return bool(r and r.returncode == 0)


def ensure(on: bool) -> bool:
    """Увімкнути / вимкнути сторожа. True — стан як просили."""
    if os.name != "nt":
        return False
    if not on:
        if installed():
            _schtasks("/Delete", "/TN", TASK, "/F")
        _schtasks("/Delete", "/TN", TASK_LOGON, "/F")
        return True
    exe, script = bot_cmd()[:2]
    tr = f'"{exe}" "{script}" --watchdog'
    r = _schtasks("/Create", "/TN", TASK, "/TR", tr, "/SC", "HOURLY", "/MO", str(EVERY_H), "/F")
    ok = bool(r and r.returncode == 0)
    if not ok and r is not None:
        log.warning("Сторожа бота не створено: %s", (r.stderr or r.stdout or b"").decode("cp866", "replace")[-300:])
    # запуск при вході у Windows (через 30 с — щоб з'явився інтернет); без прав адміністратора може не вийти —
    # тоді працює ярлик в автозапуску
    r = _schtasks("/Create", "/TN", TASK_LOGON, "/TR", f'"{exe}" "{script}" --watchdog --delay 30',
                  "/SC", "ONLOGON", "/F")
    if not (r and r.returncode == 0) and r is not None:
        log.info("Завдання «при вході» не створено (потрібні права адміністратора) — лишається ярлик в автозапуску")
    return ok


def make_lnk() -> bool:
    """Ярлик бота в папці «Автозавантаження» Windows."""
    if os.name != "nt":
        return False
    exe, script = bot_cmd()[:2]
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{STARTUP_LNK}');"
          f"$s.TargetPath='{exe}';$s.Arguments='\"{script}\"';"
          f"$s.WorkingDirectory='{ROOT}';$s.Save()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, creationflags=_NO_WINDOW,
                       timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("Ярлик автозапуску: %s", e)
    return STARTUP_LNK.exists()


def autostart_off() -> bool:
    from autocut.bot.telegram_bot import load_cfg
    return bool(load_cfg().get("autostart_off"))


def ensure_autostart() -> None:
    """Бот запускається з Windows і перевіряється сторожем — якщо автозапуск не вимкнули самі."""
    if os.name != "nt" or autostart_off():
        return
    if not STARTUP_LNK.exists() and make_lnk():
        log.info("Автозапуск бота з Windows увімкнено")
    ensure(True)
