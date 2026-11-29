"""Таймкоди для YouTube (розділи відео) з нарізки стріму.

    00:00 — Початок
    03:40 — Бій 1 — 3 567 шкоди · 700 засвіту
    11:05 — Бій 2 — 4 120 засвіту · 900 шкоди

Час — від початку запису; кілька записів одного стріму — підряд (зсув = тривалість попередніх).
Першою стоїть більша з величин «шкода» / «засвіт». Вимоги YouTube: перший — 00:00, розділів ≥ 3,
кожен ≥ 10 с — ближчі бої зсуваються, щоб YouTube прийняв розділи.
"""

from __future__ import annotations

from pathlib import Path

FILE_NAME = "Таймкоди для YouTube.txt"
MIN_GAP_S = 10.0


def _num(v: int) -> str:
    return f"{int(v):,}".replace(",", " ")


def battle_title(n: int, dmg: int, ast: int) -> str:
    parts = [(int(dmg or 0), "шкоди"), (int(ast or 0), "засвіту")]
    parts.sort(key=lambda p: -p[0])
    stats = " · ".join(f"{_num(v)} {w}" for v, w in parts if v > 0)
    return f"Бій {n} — {stats}" if stats else f"Бій {n}"


def fmt(t: float, long: bool) -> str:
    t = int(max(0, t))
    h, m, s = t // 3600, t // 60 % 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if long else f"{m:02d}:{s:02d}"


def brief(battles: list[dict]) -> list[dict]:
    """Коротко про бої запису (для job.json): початок, кінець, шкода, засвіт."""
    out = []
    for b in battles:
        out.append({"index": b.get("index"), "start": round(float(b.get("start") or 0), 2),
                    "end": round(float(b.get("end") or b.get("stop") or 0), 2),
                    "damage": int(b.get("damage_total") or 0), "assist": int(b.get("assist_total") or 0)})
    return out


def build(recordings: list[dict]) -> list[tuple[float, str]]:
    """recordings: [{"duration": с, "battles": brief(...)}] у порядку стріму → [(секунда, підпис)]."""
    rows: list[tuple[float, str]] = [(0.0, "Початок")]
    offset, n = 0.0, 0
    for rec in recordings:
        for b in sorted(rec.get("battles") or [], key=lambda x: x["start"]):
            n += 1
            t = offset + float(b["start"])
            t = max(t, rows[-1][0] + MIN_GAP_S)
            rows.append((t, battle_title(n, b.get("damage", 0), b.get("assist", 0))))
        offset += float(rec.get("duration") or 0)
    return rows


def text(rows: list[tuple[float, str]]) -> str:
    if len(rows) < 2:
        return ""
    long = rows[-1][0] >= 3600
    return "\n".join(f"{fmt(t, long)} — {label}" for t, label in rows)


def write(job_dir: Path, recordings: list[dict]) -> str:
    """Пише «Таймкоди для YouTube.txt» у папку нарізки. Повертає текст ('' — боїв немає)."""
    rows = build(recordings)
    body = text(rows)
    if body:
        Path(job_dir).mkdir(parents=True, exist_ok=True)
        (Path(job_dir) / FILE_NAME).write_text(body + "\n", encoding="utf-8-sig")
    return body


def write_named(folder: Path, recordings: list[Path], recs: list[dict]) -> tuple[Path | None, str]:
    """«🕘 Лише таймкоди»: файл «Таймкоди — <перший запис>.txt» у папці folder. (шлях, текст)."""
    body = text(build(recs))
    if not body:
        return None, ""
    Path(folder).mkdir(parents=True, exist_ok=True)
    stem = Path(recordings[0]).stem if recordings else "стрім"
    path = Path(folder) / f"Таймкоди — {stem}.txt"
    path.write_text(body + "\n", encoding="utf-8-sig")
    return path, body


def latest_path(settings: dict) -> Path:
    from autocut.core.resolve_export import jobs_dir
    return jobs_dir(settings) / "chapters_latest.json"


def publish_latest(settings: dict, body: str, source: str, file: Path | str | None) -> None:
    """Останні таймкоди — для бота: він помічає новий файл і надсилає їх у Telegram (і після «Лише таймкоди»)."""
    import json
    import time
    if not body:
        return
    try:
        latest_path(settings).write_text(json.dumps({"time": time.time(), "source": source, "text": body,
                                                     "file": str(file or "")}, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    except OSError:
        pass


def read_latest(settings: dict) -> dict | None:
    import json
    try:
        return json.loads(latest_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def from_job(job: dict) -> str:
    """Текст таймкодів з job.json (і для старих нарізок, якщо в них є бої)."""
    if job.get("chapters"):
        return str(job["chapters"])
    recs = [{"duration": r.get("duration") or 0, "battles": r.get("battles") or []} for r in job.get("recordings") or []]
    return text(build(recs))
