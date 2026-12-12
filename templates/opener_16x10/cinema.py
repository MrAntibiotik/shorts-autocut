# -*- coding: utf-8 -*-
"""Кінематографічний opener (look: "cinematic" у template.json) — моменти бою як кадри з фільму.

Кожен момент:
  * кінорамки (ті самі, що в інтро, — templates/intro/gen_intro.letterbox), кольорова гама «бірюза–помаранч»,
    віньєтка, плівкове зерно;
  * повільний наїзд камери; склейки — через коротке затемнення (без глітчів і HUD);
  * ритм трейлера: хук довгий, середні коротшають (1,8 → 1,1 с), пік довгий; перед піком — мить темряви й тиші;
  * хук і середні — «рамп»: до пострілу пришвидшено, постріл сповільнено, далі звичайна швидкість;
  * ПІК — звичайна швидкість до пострілу, далі сильне сповільнення (звук теж, приглушений), спалах у момент
    влучання, стоп-кадр і згасання в чорне.
Музика — трейлерна, генерується під кількість моментів: гул, удари на склейках, «годинник» з прискоренням,
райзер до піку, «браам» на влучанні, тиша — і звук інтро з ніком.
"""
from __future__ import annotations

import os
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "intro"))
import gen_intro as gi  # noqa: E402

SR = gi.SR
IMPACT = 0.4            # момент починається ~0,5 с до події (pre_s): постріл — приблизно тут
PEAK_SLOW = 0.4         # сповільнення піку після пострілу
# «рамп» на кожному пострілі (хук і середні): до пострілу — пришвидшено, сам постріл — сповільнено, далі — звичайно
RAMP_FAST, RAMP_SLOW, RAMP_SLOW_SRC = 1.35, 0.5, 0.3
HOOK_S, PEAK_S, MID_FIRST, MID_LAST = 2.3, 3.2, 1.8, 1.1
BLACK_BEFORE_PEAK = 0.22     # мить темряви й тиші перед піком


def timeline(n: int) -> tuple[list, float]:
    """Трейлерний ритм: хук довгий, середні коротшають (1,8 → 1,1 с), пік довгий. → (список, старт заставки)."""
    mids = n - 2
    lens = [HOOK_S] + [MID_FIRST + (MID_LAST - MID_FIRST) * (i / max(1, mids - 1)) for i in range(mids)] + [PEAK_S]
    out, t = [], 0.0
    for k, d in enumerate(lens):
        kind = "hook" if k == 0 else ("peak" if k == n - 1 else "moment")
        out.append((kind, round(t, 3), round(t + d, 3)))
        t += d
    return out, round(t, 3)


def _ramp_parts(play: float) -> list[tuple[float, float, float]]:
    """[(початок у джерелі, тривалість у джерелі, швидкість)] для хука й середніх."""
    a = IMPACT - 0.1
    parts = [(0.0, a, RAMP_FAST), (a, RAMP_SLOW_SRC, RAMP_SLOW)]
    used = a / RAMP_FAST + RAMP_SLOW_SRC / RAMP_SLOW
    parts.append((a + RAMP_SLOW_SRC, max(0.05, play - used) + 0.1, 1.0))
    return parts
GRADE = ("eq=contrast=1.10:saturation=0.82:gamma=0.97,"
         "colorbalance=rs=-0.06:gs=-0.01:bs=0.07:rm=0.02:bm=-0.02:rh=0.07:gh=0.02:bh=-0.07,"
         "vignette=angle=PI/4.6,noise=alls=7:allf=t+u")


def bars(w: int, h: int) -> int:
    return gi.letterbox(w, h)


def source_len(kind: str, dur: float, frz: float) -> float:
    """Скільки секунд джерела треба на момент (з урахуванням сповільнення)."""
    play = dur - frz
    if kind == "peak":
        return IMPACT + (play - IMPACT) * PEAK_SLOW + 0.2
    st, ln, _ = _ramp_parts(play)[-1]
    return st + ln + 0.1


def segment_filter(kind: str, dur: float, frz: float, w: int, h: int, fps: int, vol: float, audio: bool) -> str:
    """filter_complex одного моменту: [0:v][0:a] → [v][a]."""
    play = dur - frz
    base = f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    if kind == "peak":
        k = 1 / PEAK_SLOW
        v = (f"[0:v]{base},split[p0][p1];"
             f"[p0]trim=0:{IMPACT},setpts=PTS-STARTPTS[pa];"
             f"[p1]trim=start={IMPACT},setpts={k}*(PTS-STARTPTS),fps={fps}[pb];"
             f"[pa][pb]concat=n=2:v=1:a=0,")
    else:
        parts = _ramp_parts(play)
        v = f"[0:v]{base},split={len(parts)}" + "".join(f"[r{i}]" for i in range(len(parts))) + ";"
        for i, (st, ln, sp) in enumerate(parts):
            v += f"[r{i}]trim=start={st}:duration={ln},setpts=(PTS-STARTPTS)/{sp},fps={fps}[rr{i}];"
        v += "".join(f"[rr{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0,"
    bar = bars(w, h)
    fi = 0.35 if kind == "hook" else (BLACK_BEFORE_PEAK if kind == "peak" else 0.07)
    fo = 0.35 if kind == "peak" else 0.09
    v += (f"scale=w='{w}*(1+0.06*t/{dur})':h=-2:eval=frame,crop={w}:{h},{GRADE},")
    if frz:
        v += f"tpad=stop_mode=clone:stop_duration={frz + 0.2},"
    if kind == "peak":                                  # спалах у момент влучання
        v += f"drawbox=c=white@0.35:t=fill:enable='between(t\\,{IMPACT}\\,{IMPACT + 0.06})',"
    v += (f"trim=duration={dur},setpts=PTS-STARTPTS,fade=t=in:st=0:d={fi},fade=t=out:st={dur - fo:.3f}:d={fo},"
          f"drawbox=x=0:y=0:w=iw:h={bar}:c=black:t=fill,drawbox=x=0:y=ih-{bar}:w=iw:h={bar}:c=black:t=fill,"
          f"format=yuv420p[v]")
    if not audio:
        return v + f";anullsrc=r=48000:cl=stereo,atrim=duration={dur}[a]"
    a0 = "aresample=48000,aformat=channel_layouts=stereo"
    if kind == "peak":
        a = (f";[0:a]{a0},asplit[q0][q1];[q0]atrim=0:{IMPACT},asetpts=PTS-STARTPTS[qa];"
             f"[q1]atrim=start={IMPACT},asetpts=PTS-STARTPTS,atempo=0.5,atempo={PEAK_SLOW / 0.5},"
             f"lowpass=f=1100,aecho=0.8:0.7:60:0.35[qb];[qa][qb]concat=n=2:v=0:a=1,")
    else:
        parts = _ramp_parts(play)
        a = f";[0:a]{a0},asplit={len(parts)}" + "".join(f"[s{i}]" for i in range(len(parts))) + ";"
        for i, (st, ln, sp) in enumerate(parts):
            a += f"[s{i}]atrim=start={st}:duration={ln},asetpts=PTS-STARTPTS,atempo={sp}[ss{i}];"
        a += "".join(f"[ss{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1,"
    a += (f"volume={vol},apad,atrim=duration={play},apad,atrim=duration={dur},asetpts=PTS-STARTPTS,"
          f"afade=t=in:d=0.05,afade=t=out:st={max(0, play - 0.15):.3f}:d=0.3[a]")
    return v + a


# ---------- трейлерна музика ----------
def _boom(sec: float, f0: float, f1: float, amp: float, rng) -> np.ndarray:
    n = int(sec * SR)
    t = np.arange(n) / SR
    f = f1 + (f0 - f1) * np.exp(-t * 14)
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 3.2)
    click = gi._lp(rng.standard_normal(n), 3000) * np.exp(-t * 40) * 0.5
    return (body + click) * amp


def _braam(sec: float, amp: float) -> np.ndarray:
    n = int(sec * SR)
    t = np.arange(n) / SR
    saw = sum(2 * ((f * t) % 1) - 1 for f in (55.0, 55.35, 82.4, 110.2, 41.2)) / 5
    return gi._lp(saw, 1100 * np.exp(-t * 1.0) + 140) * np.exp(-t * 0.9) * amp


def music(tl: list, outro_at: float, outro_dur: float, path: str, seed: int = 5) -> str:
    rng = np.random.default_rng(seed)
    total = outro_at + outro_dur
    n = int(total * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)

    def put(sig, at):
        i = int(at * SR)
        j = min(n, i + len(sig))
        if i < n:
            out[i:j] += sig[: j - i]

    peak_start = tl[-1][1]
    impact = peak_start + IMPACT
    # гул, що наростає до піку
    drone = sum(np.sin(2 * np.pi * f * t + rng.random() * 6) for f in (55.0, 55.3, 82.4)) * 0.06
    hush = (t >= peak_start - 0.05) & (t < impact)                       # мить тиші перед ударом піку
    env = np.clip(t / 1.0, 0, 1) * (0.6 + 0.6 * np.clip(t / impact, 0, 1)) * (t < peak_start - 0.05)
    out += drone * env
    # удари на початку кожного моменту (на HOOK — «браам»)
    for i, (kind, a, _b) in enumerate(tl):
        if kind == "hook":
            put(_braam(2.5, 0.55), a + 0.05)
            put(_boom(1.6, 120, 38, 0.8, rng), a + 0.05)
        elif kind == "moment":
            put(_boom(1.2, 140, 42, 0.45 + 0.1 * i, rng), a + (IMPACT - 0.1) / RAMP_FAST)   # на пострілі
    # «годинник» — прискорюється до піку
    tick_t, step = tl[0][1] + 0.5, 0.5
    while tick_t < peak_start - 0.25:
        k = int(0.02 * SR)
        put(gi._lp(rng.standard_normal(k), 6000) * np.exp(-np.arange(k) / SR * 250) * 0.12, tick_t)
        step = max(0.18, step * 0.93)
        tick_t += step
    # райзер у пік
    rl = 1.4
    k = int(rl * SR)
    tt = np.linspace(0, 1, k)
    rs = gi._lp(rng.standard_normal(k), 300 + 6000 * tt ** 3) * tt ** 2.5
    put(rs / (np.abs(rs).max() + 1e-9) * 0.45, peak_start - 0.05 - rl)       # райзер обривається в тишу
    out[hush] *= 0.05
    # пік: «браам» і саббас на влучанні, далі — хвіст до інтро
    put(_braam(3.0, 0.9), impact)
    put(_boom(2.5, 160, 32, 1.0, rng), impact)
    # інтро з ніком — його власний звук
    put(gi.sound(outro_dur).astype(np.float64)[:, 0] / 32767 * 0.95, outro_at)
    out = np.tanh(out * 1.2) * 0.9
    st = (np.stack([out, out * 0.97], axis=1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(st.tobytes())
    return path
