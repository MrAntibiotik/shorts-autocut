"""Відбір моментів: ОДИН бій = ОДИН шортс до 60 с.

Для кожного бою:
  1. Беремо моменти зі score (з fusion.py) не слабші за min_score.
  2. Фінальний момент бою (моя смерть або останнє знищення ворога) включаємо завжди.
  3. Навколо кожного моменту — запас до/після (сильніший момент — більший запас).
  4. Додаємо моменти від найсильнішого до слабшого, доки сумарна тривалість ≤ 60 с.
     Близькі шматки (пауза < merge_gap_s) зливаються в один.
  5. Межі шматків підганяються під паузи в мові (не різати фразу посередині).
  6. Шматки впорядковуються хронологічно.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np

from autocut.core import events as E
from autocut.core.audio import AudioChunk
from autocut.core.dsp import frame_rms_db
from autocut.core.events import Event
from autocut.core.util import fmt_time

log = logging.getLogger("selection")


# ====================================================================== паузи в мові

class SpeechMap:
    """Де ви говорите (за доріжкою голосу): 50 значень на секунду."""

    STEP = 0.02

    def __init__(self, chunks: list[AudioChunk], margin_db: float):
        self.parts: list[tuple[float, np.ndarray]] = []
        for ch in chunks:
            y, sr = ch.load("voice")
            db, step = frame_rms_db(y, sr, hop_s=self.STEP, win_s=0.04)
            noise = float(np.percentile(db, 15))
            speech = db > max(noise + margin_db, -55.0)
            # дрібні дірки (між складами) не вважаються паузою
            speech = _close_gaps(speech, int(0.12 / self.STEP))
            self.parts.append((ch.c0, speech))

    @classmethod
    def from_parts(cls, parts: list[tuple[float, np.ndarray]]) -> "SpeechMap":
        """Готова маска мови (напр. від Silero VAD) з тим самим кроком STEP."""
        obj = cls.__new__(cls)
        obj.parts = parts
        return obj

    def _get(self, t: float) -> bool | None:
        for c0, arr in self.parts:
            i = int((t - c0) / self.STEP)
            if 0 <= i < len(arr):
                return bool(arr[i])
        return None

    def is_speech(self, t: float) -> bool:
        return bool(self._get(t))

    def find_pause(self, t: float, direction: int, max_s: float, min_pause_s: float) -> float | None:
        """Найближча точка в паузі (тиші ≥ min_pause_s) у напрямку direction (−1 назад, +1 вперед)."""
        if not self.is_speech(t):
            return t
        need = max(1, int(min_pause_s / self.STEP))
        run = 0
        steps = int(max_s / self.STEP)
        for k in range(1, steps + 1):
            tt = t + direction * k * self.STEP
            v = self._get(tt)
            if v is None:
                return None
            if not v:
                run += 1
                if run >= need:
                    # точка всередині паузи, ближча до мови (щоб не брати зайву тишу)
                    return tt - direction * (need - 1) * self.STEP * 0.5
            else:
                run = 0
        return None


def _close_gaps(mask: np.ndarray, max_gap: int) -> np.ndarray:
    m = mask.copy()
    idx = np.flatnonzero(mask)
    if idx.size < 2:
        return m
    gaps = np.diff(idx)
    for i in np.flatnonzero((gaps > 1) & (gaps <= max_gap + 1)):
        m[idx[i]:idx[i + 1]] = True
    return m


# ====================================================================== моделі

SHORT_MAX_S = 59.5        # YouTube Shorts: шортс НЕ довший за 59,5 с (жорстко, незалежно від профілю)


def shorts_limit(cfg: dict) -> float:
    return min(float(cfg.get("max_duration_s") or SHORT_MAX_S), SHORT_MAX_S)


def speed_max(cfg: dict) -> float:
    """speed_fit — замість викидати моменти, увесь шортс пришвидшується рівно настільки, щоб влізти в ліміт
    (EU-канал: реплеї). speed_max — найбільше пришвидшення (за замовчуванням ×2)."""
    if not cfg.get("speed_fit"):
        return 1.0
    return max(1.0, min(4.0, float(cfg.get("speed_max", 2.0) or 1.0)))


def speed_budget(cfg: dict) -> float:
    """Скільки секунд моментів можна взяти до пришвидшення: ліміт × speed_max."""
    return shorts_limit(cfg) * speed_max(cfg)


def fit_speed(sh: "Short", cfg: dict) -> "Short":
    """Шматки довші за ліміт — пришвидшення рівно до ліміту (не більше speed_max); інакше без пришвидшення."""
    limit = shorts_limit(cfg)
    sh.segments = cap_segments(sh.segments, limit * speed_max(cfg))
    sh.speed = round(sh.duration / limit, 4) if sh.duration > limit + 1e-6 else 1.0
    return sh


def cap_segments(segments: list, limit: float = SHORT_MAX_S) -> list:
    """Обрізає шматки з кінця, щоб сума тривалостей була не більша за limit (зайве — з останніх шматків)."""
    total = sum(s.duration for s in segments)
    if total <= limit + 1e-6:
        return segments
    out, left = [], limit
    for s in segments:
        if left <= 0.05:
            break
        if s.duration > left:
            s = Segment(s.start, s.start + left, [e for e in s.events if e.t <= s.start + left])
        out.append(s)
        left -= s.duration
    return out


@dataclass
class Segment:
    start: float
    end: float
    events: list[Event] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def score(self) -> float:
        return sum(float(e.extra.get("score", 0)) for e in self.events)


@dataclass
class Short:
    index: int
    battle: int
    segments: list[Segment]
    final_event: Event | None
    title: str = ""
    name: str = ""
    speed: float = 1.0          # >1 — шортс пришвидшено, щоб усі моменти влізли в ліміт (speed_fit)

    @property
    def duration(self) -> float:
        """Тривалість шматків у записі (до пришвидшення)."""
        return sum(s.duration for s in self.segments)

    @property
    def out_duration(self) -> float:
        """Тривалість готового шортса (після пришвидшення)."""
        return self.duration / (self.speed or 1.0)

    @property
    def score(self) -> float:
        return sum(s.score for s in self.segments)

    @property
    def events(self) -> list[Event]:
        return [e for s in self.segments for e in s.events]

    def src_to_short(self, t: float) -> float | None:
        """Час у записі -> час у шортсі (None, якщо поза шматками); з урахуванням пришвидшення."""
        acc = 0.0
        for s in self.segments:
            if s.start <= t <= s.end:
                return (acc + (t - s.start)) / (self.speed or 1.0)
            acc += s.duration
        return None


# ====================================================================== відбір

def _pad(e: Event, rng: list[float], max_score: float) -> float:
    lo, hi = float(rng[0]), float(rng[1])
    k = min(1.0, float(e.extra.get("score", 0)) / max(max_score, 1e-6))
    return lo + (hi - lo) * k


def _window(e: Event, cfg: dict, max_score: float, compact: bool = False) -> tuple[float, float]:
    # смерть фіксується за екраном «Оцініть бій», що з'являється на 1–2 с пізніше, — беремо більше «до»
    if e.type == E.DEATH:
        return e.t - cfg.get("death_pre_s", 4.0), e.t + cfg.get("death_post_s", 1.5)
    if compact:
        return e.t - float(cfg.get("compact_pre_s", 1.5)), e.t + float(cfg.get("compact_post_s", 3.5))
    return e.t - _pad(e, cfg["pre_s"], max_score), e.t + _pad(e, cfg["post_s"], max_score)


def _confirmed(e: Event) -> bool:
    """Постріл, підтверджений лічильником шкоди, або засвіт з лічильника засвіту (найнадійніше)."""
    return (e.type == E.HIT and "лічильник" in (e.source or "")) or e.type == E.ASSIST


def _pack(order: list[Event], cfg: dict, max_score: float, rec_start: float, rec_end: float,
          limit: float, gap: float, compact: bool) -> list[Segment]:
    chosen: list[Segment] = []
    for e in order:
        a, b = _window(e, cfg, max_score, compact)
        a, b = max(rec_start, a), min(rec_end, b)
        trial = _merge(chosen + [Segment(a, b, [e])], gap)
        if _total(trial) <= limit:
            chosen = trial
        elif not chosen:  # навіть один момент не влазить — обрізаємо навколо нього
            half = limit / 2
            chosen = [Segment(max(rec_start, e.t - half), min(rec_end, e.t + half), [e])]
    return chosen


def _pack_shots(shots: list[Event], final: Event | None, cfg: dict, max_score: float, rec_start: float,
                rec_end: float, limit: float, gap: float) -> list[Segment]:
    """Довгий бій, де всі постріли не влазять навіть із коротким запасом:
    • останні tail_full_shots пострілів (і фінал бою) — з повним запасом, як завжди;
    • усі попередні — коротко: момент вистрілу + сповіщення про шкоду (shot_pre_s до, shot_post_s після);
    • якщо й так задовго — спершу викидаємо найслабші ранні постріли, потім коротшаємо «хвіст»."""
    by_time = sorted(shots, key=lambda e: e.t)
    pre, post = float(cfg.get("shot_pre_s", 2.0)), float(cfg.get("shot_post_s", 1.5))
    n_max = max(0, int(cfg.get("tail_full_shots", 3)))
    tail: list[Event] = []

    def split(n: int) -> list[Event]:
        tail[:] = by_time[-n:] if n else []
        if final is not None and final not in tail:
            tail.append(final)
        return [e for e in by_time if e not in tail]

    def build(early_evs: list[Event], compact_tail: bool) -> list[Segment]:
        segs = []
        for e in tail:
            a, b = _window(e, cfg, max_score, compact=compact_tail)
            segs.append(Segment(max(rec_start, a), min(rec_end, b), [e]))
        for e in early_evs:
            segs.append(Segment(max(rec_start, e.t - pre), min(rec_end, e.t + post), [e]))
        return _merge(segs, min(gap, 1.0))   # короткі шматки зливаємо лише впритул, щоб не тягнути паузи

    # 1) усі ранні постріли коротко + останні 3, потім 2 — повністю («як раніше»)
    for n in sorted({n_max, min(n_max, 2)}, reverse=True):
        segs = build(split(n), False)
        if _total(segs) <= limit:
            return segs
    # 2) не влазить — викидаємо найслабші РАННІ постріли (кінець бою лишається)
    for compact_tail in (False, True):
        keep = split(min(n_max, 2))
        segs = build(keep, compact_tail)
        while _total(segs) > limit and keep:
            keep.remove(min(keep, key=lambda e: float(e.extra.get("score", 0))))
            segs = build(keep, compact_tail)
        if _total(segs) <= limit:
            return segs
    return cap_segments(segs, limit)


def _covered(segs: list[Segment], evs: list[Event]) -> int:
    return sum(1 for e in evs if any(s.start <= e.t <= s.end for s in segs))


def _merge(segs: list[Segment], gap: float) -> list[Segment]:
    segs = sorted(segs, key=lambda s: s.start)
    out: list[Segment] = []
    for s in segs:
        if out and s.start - out[-1].end <= gap:
            o = out[-1]
            o.end = max(o.end, s.end)
            o.events += [e for e in s.events if e not in o.events]
        else:
            out.append(Segment(s.start, s.end, list(s.events)))
    return out


def _total(segs: list[Segment]) -> float:
    return sum(s.duration for s in segs)


def select_battle(battle: dict, cfg: dict, rec_start: float, rec_end: float,
                  speech: SpeechMap | None) -> tuple[list[Segment], Event | None]:
    moments = [e for e in battle["events"] if e.extra.get("moment")]
    if not moments:
        return [], None
    final = None
    if cfg["always_include_final"]:
        finals = [e for e in moments if e.type in (E.DEATH, E.KILL)]
        if finals:
            final = max(finals, key=lambda e: e.t)
    strong = [e for e in moments if float(e.extra.get("score", 0)) >= cfg["min_score"]]
    max_score = max((float(e.extra.get("score", 0)) for e in moments), default=1.0)
    if cfg.get("confirmed_first", True):
        # спершу постріли, підтверджені лічильником шкоди, потім решта — кожна група від сильнішого
        order = sorted(strong, key=lambda e: (not _confirmed(e), -float(e.extra.get("score", 0))))
    else:
        order = sorted(strong, key=lambda e: -float(e.extra.get("score", 0)))
    if final is not None:
        order = [final] + [e for e in order if e is not final]

    limit = speed_budget(cfg)          # з speed_fit — більше моментів, потім пришвидшення рівно до ліміту
    gap = float(cfg["merge_gap_s"])
    chosen = _pack(order, cfg, max_score, rec_start, rec_end, limit, gap, compact=False)
    shots = [e for e in order if _confirmed(e)] or [e for e in order if e.type == E.HIT]
    if _covered(chosen, shots) < len(shots):
        # усі постріли з повним запасом не влазять — коротший запас, щоб влізло більше пострілів
        compact = _pack(order, cfg, max_score, rec_start, rec_end, limit, gap, compact=True)
        if _covered(compact, shots) > _covered(chosen, shots):
            log.info("  Бій %s: %d пострілів не влазять у %.0f с з повним запасом — беру коротший запас "
                     "(%d з %d пострілів)", battle.get("index"), len(shots), limit,
                     _covered(compact, shots), len(shots))
            chosen = compact
        if _covered(chosen, shots) < len(shots) and cfg.get("short_early_shots", True):
            # і з коротким запасом не всі — ранні постріли «вистріл + шкода», останні 2–3 — повністю
            packed = _pack_shots(shots, final, cfg, max_score, rec_start, rec_end, limit, gap)
            if _covered(packed, shots) >= _covered(chosen, shots):  # не менше пострілів, і кінець бою — на місці
                log.info("  Бій %s: ранні постріли — коротко (вистріл + шкода), останні %d — повністю: "
                         "%d з %d пострілів", battle.get("index"), int(cfg.get("tail_full_shots", 3)),
                         _covered(packed, shots), len(shots))
                chosen = packed

    if speech is not None and cfg["speech_snap"]:
        chosen = _snap(chosen, cfg, speech, rec_start, rec_end, limit, gap)

    # події, що випадково потрапили в шматок, теж належать йому (для маркерів і звіту)
    for s in chosen:
        for e in battle["events"]:
            if s.start <= e.t <= s.end and e not in s.events and e.type not in (E.BATTLE_START, E.BATTLE_END):
                s.events.append(e)
        s.events.sort(key=lambda e: e.t)
    return sorted(chosen, key=lambda s: s.start), final


def _snap(segs: list[Segment], cfg: dict, speech: SpeechMap, rec_start: float, rec_end: float,
          limit: float, gap: float) -> list[Segment]:
    mx, mp = float(cfg["snap_max_s"]), float(cfg["min_pause_s"])
    # кінець можна тягнути далі — доки ви говорите / реагуєте (snap_after_max_s)
    mx_after = float(cfg.get("snap_after_max_s", mx))
    out = []
    for s in segs:
        first_ev = min(e.t for e in s.events)
        last_ev = max(e.t for e in s.events)
        a, b = s.start, s.end
        na = speech.find_pause(a, -1, mx, mp)                       # раніше
        if na is None:
            na = speech.find_pause(a, +1, min(mx / 2, max(0.0, first_ev - 0.5 - a)), mp)  # або трохи пізніше
        nb = speech.find_pause(b, +1, mx_after, mp)                 # пізніше: до кінця вашої мови
        if nb is None:
            nb = speech.find_pause(b, -1, min(mx / 2, max(0.0, b - last_ev - 0.5)), mp)
        out.append(Segment(max(rec_start, na if na is not None else a),
                           min(rec_end, nb if nb is not None else b), list(s.events)))
    out = _merge(out, gap)
    # якщо після підгонки вийшло довше за ліміт — повертаємо найслабші межі назад
    if _total(out) > limit:
        out = _merge([Segment(s.start, s.end, list(s.events)) for s in segs], gap)
    return out


def battle_strength(b: dict) -> int:
    """Більша з величин «шкода» / «засвіт» за бій. Підсумок лічильника не прочитався — сума влучань."""
    dmg = int(b.get("damage_total") or 0) or sum(int(e.value or 0) for e in b.get("events", []) if e.type == E.HIT)
    return max(dmg, int(b.get("assist_total") or 0))


def select_shorts(battles: list[dict], profile: dict, rec_start: float, rec_end: float,
                  speech: SpeechMap | None = None) -> list[Short]:
    cfg = profile["selection"]
    shorts: list[Short] = []
    skipped = []
    for b in battles:
        n_hits = sum(1 for e in b["events"] if e.type in (E.HIT, E.ASSIST) and e.extra.get("moment"))
        if n_hits < int(cfg.get("min_hits", 0)):
            skipped.append((b["index"], "жодного влучання"))
            continue
        lim = int(cfg.get("min_battle_value") or 0)
        if lim and battle_strength(b) < lim:
            skipped.append((b["index"], f"бій слабший за {lim} (шкода / засвіт {battle_strength(b)})"))
            continue
        segs, final = select_battle(b, cfg, rec_start, rec_end, speech)
        if not segs:
            skipped.append((b["index"], "немає моментів"))
            continue
        sc = sum(s.score for s in segs)
        dur = _total(segs)
        if sc < cfg["min_battle_score"]:
            skipped.append((b["index"], f"слабкий бій (score {sc:.1f})"))
            continue
        if dur < cfg["min_short_s"]:
            skipped.append((b["index"], f"закоротко ({dur:.1f} с)"))
            continue
        sh = Short(index=0, battle=b["index"], segments=segs, final_event=final)
        sh.title = make_title(sh, b)
        shorts.append(sh)
    if cfg.get("max_shorts"):
        shorts = sorted(shorts, key=lambda s: -s.score)[: int(cfg["max_shorts"])]
    shorts.sort(key=lambda s: s.segments[0].start)
    for i, sh in enumerate(shorts, 1):
        sh.index = i
        sh.name = f"Шортс {i:02d} — {sh.title}"
    for idx, why in skipped:
        log.info("  Бій %d пропущено: %s", idx, why)
    for sh in shorts:                         # жорстко: готовий шортс не довше 59,5 с (з пришвидшенням — теж)
        fit_speed(sh, cfg)
        if sh.speed > 1:
            log.info("  %s: моменти %.1f с → пришвидшення ×%.2f → %.1f с", sh.title, sh.duration, sh.speed,
                     sh.out_duration)
    return shorts


def make_title(sh: Short, battle: dict) -> str:
    evs = sh.events
    dmg = (battle.get("damage_total") or battle.get("damage_counter")
           or sum(int(e.value or 0) for e in evs if e.type == E.HIT))
    ast = battle.get("assist_total") or 0
    kills = sum(1 for e in evs if e.type == E.KILL)
    parts = [f"бій {battle['index']}"]
    if battle.get("tank"):
        parts.append(str(battle["tank"]))
    if dmg:
        parts.append(f"{dmg} шкоди")
    if ast:
        parts.append(f"{ast} засвіту")
    if kills:
        parts.append(f"знищень: {kills}")
    if any(e.type == E.DEATH for e in evs):
        parts.append("до останнього")
    emos = {e.extra.get("emotion") for e in evs if e.extra.get("emotion")}
    if emos:
        parts.append("/".join(sorted(emos)))
    return ", ".join(parts)


def describe(sh: Short) -> str:
    segs = "  ".join(f"{fmt_time(s.start, 0)}–{fmt_time(s.end, 0)}" for s in sh.segments)
    sp = f" (моменти {sh.duration:.1f} с, пришвидшено ×{sh.speed:.2f})" if sh.speed > 1 else ""
    return f"{sh.name}: {sh.out_duration:.1f} с{sp}, score {sh.score:.1f} | {segs}"
