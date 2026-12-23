"""Реплеї підписників з сайту каналу (www.mrantibiotik.com, розділ «Реплеї підписників»).

Лише на ваше натискання кнопки «👥 Опрацювати реплеї підписників» у розділі реплеїв бота:
  1) Різак питає в сайту схвалені вами реплеї, з яких ще немає нарізки;
  2) скачує кожен новий файл і кладе в чергу запису (як реплей, надісланий у бот), без порогів шкоди;
  3) після готового шортса позначає на сайті «✓ Нарізка готова» — підписник бачить це у своєму кабінеті.

Доступ — за секретним ключем: він зберігається в config\\telegram.json (site_key) і має збігатися зі змінною
RIZAK_KEY у налаштуваннях Vercel. Ключ Різак створює сам при першому натисканні й показує власнику в боті.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("replays")

SITE = "https://www.mrantibiotik.com"
UA = "Rizak/1.0 (subscriber replays)"
MAX_BYTES = 12 * 1024 * 1024          # сайт приймає до 10 МБ
MAP_FILE = "site_replays.json"        # у папці реплеїв: назва реплею -> id на сайті


class KeyError_(RuntimeError):
    """Сайт не прийняв ключ (RIZAK_KEY не задано у Vercel або інший)."""


def site_url(cfg: dict) -> str:
    return str(cfg.get("site_url") or SITE).rstrip("/")


def ensure_key(cfg: dict, save) -> tuple[str, bool]:
    """(ключ, новий?) — створюється один раз і зберігається в config\\telegram.json."""
    key = str(cfg.get("site_key") or "")
    if len(key) >= 24:
        return key, False
    cfg["site_key"] = key = secrets.token_urlsafe(32)
    save(cfg)
    return key, True


def _call(url: str, key: str, body: dict | None = None, timeout: float = 30) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"x-rizak-key": key, "User-Agent": UA, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise KeyError_("сайт не прийняв ключ") from e
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error") or ""
        except Exception:  # noqa: BLE001
            msg = ""
        raise RuntimeError(f"сайт відповів {e.code} {msg}".strip()) from e


def feed(cfg: dict, key: str) -> list[dict]:
    """Схвалені й ще не нарізані: [{id, url, nick, tank, tier, map, dmg, assist, kills, ver}]."""
    return list(_call(f"{site_url(cfg)}/api/page?v=rp&a=feed", key).get("items") or [])


def mark_cut(cfg: dict, key: str, rid: str) -> None:
    _call(f"{site_url(cfg)}/api/page?v=rp&a=cut", key, {"rid": rid})


def download(url: str, timeout: float = 60) -> bytes:
    if not re.match(r"^https://[\w.-]+\.blob\.vercel-storage\.com/", url):
        raise RuntimeError("невідоме посилання на файл")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise RuntimeError("файл завеликий")
    return data


def file_name(rid: str) -> str:
    """Назва реплею в черзі: sub_<id з сайту>.wotreplay."""
    return "sub_" + re.sub(r"[^\w\-]+", "_", str(rid))[:70] + ".wotreplay"


def load_map(replays_dir: Path) -> dict:
    try:
        return json.loads((Path(replays_dir) / MAP_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def remember(replays_dir: Path, stem: str, rid: str) -> None:
    m = load_map(replays_dir)
    m[stem] = rid
    p = Path(replays_dir) / MAP_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")


def rid_of(replay_path: str | Path) -> str | None:
    """Id на сайті для реплею з черги (None — реплей не з сайту)."""
    p = Path(replay_path)
    return load_map(p.parent).get(p.stem)
