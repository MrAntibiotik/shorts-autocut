# -*- coding: utf-8 -*-
"""Інтро каналу MR_ANTIBIOTIK — один шаблон для будь-якого відео (4 с, 60 fps, зі звуком).

Будь-який розмір кадру: 16:9, 16:10, 9:16 (шортс) — елементи масштабуються самі.
Необов'язковий напис під конкретне відео (--text), напр. «7 412 шкоди» чи «Тигр на Прохорівці».

Запуск:
  python gen_intro.py                                   → intro_16x9.mp4 (1920×1080)
  python gen_intro.py --size 1080x1920 -o intro_9x16.mp4
  python gen_intro.py --size 2560x1600 --text "7 412 шкоди" -o intro_battle.mp4
  python gen_intro.py --nick MR_ANTIBIOTIK --tag "WORLD OF TANKS"

Потрібно: Python 3.9+, pip install pillow numpy; ffmpeg у PATH (або --ffmpeg шлях).
"""
from __future__ import annotations

import argparse
import math
import random
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
FONTS = HERE.parent / "opener_16x10" / "fonts"
F_BLACK = FONTS / "InterDisplay-Black.otf"
F_MONO = FONTS / "DejaVuSansMono-Bold.ttf"
F_TEXT = FONTS / "Inter-Bold.otf"

YEL = (245, 196, 0)
WHITE = (255, 255, 255)
BG = (10, 12, 15)
FPS, DUR, SR = 60, 4.0, 48000

# ---- таймлайн (с) ----
T_CORNERS = (0.05, 0.45)     # кутові рамки
T_SWEEP = (0.30, 0.75)       # жовта смуга проходить і відкриває нік
T_GLITCH = (0.72, 0.98)      # глітч ніка
T_LINE = (0.85, 1.25)        # жовта риска під ніком
T_TAG = (1.15, 1.75)         # «WORLD OF TANKS» друкується
T_TEXT = (1.80, 2.20)        # напис під відео (якщо є)
T_HIT2 = 3.20                # спалах
T_END = (3.25, 3.80)         # усе стискається в лінію і гасне


def ease(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 3


def prog(t: float, span: tuple[float, float]) -> float:
    a, b = span
    return min(max((t - a) / (b - a), 0.0), 1.0)


def fit_font(path: Path, text: str, max_w: float, max_h: float) -> ImageFont.FreeTypeFont:
    size = int(max_h)
    while size > 8:
        f = ImageFont.truetype(str(path), size)
        l, t, r, b = f.getbbox(text)
        if r - l <= max_w:
            return f
        size = int(size * 0.94)
    return ImageFont.truetype(str(path), 8)


def text_mask(text: str, font: ImageFont.FreeTypeFont, pad: int = 0) -> Image.Image:
    l, t, r, b = font.getbbox(text)
    im = Image.new("L", (r - l + 2 * pad, b - t + 2 * pad), 0)
    ImageDraw.Draw(im).text((pad - l, pad - t), text, font=font, fill=255)
    return im


class Intro:
    def __init__(self, w: int, h: int, nick: str, tag: str, text: str, seed: int = 7):
        self.w, self.h = w, h
        self.s = min(w, h) / 1080                       # масштаб елементів
        self.vertical = h > w
        self.rng = random.Random(seed)
        s = self.s
        nick_w = w * (0.86 if self.vertical else 0.70)
        self.f_nick = fit_font(F_BLACK, nick, nick_w, 190 * s * (0.75 if self.vertical else 1.0))
        self.nick = text_mask(nick, self.f_nick, pad=int(30 * s))
        self.nick_glow = self.nick.filter(ImageFilter.GaussianBlur(26 * s))
        self.f_tag = fit_font(F_MONO, tag, nick_w * 0.8, 44 * s)
        self.tag = tag
        self.text = text
        self.f_text = fit_font(F_TEXT, text, nick_w, 64 * s) if text else None
        self.cy = h * (0.46 if self.vertical else 0.45)  # центр ніка
        self.bg = self._background()
        self.glitch_rows = [(self.rng.random(), self.rng.random() * 0.12, self.rng.uniform(-1, 1)) for _ in range(40)]

    # ---------- фон: темний градієнт + віньєтка + легкий шум ----------
    def _background(self) -> np.ndarray:
        w, h = self.w, self.h
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        cx, cy = w / 2, self.cy
        d = np.sqrt(((x - cx) / w) ** 2 + ((y - cy) / h) ** 2)
        base = np.array(BG, np.float32)
        glow = np.clip(1 - d * 2.2, 0, 1)[..., None] * np.array([28, 24, 6], np.float32)   # тепле світло в центрі
        img = base + glow
        img *= np.clip(1.25 - d * 1.1, 0.35, 1)[..., None]                                    # віньєтка
        return np.clip(img, 0, 255).astype(np.uint8)

    def frame(self, t: float) -> Image.Image:
        w, h, s = self.w, self.h, self.s
        im = Image.fromarray(self.bg.copy(), "RGB")
        d = ImageDraw.Draw(im, "RGBA")

        # сітка, що повільно їде (HUD)
        step = int(90 * s)
        off = int((t * 40 * s) % step)
        for gx in range(-step + off, w + step, step):
            d.line([(gx, 0), (gx, h)], fill=(255, 255, 255, 9), width=1)
        for gy in range(-step + off, h + step, step):
            d.line([(0, gy), (w, gy)], fill=(255, 255, 255, 9), width=1)

        end = ease(prog(t, T_END))
        squash = 1 - end                                   # 1 → 0: усе стискається в лінію

        # кутові рамки
        c = ease(prog(t, T_CORNERS)) * (1 - end)
        m, L, lw = int(48 * s), int(120 * s * c), max(2, int(6 * s))
        if L > 0:
            for (x0, y0, sx, sy) in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
                d.line([(x0, y0), (x0 + sx * L, y0)], fill=YEL + (230,), width=lw)
                d.line([(x0, y0), (x0, y0 + sy * L)], fill=YEL + (230,), width=lw)
            # REC і таймкод — як у HUD хайлайтів
            if t > T_CORNERS[1] and int(t * 2) % 2 == 0:
                d.ellipse([m + 30 * s, m + 30 * s, m + 52 * s, m + 52 * s], fill=(235, 40, 40, 230))
            fm = ImageFont.truetype(str(F_MONO), max(10, int(26 * s)))
            d.text((m + 64 * s, m + 26 * s), "REC", font=fm, fill=WHITE + (200,))
            tc = f"00:00:{int(t):02d}:{int((t % 1) * FPS):02d}"
            tw = d.textlength(tc, font=fm)
            d.text((w - m - 30 * s - tw, m + 26 * s), tc, font=fm, fill=WHITE + (170,))

        # нік: розкривається смугою, глітч, світіння
        sw = prog(t, T_SWEEP)
        band_x = -0.3 * w + ease(sw) * 1.6 * w            # передній край смуги
        nk = self.nick
        zoom = 1.06 - 0.06 * ease(prog(t, (T_SWEEP[0], 1.4)))
        nw, nh = int(nk.width * zoom), max(1, int(nk.height * zoom * max(squash, 0.02)))
        nx, ny = (w - nw) // 2, int(self.cy - nh / 2)
        if band_x > nx:
            mask = nk.resize((nw, nh))
            reveal = Image.new("L", (nw, nh), 0)
            ImageDraw.Draw(reveal).rectangle([0, 0, int(band_x - nx), nh], fill=255)
            mask = Image.fromarray((np.asarray(mask, np.float32) * np.asarray(reveal, np.float32) / 255).astype(np.uint8))
            beat = max(0.0, 1 - abs(t - 1.0) * 3) + max(0.0, 1 - abs(t - 2.0) * 3) * 0.6
            glow_a = (0.35 + 0.5 * beat) * (1 - end)
            glow = self.nick_glow.resize((nw, nh)).point(lambda v: int(v * glow_a))
            im.paste(Image.new("RGB", (nw, nh), YEL), (nx, ny), glow)
            g = prog(t, T_GLITCH)
            if 0 < g < 1 or (abs(t - T_HIT2) < 0.06):
                k = int(14 * s * (1 - g if g < 1 else 1))
                im.paste(Image.new("RGB", (nw, nh), (255, 40, 60)), (nx - k, ny), mask.point(lambda v: v // 2))
                im.paste(Image.new("RGB", (nw, nh), (40, 220, 255)), (nx + k, ny), mask.point(lambda v: v // 2))
                arr = np.asarray(mask).copy()                         # горизонтальні зсуви смуг
                for (y0, hh, dx) in self.glitch_rows[: int(12 * (1 - g) + 2)]:
                    a, b = int(y0 * nh), int(min(1, y0 + hh) * nh)
                    arr[a:b] = np.roll(arr[a:b], int(dx * 40 * s), axis=1)
                mask = Image.fromarray(arr)
            im.paste(Image.new("RGB", (nw, nh), WHITE), (nx, ny), mask)

        # сама смуга
        if 0 < sw < 1:
            bw, sk = 0.16 * max(w, h * 0.8), 0.12 * w            # на всю висоту, з нахилом
            poly = [(band_x - bw + sk, -2), (band_x + sk, -2), (band_x - sk, h + 2), (band_x - bw - sk, h + 2)]
            d.polygon(poly, fill=YEL + (235,))
            d.polygon([(x - bw * 0.9, y) for x, y in poly], fill=YEL + (60,))

        # жовта риска під ніком
        ln = ease(prog(t, T_LINE)) * (1 - end)
        line_y = self.cy + nk.height / 2 * zoom * squash + 4 * s
        if ln > 0:
            half = nw * 0.5 * ln
            d.rectangle([w / 2 - half, line_y, w / 2 + half, line_y + max(3, 8 * s)], fill=YEL + (255,))

        # тег (друкується) і напис під відео
        if t >= T_TAG[0] and squash > 0.05:
            n = int(len(self.tag) * prog(t, T_TAG))
            shown = self.tag[:n] + ("▌" if prog(t, T_TAG) < 1 or int(t * 3) % 2 == 0 else " ")
            full_w = d.textlength(self.tag + " ", font=self.f_tag)
            d.text((w / 2 - full_w / 2, line_y + 34 * s), shown, font=self.f_tag,
                   fill=WHITE + (int(230 * squash),))
        if self.f_text and t >= T_TEXT[0] and squash > 0.05:
            a = ease(prog(t, T_TEXT))
            tw = d.textlength(self.text, font=self.f_text)
            ty = line_y + 120 * s + (1 - a) * 30 * s
            pad = 18 * s
            d.rectangle([w / 2 - tw / 2 - pad, ty - pad * 0.6, w / 2 + tw / 2 + pad, ty + self.f_text.size + pad * 0.6],
                        fill=YEL + (int(235 * a * squash),))
            d.text((w / 2 - tw / 2, ty - self.f_text.size * 0.12), self.text, font=self.f_text,
                   fill=BG + (int(255 * a * squash),))

        # лінія, в яку все стискається, і спалахи
        if end > 0:
            lw2 = w * (1 - ease(prog(t, (T_END[0] + 0.25, T_END[1]))))
            d.rectangle([w / 2 - lw2 / 2, self.cy - 2 * s, w / 2 + lw2 / 2, self.cy + 2 * s], fill=WHITE + (255,))
        flash = max(0.0, 1 - abs(t - 0.75) / 0.06) * 0.3 + max(0.0, 1 - (t - T_HIT2) / 0.18) * 0.8 * (t >= T_HIT2)
        if flash > 0:
            im = Image.blend(im, Image.new("RGB", (w, h), WHITE), min(1.0, flash))
        if t > T_END[1]:
            im = Image.new("RGB", (w, h), (0, 0, 0))
        return im


# ---------- звук: whoosh, удар, клацання, фінальний удар (лише numpy) ----------
def lowpass(x: np.ndarray, cutoff: np.ndarray | float) -> np.ndarray:
    a = np.exp(-2 * np.pi * np.broadcast_to(np.asarray(cutoff, np.float64), x.shape) / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a[i]) * x[i] + a[i] * acc
        y[i] = acc
    return y


def sound(seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(DUR * SR)
    out = np.zeros(n)
    t = np.arange(n) / SR

    def place(sig, at):
        i = int(at * SR)
        j = min(n, i + len(sig))
        out[i:j] += sig[: j - i]

    # whoosh під смугу: шум, фільтр відкривається
    ln = int(0.55 * SR)
    tt = np.arange(ln) / ln
    wh = lowpass(rng.standard_normal(ln), 300 + 6000 * tt ** 2) * np.sin(np.pi * tt) ** 2
    place(wh / np.abs(wh).max() * 0.55, 0.22)
    # удар у момент відкриття ніка: саббас + клац
    def hit(dur, f0, f1, amp):
        k = int(dur * SR)
        tk = np.arange(k) / SR
        f = f1 + (f0 - f1) * np.exp(-tk * 18)
        ph = 2 * np.pi * np.cumsum(f) / SR
        body = np.sin(ph) * np.exp(-tk * 4.5)
        click = lowpass(rng.standard_normal(k), 4000) * np.exp(-tk * 60) * 0.6
        return (body + click) * amp
    place(hit(1.6, 160, 45, 0.9), 0.74)
    # клацання друку тегу
    for i in range(14):
        k = int(0.025 * SR)
        c = rng.standard_normal(k) * np.exp(-np.arange(k) / SR * 300) * 0.18
        place(c, T_TAG[0] + i * (T_TAG[1] - T_TAG[0]) / 14)
    # низький гул-підкладка
    drone = (np.sin(2 * np.pi * 55 * t) * 0.08 + np.sin(2 * np.pi * 82.5 * t) * 0.04)
    env = np.clip(t / 0.8, 0, 1) * np.clip((T_HIT2 - t) / 0.3, 0, 1)
    out += drone * env
    # райзер перед фіналом і фінальний удар
    ln = int(0.9 * SR)
    tt = np.arange(ln) / ln
    rs = lowpass(rng.standard_normal(ln), 500 + 7000 * tt ** 3) * tt ** 2
    place(rs / np.abs(rs).max() * 0.35, T_HIT2 - 0.9)
    place(hit(0.8, 200, 50, 1.0), T_HIT2)
    out = np.tanh(out * 1.2) * 0.85
    fade = np.clip((DUR - t) / 0.15, 0, 1)
    out *= fade
    st = np.stack([out, out * 0.97], axis=1)
    return (st * 32767).astype(np.int16)


def render(w: int, h: int, out: Path, nick: str, tag: str, text: str, ffmpeg: str, crf: int) -> None:
    intro = Intro(w, h, nick, tag, text)
    wav = out.with_suffix(".tmp.wav")
    import wave
    with wave.open(str(wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(sound().tobytes())
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
           "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k", "-shortest", "-movflags", "+faststart", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(int(DUR * FPS)):
        p.stdin.write(intro.frame(i / FPS).tobytes())
    p.stdin.close()
    p.wait()
    wav.unlink(missing_ok=True)
    if p.returncode:
        raise SystemExit("ffmpeg завершився з помилкою")
    print(f"Готово: {out} ({w}×{h}, {DUR:g} с)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Інтро каналу MR_ANTIBIOTIK під будь-який розмір відео")
    ap.add_argument("--size", default="1920x1080", help="ШИРИНАxВИСОТА, напр. 1080x1920 для шортса")
    ap.add_argument("--nick", default="MR_ANTIBIOTIK")
    ap.add_argument("--tag", default="WORLD OF TANKS")
    ap.add_argument("--text", default="", help="напис під конкретне відео (необов'язково)")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--ffmpeg", default="auto", help="шлях до ffmpeg (auto — з папки програми або PATH)")
    ap.add_argument("--crf", type=int, default=16)
    a = ap.parse_args()
    w, h = (int(v) for v in a.size.lower().split("x"))
    w, h = w // 2 * 2, h // 2 * 2
    g = math.gcd(w, h)
    out = Path(a.out or f"intro_{w // g}x{h // g}.mp4")
    render(w, h, out, a.nick, a.tag, a.text, find_ffmpeg(a.ffmpeg), a.crf)


def find_ffmpeg(v: str) -> str:
    """auto: ffmpeg з папки програми (C:\\ShortsTool\\ffmpeg\\…\\bin), C:\\ffmpeg\\bin або PATH."""
    import os
    import shutil
    if v != "auto":
        return v
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    root = HERE.parent.parent
    for c in [root / "ffmpeg" / "bin" / exe, *sorted((root / "ffmpeg").glob(f"*/bin/{exe}")), Path("C:/ffmpeg/bin") / exe]:
        if c.exists():
            return str(c)
    return shutil.which("ffmpeg") or "ffmpeg"


if __name__ == "__main__":
    main()
