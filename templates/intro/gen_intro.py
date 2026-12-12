# -*- coding: utf-8 -*-
"""Кінематографічне інтро MR_ANTIBIOTIK — малюється одразу під розмір кадру (будь-який екран, без розтягування).

Як у трейлерах: кінорамки (чорні смуги), туман і пил у світлі, анаморфний відблиск, нік проявляється з розфокусу
й повільно «стискається» (трекінг літер), світловий блік по літерах, тихий наїзд камери, плівкове зерно.

Розмір кадру — будь-який: 16:10 (2560×1600, 2304×1440), 16:9, 21:9 (3440×1440), 9:16 (шортс). Кінорамки, шрифти
й відступи рахуються від самого кадру.

Запуск:
  python gen_intro.py                                    → розмір екрана 16:10 (2560×1600)
  python gen_intro.py --like D:/Хайлайт.mp4              → розмір і к/с як у цього відео
  python gen_intro.py --size 1080x1920 -o intro_9x16.mp4
  python gen_intro.py --text "7 412 шкоди · Тигр"
Highlights: opener (templates/opener_16x10/fill_template.py) бере звідси заставку під розмір хайлайту — render(...).

Потрібно: pip install pillow numpy; ffmpeg (знаходиться сам у папці програми або в PATH).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

STYLE_VERSION = 3                    # змінити, коли змінюється вигляд (кеш заставок перегенерується)
HERE = Path(__file__).resolve().parent
FONTS = HERE.parent / "opener_16x10" / "fonts"
F_NICK = FONTS / "InterDisplay-Black.otf"
F_SUB = FONTS / "Inter-Bold.otf"

YEL = (245, 196, 0)
WARM = (255, 214, 120)
SR = 48000
BASE_DUR = 5.0

# ключові моменти для 5 с (для іншої тривалості масштабуються)
K = {"fog_in": (0.0, 1.0), "flare": (0.25, 1.7), "boom": 0.95, "focus": (0.95, 1.9), "track": (0.95, 4.3),
     "sheen": (1.5, 2.6), "line": (2.0, 2.7), "sub": (2.2, 2.9), "text": (2.6, 3.2), "out": (4.05, 4.7)}


def ease(x):
    x = min(max(x, 0.0), 1.0)
    return 1 - (1 - x) ** 3


def ease_io(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def letterbox(w: int, h: int) -> int:
    """Висота однієї кінорамки: 2.39:1 усередині кадру; на 21:9 і ширших — тонкі (6 %); у шортсі — 8 % висоти."""
    if h > w:
        return int(0.08 * h)
    return int(min(max((h - w / 2.39) / 2, 0.06 * h), 0.17 * h))


class Cinematic:
    def __init__(self, w: int, h: int, fps: int = 60, dur: float = BASE_DUR, nick: str = "MR_ANTIBIOTIK",
                 tag: str = "", text: str = "", seed: int = 11):
        self.w, self.h, self.fps, self.dur = w, h, fps, dur
        self.k = dur / BASE_DUR
        self.vertical = h > w
        self.s = min(w, h) / 1080
        rnd = random.Random(seed)
        # кінорамки: 2.39:1 усередині кадру; на 21:9 і ширших — тонкі; у шортсі — 8 % висоти
        self.bar = letterbox(w, h)
        self.inner_h = h - 2 * self.bar
        self.cy = h / 2 - (0.02 * h if not self.vertical else 0.03 * h)
        # нік: ширина ≈ 58 % кадру (у шортсі 84 %), висота — не більше 22 % видимої частини
        self.nick = nick
        target_w = w * (0.84 if self.vertical else 0.58)
        size = int(self.inner_h * 0.22)
        while size > 10:
            f = ImageFont.truetype(str(F_NICK), size)
            if self._width(f, nick, 0.12) <= target_w and self._width(f, nick, 0.55) <= w * 0.9:   # і на початку,
                break                                                   # коли літери ще широко розставлені
            size = int(size * 0.95)
        self.f_nick = f
        self.f_sub = ImageFont.truetype(str(F_SUB), max(10, int(size * 0.24)))
        self.tag, self.text = tag, text
        self.f_text = ImageFont.truetype(str(F_SUB), max(10, int(size * 0.30))) if text else None
        # фон, туман, частинки, зерно, відблиск — заздалегідь
        self.bg = self._background(rnd)
        self.fog = self._fog(rnd)
        self.parts = [(rnd.random() * w, rnd.random() * h, rnd.uniform(2, 9) * self.s, rnd.uniform(-1, 1),
                       rnd.uniform(0.15, 0.6), rnd.uniform(0, 6.28)) for _ in range(70)]
        self.sprites = {}
        self.grain = [self._grain(rnd) for _ in range(6)]
        self.flare = self._flare()

    # ---------- заготовки ----------
    def _width(self, font, text, track):
        return sum(font.getlength(c) for c in text) + track * font.size * (len(text) - 1)

    def _background(self, rnd) -> Image.Image:
        w, h = self.w, self.h
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        d = np.sqrt(((x - w / 2) / w) ** 2 + ((y - self.cy) / h) ** 2)
        teal = np.array([8, 14, 18], np.float32)                     # холодні тіні
        warm = np.array([40, 30, 10], np.float32)                    # тепле світло за ніком
        img = teal + np.clip(1 - d * 2.4, 0, 1)[..., None] ** 1.6 * warm
        img *= np.clip(1.15 - d * 1.2, 0.25, 1)[..., None]
        return Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB")

    def _fog(self, rnd) -> Image.Image:
        sw, sh = max(16, self.w // 16), max(16, self.h // 16)
        a = np.zeros((sh, sw), np.float32)
        for _ in range(18):
            cx, cy = rnd.random() * sw, (0.3 + 0.4 * rnd.random()) * sh
            r = rnd.uniform(0.15, 0.35) * sw
            yy, xx = np.mgrid[0:sh, 0:sw]
            a += np.exp(-(((xx - cx) / r) ** 2 + ((yy - cy) / (r * 0.45)) ** 2)) * rnd.uniform(0.3, 1)
        a = a / a.max() * 70
        fog = Image.fromarray(a.astype(np.uint8), "L").resize((self.w * 2, self.h), Image.BICUBIC)
        return fog.filter(ImageFilter.GaussianBlur(8 * self.s))

    def _grain(self, rnd) -> Image.Image:
        gw, gh = max(8, self.w // 2), max(8, self.h // 2)
        n = np.random.default_rng(rnd.randint(0, 10 ** 6)).normal(0, 9, (gh, gw))
        return Image.fromarray(np.clip(128 + n, 0, 255).astype(np.uint8), "L").resize((self.w, self.h), Image.NEAREST)

    def _flare(self) -> Image.Image:
        fw, fh = int(self.w * 1.4), max(8, int(90 * self.s))
        y, x = np.mgrid[0:fh, 0:fw].astype(np.float32)
        core = np.exp(-((x - fw / 2) / (fw * 0.22)) ** 2 - ((y - fh / 2) / (fh * 0.07)) ** 2)
        halo = np.exp(-((x - fw / 2) / (fw * 0.08)) ** 2 - ((y - fh / 2) / (fh * 0.35)) ** 2) * 0.5
        a = np.clip(core + halo, 0, 1)
        rgb = np.stack([a * 255, a * 205, a * 120], axis=-1)        # теплий анаморфний відблиск
        return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")

    def _sprite(self, r: float) -> Image.Image:
        key = max(2, int(r))
        if key not in self.sprites:
            sz = key * 6
            im = Image.new("L", (sz, sz), 0)
            ImageDraw.Draw(im).ellipse([sz / 2 - key, sz / 2 - key, sz / 2 + key, sz / 2 + key], fill=255)
            self.sprites[key] = im.filter(ImageFilter.GaussianBlur(key * 0.9))
        return self.sprites[key]

    # ---------- кадр ----------
    def t(self, key):
        v = K[key]
        return (v[0] * self.k, v[1] * self.k) if isinstance(v, tuple) else v * self.k

    def p(self, t, key):
        a, b = self.t(key)
        return min(max((t - a) / (b - a), 0.0), 1.0)

    def nick_mask(self, track: float) -> Image.Image:
        f = self.f_nick
        tw = int(self._width(f, self.nick, track)) + f.size
        asc, desc = f.getmetrics()
        im = Image.new("L", (tw, asc + desc + f.size // 2), 0)
        d = ImageDraw.Draw(im)
        x = f.size / 2
        for c in self.nick:
            d.text((x, f.size // 4), c, font=f, fill=255)
            x += f.getlength(c) + track * f.size
        return im

    def frame(self, t: float) -> Image.Image:
        w, h, s = self.w, self.h, self.s
        fade_in = ease_io(self.p(t, "fog_in"))
        out = ease_io(self.p(t, "out"))
        vis = fade_in * (1 - out)
        im = self.bg.copy()
        # туман повільно пливе
        off = int((t / self.dur) * w * 0.5)
        fog = self.fog.crop((off, 0, off + w, h)).point(lambda v: int(v * vis))
        im.paste(Image.new("RGB", (w, h), (120, 110, 90)), (0, 0), fog)
        # пил у світлі
        layer = Image.new("L", (w, h), 0)
        for (x0, y0, r, vx, a, ph) in self.parts:
            x = (x0 + vx * 30 * s * t + 20 * s * math.sin(ph + t)) % w
            y = (y0 - 25 * s * t) % h
            sp = self._sprite(r)
            layer.paste(sp.point(lambda v, a=a: int(v * a * vis)), (int(x - sp.width / 2), int(y - sp.height / 2)), sp)
        im.paste(Image.new("RGB", (w, h), WARM), (0, 0), layer)

        # нік: з розфокусу, трекінг літер стискається, удар-спалах
        focus = ease(self.p(t, "focus"))
        if t >= self.t("boom") and vis > 0:
            track = 0.55 - 0.43 * ease_io(self.p(t, "track"))
            m = self.nick_mask(track)
            blur = (1 - focus) * 22 * s
            alpha = min(1.0, (t - self.t("boom")) / (0.25 * self.k)) * (1 - out)
            glow = m.filter(ImageFilter.GaussianBlur(30 * s)).point(lambda v: int(v * 0.55 * alpha))
            if blur > 0.5:
                m = m.filter(ImageFilter.GaussianBlur(blur))
            mx, my = int(w / 2 - m.width / 2), int(self.cy - m.height / 2)
            im.paste(Image.new("RGB", m.size, YEL), (mx, my), glow)
            # світловий блік проходить по літерах
            sh = self.p(t, "sheen")
            col = Image.new("RGB", m.size, (236, 236, 232))
            if 0 < sh < 1:
                cx = -0.2 * m.width + sh * 1.4 * m.width
                xx = np.arange(m.width)[None, :] + np.arange(m.height)[:, None] * 0.35   # блік із нахилом
                g = np.clip(1 - np.abs(xx - cx) / (0.07 * m.width), 0, 1)[..., None]
                c = np.asarray(col, np.float32)
                c = c + g * (np.array([255, 238, 190], np.float32) - c) * 0.95
                col = Image.fromarray(np.clip(c, 0, 255).astype(np.uint8), "RGB")
            im.paste(col, (mx, my), m.point(lambda v: int(v * alpha)))

        d = ImageDraw.Draw(im, "RGBA")
        base_y = self.cy + self.f_nick.size * 0.62
        ln = ease(self.p(t, "line")) * (1 - out)
        if ln > 0:
            half = w * (0.3 if not self.vertical else 0.38) * ln
            th = max(2, int(3 * s))
            for i in range(6):                                       # лінія з м'яким сяйвом
                a = int((255 if i == 0 else 40 - i * 6) * ln)
                d.rectangle([w / 2 - half - i * 2, base_y - i, w / 2 + half + i * 2, base_y + th + i], fill=YEL + (max(0, a),))
        sub = ease(self.p(t, "sub")) * (1 - out)
        if sub > 0 and self.tag:
            tr = 0.9 - 0.4 * sub                                     # широкий трекінг, як у титрах
            self._spaced(d, self.tag, self.f_sub, tr, base_y + 30 * s + self.f_sub.size * 0.3, (230, 230, 225, int(230 * sub)))
        if self.f_text:
            tx = ease(self.p(t, "text")) * (1 - out)
            if tx > 0:
                self._spaced(d, self.text, self.f_text, 0.04, base_y + 60 * s + self.f_sub.size * 1.6 + (1 - tx) * 14 * s,
                             YEL + (int(255 * tx),))

        # анаморфний відблиск проходить через кадр
        fl = self.p(t, "flare")
        if 0 < fl < 1:
            fx = int(-0.9 * w + ease_io(fl) * 1.5 * w)
            strength = math.sin(math.pi * fl)
            fla = self.flare.point(lambda v: int(v * strength))
            base = Image.new("RGB", (w, h), (0, 0, 0))
            base.paste(fla, (fx, int(self.cy - self.flare.height / 2)))
            im = ImageChops.add(im, base)
        boom = self.t("boom")
        if boom <= t < boom + 0.35 * self.k:                          # спалах у момент удару
            a = 1 - (t - boom) / (0.35 * self.k)
            im = Image.blend(im, Image.new("RGB", (w, h), (255, 226, 160)), 0.22 * a ** 2)

        # повільний наїзд камери
        z = 1 + 0.045 * (t / self.dur)
        if z > 1.001:
            cw, ch = int(w / z), int(h / z)
            im = im.crop(((w - cw) // 2, (h - ch) // 2, (w - cw) // 2 + cw, (h - ch) // 2 + ch)).resize((w, h), Image.BILINEAR)
        # зерно
        gr = self.grain[int(t * self.fps) % len(self.grain)]
        im = Image.fromarray(np.clip(np.asarray(im, np.int16) + (np.asarray(gr, np.int16)[..., None] - 128), 0, 255).astype(np.uint8))
        # загальне затемнення на початку/в кінці
        if vis < 1:
            im = Image.blend(Image.new("RGB", (w, h), (0, 0, 0)), im, max(0.0, vis))
        # кінорамки — поверх усього
        if self.bar:
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, w, self.bar], fill=(0, 0, 0))
            d.rectangle([0, h - self.bar, w, h], fill=(0, 0, 0))
        return im

    def _spaced(self, d, text, font, track, y, fill):
        tw = self._width(font, text, track)
        x = self.w / 2 - tw / 2
        for c in text:
            d.text((x, y), c, font=font, fill=fill)
            x += font.getlength(c) + track * font.size


# ---------- звук трейлера: гул «браам», райзер, удар, хвіст (лише numpy) ----------
def _lp(x, cutoff):
    a = np.exp(-2 * np.pi * np.broadcast_to(np.asarray(cutoff, np.float64), x.shape) / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = (1 - a[i]) * x[i] + a[i] * acc
        y[i] = acc
    return y


def sound(dur: float = BASE_DUR, seed: int = 11) -> np.ndarray:
    k = dur / BASE_DUR
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    boom = K["boom"] * k
    # підкладка: низький гул, наростає до удару
    pad = sum(np.sin(2 * np.pi * f * t + rng.random() * 6) for f in (41.2, 41.7, 61.8, 82.4)) * 0.07
    out += pad * np.clip(t / (boom * 0.9), 0, 1) ** 2 * np.clip((dur - t) / 1.2, 0, 1)
    # райзер (шум, що відкривається)
    i0, i1 = int(max(0, boom - 0.9 * k) * SR), int(boom * SR)
    tt = np.linspace(0, 1, i1 - i0)
    rs = _lp(rng.standard_normal(i1 - i0), 300 + 5000 * tt ** 3) * tt ** 2.5
    out[i0:i1] += rs / (np.abs(rs).max() + 1e-9) * 0.4
    # удар «браам»: розстроєні пилки + саббас, повільне згасання
    j = int(boom * SR)
    m = n - j
    tb = np.arange(m) / SR
    saw = sum(2 * ((f * tb) % 1) - 1 for f in (55.0, 55.4, 82.4, 110.3)) / 4
    braam = _lp(saw, 900 * np.exp(-tb * 1.2) + 120) * np.exp(-tb * 1.1) * 0.9
    sub = np.sin(2 * np.pi * (38 + 60 * np.exp(-tb * 9)) * tb) * np.exp(-tb * 1.6) * 0.9
    hit = _lp(rng.standard_normal(m), 2500) * np.exp(-tb * 30) * 0.5
    out[j:] += braam + sub + hit
    # мерехтливий «світловий» звук під блік
    a, b = int(K["sheen"][0] * k * SR), int(K["sheen"][1] * k * SR)
    ts = np.arange(b - a) / SR
    out[a:b] += np.sin(2 * np.pi * 1760 * ts) * np.sin(np.pi * ts / ts[-1]) * 0.03
    out = np.tanh(out * 1.3) * 0.85
    out *= np.clip((dur - t) / 0.4, 0, 1)
    return (np.stack([out, out * 0.96], axis=1) * 32767).astype(np.int16)


# ---------- рендер ----------
def find_ffmpeg(v: str = "auto") -> str:
    if v and v != "auto":
        return v
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    root = HERE.parent.parent
    for c in [root / "ffmpeg" / "bin" / exe, *sorted((root / "ffmpeg").glob(f"*/bin/{exe}")), Path("C:/ffmpeg/bin") / exe]:
        if c.exists():
            return str(c)
    return shutil.which("ffmpeg") or "ffmpeg"


def probe(path: str, ffmpeg: str) -> tuple[int, int, int]:
    """(ширина, висота, к/с) відео — щоб інтро було точно під нього."""
    ffprobe = str(Path(ffmpeg).with_name("ffprobe" + (".exe" if ffmpeg.endswith(".exe") else "")))
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,r_frame_rate", "-of", "json", path], capture_output=True)
    st = json.loads(r.stdout or b"{}")["streams"][0]
    num, den = (st.get("r_frame_rate") or "60/1").split("/")
    return int(st["width"]), int(st["height"]), max(1, round(float(num) / float(den or 1)))


def render(w: int, h: int, out: Path, fps: int = 60, dur: float = BASE_DUR, nick: str = "MR_ANTIBIOTIK",
           tag: str = "", text: str = "", ffmpeg: str = "auto", audio: bool = True, crf: int = 16,
           fast: bool = False) -> Path:
    w, h = w // 2 * 2, h // 2 * 2
    ffmpeg = find_ffmpeg(ffmpeg)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cin = Cinematic(w, h, fps, dur, nick, tag, text)
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
           "-i", "-"]
    wav = out.with_suffix(".tmp.wav")
    if audio:
        with wave.open(str(wav), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(SR)
            wf.writeframes(sound(dur).tobytes())
        cmd += ["-i", str(wav), "-c:a", "aac", "-b:a", "256k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast" if fast else "slow", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(int(round(dur * fps))):
            p.stdin.write(cin.frame(i / fps).tobytes())
    finally:
        p.stdin.close()
        p.wait()
        wav.unlink(missing_ok=True)
    if p.returncode:
        raise RuntimeError("ffmpeg завершився з помилкою")
    return out


def cached_outro(w: int, h: int, fps: int, dur: float, ffmpeg: str = "auto") -> Path:
    """Заставка для opener'а хайлайту — точно під його кадр, без звуку (там своя музика). Кеш — за розміром."""
    cache = HERE / "cache"
    p = cache / f"outro_{w}x{h}_{fps}fps_{dur:g}s_v{STYLE_VERSION}.mp4"
    if not p.exists():
        tmp = p.with_suffix(".part.mp4")
        render(w, h, tmp, fps=fps, dur=dur, ffmpeg=ffmpeg, audio=False, crf=14)
        tmp.replace(p)
        olds = sorted(cache.glob("outro_*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in olds[4:]:                                  # тримаємо 4 останні розміри
            f.unlink(missing_ok=True)
    return p


def main() -> None:
    ap = argparse.ArgumentParser(description="Кінематографічне інтро MR_ANTIBIOTIK під будь-який екран")
    ap.add_argument("--size", default="", help="ШИРИНАxВИСОТА (типово 2560x1600 — екран 16:10)")
    ap.add_argument("--like", default="", help="відео, під яке зробити інтро (розмір і к/с беруться з нього)")
    ap.add_argument("--fps", type=int, default=0)
    ap.add_argument("--dur", type=float, default=BASE_DUR, help="тривалість, с (3–8)")
    ap.add_argument("--nick", default="MR_ANTIBIOTIK")
    ap.add_argument("--tag", default="", help="рядок під ніком (типово немає — лише нік)")
    ap.add_argument("--text", default="", help="напис під конкретне відео (необов'язково)")
    ap.add_argument("-o", "--out", default="")
    ap.add_argument("--ffmpeg", default="auto")
    a = ap.parse_args()
    ff = find_ffmpeg(a.ffmpeg)
    if a.like:
        w, h, fps = probe(a.like, ff)
    else:
        w, h = (int(v) for v in (a.size or "2560x1600").lower().split("x"))
        fps = 60
    fps = a.fps or fps
    g = math.gcd(w, h)
    out = Path(a.out or f"intro_{w // g}x{h // g}_{w}x{h}.mp4")
    render(w, h, out, fps=fps, dur=max(3.0, min(8.0, a.dur)), nick=a.nick, tag=a.tag, text=a.text, ffmpeg=ff)
    print(f"Готово: {out} ({w}×{h}, {fps} к/с)")


if __name__ == "__main__":
    main()
