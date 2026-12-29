"""Рішення користувача 29.12: поки він грає, Різак нічого не обробляє (ffmpeg, розпізнавання, рендер).

Гра — WorldOfTanks.exe, запущений НЕ Різаком: під час запису реплею (гру відкрив сам Різак) обробка йде як завжди.
Обробка не скасовується, а стоїть на паузі (ffmpeg чекає, поки ми не читаємо його вихід) і після гри йде далі."""
from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

log = logging.getLogger("autocut")

GAME_PROCESSES = ("worldoftanks.exe",)
CHECK_EVERY_S = 20.0
WAIT_STEP_S = 15.0

_cache = {"at": 0.0, "value": False}
_settings: dict = {}


def configure(settings: dict | None) -> None:
    """Налаштування для перевірок (enabled і папка реплеїв). Викликається на початку обробки."""
    global _settings
    _settings = settings or {}


def enabled(settings: dict | None = None) -> bool:
    return bool(((settings or _settings).get("gaming") or {}).get("pause_processing", True))


def _game_process_running() -> bool:
    if os.name != "nt":
        return False
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
                           timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    names = {line.split('","')[0].strip('"').lower() for line in r.stdout.splitlines() if line.startswith('"')}
    return any(n in names for n in GAME_PROCESSES)


def _our_replay_recording(settings: dict) -> bool:
    """Гру відкрив сам Різак для запису реплею — це не «користувач грає»."""
    try:
        from autocut.eu.replay_state import busy, effective
        return busy(Path(effective(settings)["replays_dir"]))
    except Exception:  # noqa: BLE001
        return False


def user_playing(settings: dict | None = None, fresh: bool = False) -> bool:
    """Чи грає користувач зараз (кеш CHECK_EVERY_S секунд)."""
    settings = settings or _settings
    if not enabled(settings):
        return False
    if not fresh and time.time() - _cache["at"] < CHECK_EVERY_S:
        return _cache["value"]
    value = _game_process_running() and not _our_replay_recording(settings)
    _cache.update(at=time.time(), value=value)
    return value


def wait_while_playing(settings: dict | None = None, cancel=None, on_pause=None) -> float:
    """Чекає, поки користувач грає. cancel() -> True — перестати чекати. on_pause(True/False) — початок/кінець
    паузи (для вікна/картки). Повертає, скільки секунд чекали."""
    if not user_playing(settings):
        return 0.0
    t0 = time.time()
    log.info("🎮 Йде гра — обробка на паузі до її закінчення")
    if on_pause:
        on_pause(True)
    try:
        while user_playing(settings, fresh=True):
            if cancel and cancel():
                break
            time.sleep(WAIT_STEP_S)
    finally:
        if on_pause:
            on_pause(False)
    waited = time.time() - t0
    log.info("Гру закрито — продовжую обробку (пауза %.0f хв)", waited / 60)
    return waited
