"""Гра займає не весь кадр запису (вікно гри менше за кадр OBS) — обрізаємо до гри перед нарізкою.

Рамки профілю (лічильники, мінімапа, таймер, повідомлення про шкоду) — частки ВСЬОГО кадру. Якщо гра
відтворювалась у вікні, меншому за кадр OBS, решта кадру чорна, і рамки показують на чорне: замість мінімапи —
чорний квадрат, лічильники — чорні, гра зсунута. Тут: знаходимо прямокутник гри (ffmpeg cropdetect у кількох
місцях запису) і, якщо гра помітно менша за кадр, робимо копію запису лише з грою, розтягнуту до розміру кадру
(пропорції — як у гри). Оригінальний запис не змінюється; копію після нарізки видаляємо.
"""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from autocut.core.media import _NO_WINDOW, find_tool, probe

log = logging.getLogger(__name__)

FULL_SHARE = 0.92          # гра займає ≥ 92 % площі кадру — нічого не робимо
SAMPLES = (0.15, 0.3, 0.45, 0.6, 0.75, 0.9)
CROP_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def _detect_at(ffmpeg: str, path: Path, t: float) -> tuple[int, int, int, int] | None:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "12", "-an",
           "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=120, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = CROP_RE.findall(res.stderr.decode("utf-8", "replace"))
    if not found:
        return None
    w, h, x, y = map(int, found[-1])
    return (w, h, x, y) if w > 0 and h > 0 else None


def detect(settings: dict, path: Path) -> tuple[int, int, int, int] | None:
    """(w, h, x, y) прямокутника гри, якщо вона помітно менша за кадр; None — гра на весь кадр або не ясно."""
    info = probe(settings, path)
    W, H = info.width, info.height
    ffmpeg = find_tool(settings, "ffmpeg")
    boxes = []
    for share in SAMPLES:
        b = _detect_at(ffmpeg, path, info.duration * share)
        if b and b[0] >= W * 0.25 and b[1] >= H * 0.25:      # майже чорний кадр (завантаження) — не рахуємо
            boxes.append(b)
    if len(boxes) < 3:
        return None
    x0 = min(b[2] for b in boxes)                             # об'єднання: темні сцени не «з'їдають» гру
    y0 = min(b[3] for b in boxes)
    x1 = max(b[2] + b[0] for b in boxes)
    y1 = max(b[3] + b[1] for b in boxes)
    w, h = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
    if w * h >= FULL_SHARE * W * H:
        return None
    return w, h, x0, y0


def out_size(w: int, h: int, W: int, H: int) -> tuple[int, int]:
    """Розмір копії: висота кадру, пропорції гри (ті самі 16:9 — рівно W×H)."""
    if abs(w / h - W / H) <= 0.03 * (W / H):
        return W, H
    return max(2, round(H * w / h / 2) * 2), H


def crop_to_game(settings: dict, path: Path) -> Path | None:
    """Копія запису лише з грою (див. вище). None — обрізати не треба (або не вдалося — тоді як було)."""
    path = Path(path)
    try:
        box = detect(settings, path)
    except Exception as e:  # noqa: BLE001
        log.warning("Не вдалося перевірити, чи гра на весь кадр: %s", e)
        return None
    if not box:
        return None
    info = probe(settings, path)
    w, h, x, y = box
    ow, oh = out_size(w, h, info.width, info.height)
    log.info("Гра займає не весь кадр запису (%dx%d з %dx%d, зсув %d,%d) — обрізаю до гри → %dx%d",
             w, h, info.width, info.height, x, y, ow, oh)
    ffmpeg = find_tool(settings, "ffmpeg")
    out = path.parent / "_гра" / (path.stem + ".mp4")       # та сама назва — ті самі назви шортсів
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = f"crop={w}:{h}:{x}:{y},scale={ow}:{oh}:flags=lanczos"
    for venc in (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "18", "-b:v", "0"],
                 ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16"]):
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", "-i", str(path), "-map", "0:v:0",
               "-map", "0:a?", "-vf", vf] + venc + ["-pix_fmt", "yuv420p", "-c:a", "copy", str(out)]
        res = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW)
        if res.returncode == 0 and out.exists() and out.stat().st_size > 1000:
            return out
        log.warning("Обрізка до гри (%s) не вдалась: %s", venc[1], res.stderr.decode("utf-8", "replace")[-300:])
    remove(out)
    return None


def remove(copy: Path | None) -> None:
    if not copy:
        return
    try:
        Path(copy).unlink(missing_ok=True)
        Path(copy).parent.rmdir()
    except OSError:
        pass
