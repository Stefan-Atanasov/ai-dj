"""Transition planner (PLAN_transitions.md 2.3): voice-safe candidates for A -> B, scored by simulation.

Inputs per song: data/analysis/<id>.json (vocal segments, LRCLIB lyric lines with chorus flags, loudness
curve 0.5 s) + library (bpm b, first downbeat g, key k, popularity p). Every candidate obeys the hard rules:
A's sung line has ended before the handover (and A's next line starts after it), B's singing starts on a
fresh phrase, the handover is on A's bar line. Scoring simulates level (dip), vocal overlap, stretch, key,
play length, anthem first-chorus skipping and variety. The LLM chooser picks among the top few.

  python plan.py <idA> <idB> [--target 170] [--last intro_under_line,phrase_cut]
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library  # noqa: E402
import transitions as tx  # noqa: E402

AN = DATA / "analysis"
TYPES = ("intro_under_line", "outro_intro", "phrase_cut", "drum_handover")

# Stem-aware simulation (2026-11-30): simulate() used only the full-mix loudness, but the renderer cuts A's
# drums + bass on the handover bar (drum_handover) and B's drums/bass come in only at the handover. Renders
# of the planner's picks measured 3-8 dB holes where it predicted ~2. With data/rhythm.json (drums+bass
# level per 0.5 s, rhythm_curves.py) the dip is simulated per stem group, and the seconds without a beat
# after the handover are penalised. Off by default until the host has heard the A/B (ab_beatsim.py).
import os  # noqa: E402
BEATSIM = os.environ.get("AIDJ_BEATSIM", "0") == "1"
_RHY: dict | None = None

# TX2 (2026-11-30 transition audit, OFF until the host approves data/renders/tx2 *.mp3 by ear):
#  * start entries: B's first N <= 4 intro bars play UNDER A's last line (render: -6 dB, high-pass sweep, no bass,
#    no vocal stem), bass swap on the handover; A's instrumental tail may fade over up to 8 bars (was 4)
#  * the candidate carries "b_at_h" (B's source second on the handover, snapped to B's downbeats) so planner and
#    renderer agree (half/double-time pairs were up to 1.5 s apart) and a tempo/offset fitted to beats.json in the
#    overlap ("grid"); a residual spread > 60 ms caps B's pre-roll at 2 bars
#  * render_mix: drum handovers keep B's melody/vocals out until the last bar, key clashes cross the melody stems
#    within 1 bar, A's vocal stem fades over 1 bar, level rider <= 3 dB, A built from the original file
# transitions v2: env AIDJ_TX2=1, or the file data/tx2_on (survives watchdog restarts; delete it + restart = off)
TX2 = os.environ.get("AIDJ_TX2", "0") == "1" or (Path(__file__).resolve().parent.parent / "data" / "tx2_on").exists()
# blend-aware choice (blend_map.py): env AIDJ_BLENDMAP=1 or the file data/blendmap_on (+ restart). Here: B's entries
# are computed once per pair (same result, ~1/7 of the CPU) and entries that leave little of B to play cost score
BLENDMAP = os.environ.get("AIDJ_BLENDMAP", "0") == "1" or (Path(__file__).resolve().parent.parent / "data" / "blendmap_on").exists()
MIN_LEFT = 110.0         # 22:20 'Chipi Chipi' (144 s) entered on its chorus: 61 s left to plan -> plain fade
# Reachable exit (2026-12-01, HANDOFF cause 3): 4 'quick plans' on 11-30 followed late entries into B. The player's
# body of B starts where the rendered clip ends (b_body_start); from there B needs a normal exit the player can
# still use, and >= 75 s left (else the next plan is a quick plan that takes cuts). Candidates without one are
# dropped while any other is left. env AIDJ_REACH=1 or the file data/reach_on (+ player restart). OFF until the
# host has heard A/B transitions (measurements: data/wip_blend/reach_*.py, test: tests/test_reach.py).
REACH = os.environ.get("AIDJ_REACH", "0") == "1" or (Path(__file__).resolve().parent.parent / "data" / "reach_on").exists()
# Applause / crowd inside a song (2026-12-01, host on the Hajde -> V tvoite ochi test: "had applause a bit and
# kinda meh"): Hajde's staged applause break at 2:36-2:42 looked like a clean 'no singing' exit. data/crowd_map.json
# (scan_crowd.py) holds those segments; a transition whose audible A tail before the handover or B's entry overlaps
# one costs CROWD_PEN. env AIDJ_CROWD=1 or the file data/crowd_on (+ restart). OFF until the host has heard it.
CROWD = os.environ.get("AIDJ_CROWD", "0") == "1" or (Path(__file__).resolve().parent.parent / "data" / "crowd_on").exists()
CROWD_PEN, CROWD_A_BEFORE = 2.0, 8.0
REACH_LEAD, REACH_TAIL = 12.0, 14.0   # = player.LEAD, player.TAIL (tests/test_reach.py checks it)
REACH_MIN_PLAY = 25.0                 # player._plan_bg: not before start + max(25, AHEAD_S + 6)
REACH_HURRY = 75.0                    # player._plan_bg: < 75 s left = quick plan (no DeepSeek, cuts accepted)
_REACH: dict = {}
_BEATS: dict[int, tuple[float, list[float], list[float]]] = {}


def beats_of(i: int) -> tuple[list[float], list[float]]:
    """(beats, downbeats) from data/stems/<id>/beats.json, cached by file mtime ([] if missing)."""
    p = DATA / "stems" / str(i) / "beats.json"
    try:
        mt = p.stat().st_mtime
    except OSError:
        return [], []
    hit = _BEATS.get(i)
    if hit is None or hit[0] != mt:
        d = json.loads(p.read_text(encoding="utf-8"))
        hit = (mt, [float(x) for x in d.get("beats", [])], [float(x) for x in d.get("downbeats", [])])
        _BEATS[i] = hit
    return hit[1], hit[2]


def snap_down(x: float, dbs: list[float], beats: list[float], bar: float) -> float:
    """B's downbeat nearest to x (within 0.3 bar), else its nearest beat (within 0.3 beat), else x."""
    for arr, tol in ((dbs, 0.3 * bar), (beats, 0.075 * bar)):
        if arr:
            k = bisect.bisect_left(arr, x)
            near = min((arr[j] for j in (k - 1, k) if 0 <= j < len(arr)), key=lambda d: abs(d - x))
            if abs(near - x) <= tol:
                return near
    return x


def tx2_b_h(b: dict, en: dict, bar_a: float, tempo_b: float) -> float:
    """B's source second that plays on the handover (TX2). Start entries carry it; otherwise B's line lands
    >= 3/4 of A's bar after the handover, on B's downbeat (render_mix used to snap 'near', which in a half-time
    pair could put B's line half a bar BEFORE the handover the planner simulated)."""
    if en.get("b_h") is not None:
        return float(en["b_h"])
    _, dbs = beats_of(b["i"])
    _, bar_b = bar_grid(b)
    x = en["at"] - bar_a * tempo_b
    if dbs:
        k = bisect.bisect_right(dbs, x + 1e-6)
        cands = [dbs[j] for j in (k - 1, k) if 0 <= j < len(dbs)]
        y = min(cands, key=lambda d: abs(d - x))
        if en["at"] - y < 0.75 * bar_a * tempo_b:      # too close to B's line: the downbeat before
            prev = [d for d in dbs if d < y]
            y = prev[-1] if prev else y
        return max(0.0, y)
    g = float(b.get("g") or 0.0)
    return max(0.0, g + math.floor((x - g) / bar_b + 0.5) * bar_b)


def grid_fit(a_id: int, b_id: int, h: float, b_h: float, t0: float, t1: float, tempo_b: float) -> dict | None:
    """Beat-grid error of the overlap [h+t0, h+t1] (output = A's seconds) when B's source second b_h sits on h
    and B plays at tempo_b; then a least-squares tempo + offset fit of B's beats onto A's (tempo within 3 % of
    tempo_b, offset <= 80 ms). -> {"tempo", "b_h", "err0"/"spread0" (ms, as planned), "err"/"spread" (ms, after
    the fit), "n"} or None (too few beats)."""
    import numpy as np
    A, B = np.array(beats_of(a_id)[0]), np.array(beats_of(b_id)[0])
    if len(A) < 8 or len(B) < 8:
        return None
    A = A[(A >= max(h + t0, h + (B[0] - b_h) / tempo_b) - 0.05) & (A <= h + t1 + 0.05)]
    if len(A) < 4:
        return None
    pa = float(np.median(np.diff(A)))

    def match(tp: float, bh: float):
        """For every beat of the sparser grid (half/double-time pairs) the nearest beat of the other:
        signed error (B late > 0), B's source second, A's second. No outliers dropped."""
        m = h + (B - bh) / tp
        sel = (m >= A[0] - 0.6 * pa) & (m <= A[-1] + 0.6 * pa)
        Bs, ms = B[sel], m[sel]
        if len(ms) < 4:
            return None
        few, many = (A, ms) if len(A) <= len(ms) else (ms, A)
        j = np.argmin(np.abs(few[:, None] - many[None, :]), axis=1)
        if len(A) <= len(ms):
            return ms[j] - A, Bs[j], A
        return ms - A[j], Bs, A[j]

    def stats(mm):
        if mm is None:
            return 999.0, 999.0
        e = mm[0]
        return float(np.median(np.abs(e)) * 1000), float((np.percentile(e, 90) - np.percentile(e, 10)) * 1000)

    err0, spread0 = stats(match(tempo_b, b_h))
    tp, bh = tempo_b, b_h
    for _ in range(3):
        mm = match(tp, bh)
        if mm is None:
            break
        e, xs, ys = mm
        ok = np.abs(e - np.median(e)) < 0.2 * pa          # the fit ignores outliers, the statistics don't
        if ok.sum() < 6:
            break
        x, y = xs[ok] - b_h, ys[ok] - h                   # y = off + x / tempo
        tpn = tp
        if np.ptp(x) > 6 * pa:
            sl = float(np.polyfit(x, y, 1)[0])
            # review 11-30: the fit may not push the stretch past the 6 % beat-match limit (8.6 % seen)
            if sl > 0 and abs(1.0 / sl / tempo_b - 1) <= 0.03 and abs(1.0 / sl - 1) <= max(0.06, abs(tempo_b - 1)):
                tpn = 1.0 / sl
        off = float(np.clip(np.mean(y - x / tpn), -0.08, 0.08))
        tp, bh = float(tpn), float(b_h - off * tpn)
    err, spread = stats(match(tp, bh))
    if err + spread >= err0 + spread0:                    # no better: keep the plan
        tp, bh, err, spread = tempo_b, b_h, err0, spread0
    return {"tempo": round(tp, 6), "b_h": round(bh, 4), "err0": round(err0), "spread0": round(spread0),
            "err": round(err), "spread": round(spread), "n": len(A)}


def rhythm_curve(i: int) -> list[float] | None:
    global _RHY
    if _RHY is None:
        p = DATA / "rhythm.json"
        _RHY = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return _RHY.get(str(i))


def _pow_at(c: list[float], s: float, e: float) -> float:
    i0, i1 = max(0, int(s * 2)), max(int(s * 2) + 1, int(e * 2))
    seg = c[i0:i1] or [-60.0]
    return sum(10 ** (v / 10) for v in seg) / len(seg)


def load_analysis(i: int) -> dict | None:
    p = AN / f"{i}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def cam_ok(a: str, b: str) -> bool:
    try:
        na, la, nb, lb = int(a[:-1]), a[-1], int(b[:-1]), b[-1]
    except (ValueError, IndexError, TypeError):
        return True  # unknown key: don't punish
    return (na - nb) % 12 in (0, 1, 11) if la == lb else na == nb


def fmt(x: float) -> str:
    return f"{int(x) // 60}:{x % 60:04.1f}"


# ---------------------------------------------------------------- song structure helpers
def _norm_line(x: str) -> str:
    import re
    return re.sub(r"[^\w]+", " ", x.lower()).strip()


def _line_ids(texts: list[str]) -> list[str]:
    """Same id for lines that are the same lyric (fuzzy >= 0.75: Whisper writes repeats slightly differently);
    empty lines get a unique id so they never match."""
    from difflib import SequenceMatcher
    reps, ids = [], []
    for k, x in enumerate(texts):
        n = _norm_line(x)
        if len(n) < 3:
            ids.append(f"_{k}")
            continue
        hit = next((r for r in reps if SequenceMatcher(None, n, r).ratio() >= 0.75), None)
        if hit is None:
            reps.append(n)
            hit = n
        ids.append(hit)
    return ids


def label_sections(lines: list[dict]) -> list[dict]:
    """Chorus = the block of >= 3 consecutive lines that returns later in the song after OTHER lines
    (a line/couplet sung twice in a row is a doubled verse, not a chorus - e.g. Azis "MMA").
    Picks the block covering the most lines; adjacent occurrences merge into one chorus section.
    Every line gets "chorus" (bool) and "sec" (index of its section; sections split at chorus edges
    and at >= 2.5 s pauses)."""
    T = _line_ids([l["text"] for l in lines])
    n, best = len(T), (0, None, [])
    for L in range(8, 2, -1):
        for i in range(0, n - L + 1):
            blk = T[i:i + L]
            if len(set(blk)) < 2 or any(b.startswith("_") for b in blk):
                continue
            occ, j = [i], i + L
            while j <= n - L:
                if T[j:j + L] == blk:
                    occ.append(j); j += L
                else:
                    j += 1
            if len(occ) < 2 or all(occ[k + 1] == occ[k] + L for k in range(len(occ) - 1)):
                continue                                # never returns after other material
            cover = L * len(occ)
            if cover > best[0]:
                best = (cover, L, occ)
    flag = [False] * n
    if best[1]:
        for o in best[2]:
            for k in range(o, o + best[1]):
                flag[k] = True
    out, sec = [], 0
    for k, l in enumerate(lines):
        if k and (flag[k] != flag[k - 1] or l["t"] - lines[k - 1]["e"] >= 2.5):
            sec += 1
        out.append(dict(l, chorus=flag[k], sec=sec))
    return out


HALLU = re.compile(r"дякую за перегляд|субтитр|абонирайте|благодаря за гледането|thanks? for watching|подпиши|"
                   r"продолжение следует|amara\.org|редактор|корректор|www\.|\.com|^\W*$|^\W*(музиката|музика|music)\W*$", re.I)


def whisper_lines(an: dict) -> list[dict]:
    """Whisper lyrics (Colab job) for songs LRCLIB doesn't have. Drops Whisper's classic hallucinations
    (YouTube outro phrases, lines over instrumental parts: < 30 % covered by the voice detector)."""
    p = DATA / "stems" / str(an["id"]) / "whisper.json"
    if not p.exists():
        return []
    voice = an.get("voice") or an["vocals"]["v"]
    out = []
    for sg in json.loads(p.read_text(encoding="utf-8")).get("segments", []):
        s_, e_, txt = float(sg["s"] or 0), float(sg["e"] or 0), (sg.get("text") or "").strip()
        if e_ <= s_ or not txt or HALLU.search(txt):
            continue
        cov = sum(max(0.0, min(e_, b) - max(s_, a)) for a, b in voice) / (e_ - s_)
        if cov < 0.3:
            continue
        w = sg.get("words") or []
        if w:                                  # word timings: tighter start/end than the segment
            s_, e_ = float(w[0][0]), float(w[-1][1])
        out.append({"t": round(s_, 2), "e": round(e_, 2), "text": txt, "chorus": False})
    return out


def downbeats(i: int) -> list[float]:
    """beat_this downbeats (Colab job), [] if not analysed yet."""
    p = DATA / "stems" / str(i) / "beats.json"
    return json.loads(p.read_text(encoding="utf-8")).get("downbeats", []) if p.exists() else []


def lines_of(an: dict) -> list[dict]:
    """Sung lines with start/end (+text, chorus): LRCLIB lyrics, else Whisper lyrics, else voice segments.
    Sections from Genius when it has the song, else from repeated blocks."""
    ly = (an.get("lyrics") or {}).get("lines") or []
    timed = [{"t": l["t"], "e": l["e"], "text": l["text"], "chorus": False} for l in ly] or whisper_lines(an)
    if timed:
        gp = DATA / "genius" / f"{an['id']}.json"
        if gp.exists():                      # human-labelled sections (Genius) beat any guess
            from genius import label_timed
            g = json.loads(gp.read_text(encoding="utf-8"))
            lab = None if g.get("miss") else label_timed(timed, g)
            if lab:
                return lab
        return label_sections(timed)
    # no lyrics: voice-detector segments (clarinet/synth solos are not singing), split at >= 0.6 s pauses
    return [{"t": a, "e": b, "text": "", "chorus": False} for a, b in (an.get("voice") or an["vocals"]["v"])]


def first_chorus_end(lines: list[dict], fallback: float) -> float:
    """End of the first chorus (never leave a song before the crowd has sung one chorus).
    The lyric chorus flags over-mark (repeated lines everywhere), so one chorus = a run of chorus lines
    without a >= 1.5 s pause, at most 45 s long."""
    start = end = None
    for l in lines:
        if not l["chorus"]:
            if start is not None:
                return end
            continue
        if start is None:
            start, end = l["t"], l["e"]
        elif l["t"] - end >= 1.5 or l["e"] - start > 45:
            return end
        else:
            end = l["e"]
    return end if end is not None else fallback


def voice_next(an: dict, x: float, tail: float = 0.7) -> float:
    """When does anyone sing next at/after x? (vocal map = truth: catches ad-libs the lyrics omit)
    A segment already running at x that ends within `tail` s is just the end of the line (VAD padding,
    held last syllable) and doesn't count."""
    for s_, e_ in an.get("voice") or an["vocals"]["v"]:
        if e_ <= x:
            continue
        if s_ <= x and e_ - x <= tail:
            continue
        return max(s_, x)
    return an["len"]


_HEAT: dict | None = None
_CROWD: dict | None = None


def crowd_segs(i: int) -> list[tuple[float, float]]:
    """Applause / crowd segments [(start, end)] in song i's source seconds (data/crowd_map.json, scan_crowd.py)."""
    global _CROWD
    if _CROWD is None:
        try:
            _CROWD = json.loads((DATA / "crowd_map.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _CROWD = {}
    return [(float(s[0]), float(s[1])) for s in (_CROWD.get(str(i)) or {}).get("segs") or []]


def crowd_hit(segs: list[tuple[float, float]], t0: float, t1: float) -> bool:
    return any(s < t1 and e > t0 for s, e in segs)


def replay(i: int) -> dict | None:
    """YouTube "Most replayed" for song i (data/heatmap.json, scripts/fetch_heatmap.py): the crowd's vote on its
    best parts. -> {"first_peak": s, "peak": s, "intro": mean value 3 s .. 25 s, "pts": [(t, v)]} or None.
    The first ~2 bins are inflated by people starting the video: clipped to the song's median."""
    global _HEAT
    if _HEAT is None:
        try:
            _HEAT = json.loads((DATA / "heatmap.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _HEAT = {}
    h = _HEAT.get(str(i)) or {}
    pts = [(float(t), float(v)) for t, v in h.get("pts") or []]
    if len(pts) < 20:
        return None
    med = sorted(v for _, v in pts)[len(pts) // 2]
    pts = [(t, min(v, med) if t < 5.0 else v) for t, v in pts]
    top = max(v for _, v in pts) or 1.0
    pts = [(t, v / top) for t, v in pts]
    first = next(t for t, v in pts if v >= 0.9)
    peak = max(pts, key=lambda x: x[1])[0]
    iv = [v for t, v in pts if 3.0 <= t <= 25.0]
    med = sorted(v for _, v in pts)[len(pts) // 2] or 1e-6
    # intro = how replayed the intro is vs the song's typical part (1.0 = average, >= 1.25 = a loved intro (top ~quarter))
    return {"first_peak": first, "peak": peak, "intro": (sum(iv) / len(iv)) / med if iv else 0.0, "pts": pts}


def line_onset(an: dict, t: float) -> float | None:
    """Voice onset of the lyric line timed at t. VAD marks a line's start a few tenths before the lyric
    timestamp, so a segment starting <= 1.5 s before t is the line itself (not singing before it).
    None = continuous singing from long before (no instrumental pre-roll).
    2026-11-30: checking t-0.1 instead hid B's intro on ~1/4 of tempo-matched pairs (46 -> 64 of 80 usable)."""
    for s_, e_ in an.get("voice") or an["vocals"]["v"]:
        if s_ <= t - 0.1 < e_:
            return s_ if s_ >= t - 3.0 else None
        if s_ > t:
            break
    return t


def voice_prev_end(an: dict, x: float) -> float:
    """End of the last singing that finished before x (0 if none)."""
    last = 0.0
    for s_, e_ in an.get("voice") or an["vocals"]["v"]:
        if e_ <= x - 0.05:
            last = e_
        elif s_ < x:
            return x            # singing at x
    return last


def bar_grid(t: dict) -> tuple[float, float]:
    return float(t.get("g") or 0.0), 4 * 60.0 / max(60.0, float(t.get("b") or 120))


def next_bar(x: float, g: float, bar: float, dbs: list[float] | None = None) -> float:
    """First bar line at/after x: the real downbeats when known (tempo drift, live recordings), else the
    constant-BPM grid from the first downbeat."""
    if dbs:
        k = bisect.bisect_left(dbs, x - 1e-6)
        if k < len(dbs):
            return dbs[k]
        return dbs[-1] + math.ceil((x - dbs[-1]) / bar - 1e-6) * bar
    return g + math.ceil((x - g) / bar - 1e-6) * bar


def level_at(an: dict, s: float, e: float) -> float:
    c = an["loud"]
    i0, i1 = max(0, int(s * 2)), max(int(s * 2) + 1, int(e * 2))
    seg = c[i0:i1] or [-60.0]
    return 10 * math.log10(sum(10 ** (v / 10) for v in seg) / len(seg))


def body_level(an: dict) -> float:
    c = sorted(an["loud"])
    return c[int(len(c) * 0.6)] if c else -20.0


# ---------------------------------------------------------------- candidates
def exits(a: dict, an: dict, start: float, target: float, early: bool = False, min_h: float = 0.0) -> list[dict]:
    """early=True (booth "Mix out soon"): no first-chorus / 50 s minimum, keep the earliest exits."""
    g, bar = bar_grid(a)
    dbs = downbeats(a["i"])
    ls = lines_of(an)
    if not ls:
        return []
    fce = first_chorus_end(ls, (ls[0]["t"] if ls else 0.0) + 50)
    length = an["len"]
    out = []
    voice = an.get("voice") or []
    for k, l in enumerate(ls):
        e = l["e"]
        if e < (start + 3 if early else max(fce, start + 50)):
            continue
        nt = ls[k + 1]["t"] if k + 1 < len(ls) else length
        for _ in range(4):   # held last note / ad-lib right after the line: leave after it (not never)
            seg = next(((s_, e_) for s_, e_ in voice if e_ > e + 0.2 and s_ < e + 3.0 and s_ < nt - 0.5), None)
            if not seg or seg[1] >= nt - 0.3:
                break
            e = max(e, seg[1])
        h = next_bar(e + 0.05, g, bar, dbs)
        nxt = min(ls[k + 1]["t"] if k + 1 < len(ls) else length, voice_next(an, e + 0.2))
        if nxt < h + 0.3 or h > length - 2:
            continue                                          # A would be cut mid-word / clip a pickup (incl. ad-libs)
        gap = nxt - h                                         # A truly without singing after the handover
        kind = "outro" if k + 1 == len(ls) else ("break" if gap >= 2 * bar else "line")
        out.append({"h": round(h, 2), "line_end": round(e, 2), "gap": round(gap, 2), "kind": kind,
                    "text": l["text"], "chorus": l["chorus"], "play": round(h - start, 1)})
    # keep the ones near the play target (plus the outro). 12-01 review (verified): drop the exits the player can no
    # longer reach (min_h) BEFORE keeping 6, or a late plan lost every exit while later clean ones existed; and keep
    # up to 3 more instrumental breaks (the cleanest exits) beyond the 6
    out = [x for x in out if x["h"] >= min_h] or out
    out.sort(key=(lambda x: x["h"]) if early else (lambda x: abs(x["play"] - target)))
    keep = out[:6] + [x for x in out[6:] if x["kind"] == "break"][:3] + [x for x in out[6:] if x["kind"] == "outro"]
    return keep


def entries(b: dict, bn: dict) -> list[dict]:
    g, bar = bar_grid(b)
    ls = lines_of(bn)
    body = body_level(bn)
    out = []
    if not ls:
        return [{"at": 0.0, "pre": 0.0, "kind": "start", "text": "", "loud": True}]
    prev_end = 0.0
    chorus_seen = False
    for k, l in enumerate(ls[:30]):
        if l["t"] > 90:
            break
        on = line_onset(bn, l["t"])                                    # truly instrumental before this line
        pre = 0.0 if on is None else on - max(prev_end if prev_end <= on else 0.0, voice_prev_end(bn, on - 0.05))
        loud = level_at(bn, l["t"], l["t"] + 4) >= body - 7
        kind = "intro" if k == 0 else ("chorus" if l["chorus"] and not chorus_seen else "phrase")
        if (kind == "intro" or (loud and pre >= 0.6)) or (kind == "chorus"):
            out.append({"at": round(l["t"], 2), "pre": round(max(0.0, pre), 2), "kind": kind, "text": l["text"],
                        "loud": loud, "chorus": l["chorus"]})
        chorus_seen = chorus_seen or l["chorus"]
        prev_end = l["e"]
    # B from its very start (user 2026-11-30: "the starting part is really good and you skipped it"): B's first
    # downbeat plays <= 2 bars under the end of A's line (before B's first shout/ad-lib), A's instrumental tail
    # fades, then B's whole intro plays alone. Encoded as an entry whose line sits 1 bar after the handover.
    first_voice = next((s_ for s_, e_ in (bn.get("voice") or []) if e_ - s_ > 0.25), ls[0]["t"])
    if ls[0]["t"] >= 8.0:
        dbs = downbeats(b["i"])
        # the first downbeat where B is audible: not deep inside a fade-in (12-01 review, verified: 19.5 % of songs
        # start > 15 dB under their body; song 394 is -39 dB at its first downbeat, 2.1 s)
        d0 = next((d for d in dbs if d >= 0.0 and level_at(bn, d, d + 1.0) >= body - 15), None) if dbs else 0.0
        if d0 is None or d0 > ls[0]["t"] - 4.0:
            d0 = next((d for d in dbs if d >= 0.0), 0.0) if dbs else 0.0
        pre_b = min(max(first_voice - d0 - 0.4, 0.0), 2 * bar)
        n_pre = min(4, int((first_voice - d0) / bar - 0.15) - 2) if TX2 else 0
        if n_pre >= 1:
            # TX2: B's first N intro bars under A's last line, the handover on B's bar N+1, B sings >= 2 bars later
            bts, _ = beats_of(b["i"])
            b_h = snap_down(d0 + n_pre * bar, dbs, bts, bar)
            out.insert(0, {"at": round(b_h + bar, 2), "pre": round(b_h - d0 + bar, 2), "kind": "start",
                           "text": "(song start)", "loud": level_at(bn, d0, d0 + 4) >= body - 7, "chorus": False,
                           "b_h": round(b_h, 3), "d0": round(d0, 3), "lead_src": round(b_h - d0, 3), "n_pre": n_pre})
        elif pre_b >= 0.8 * bar:
            out.insert(0, {"at": round(d0 + bar, 2), "pre": round(pre_b, 2), "kind": "start",   # B at h = its 1st downbeat
                           "text": "(song start)", "loud": level_at(bn, d0, d0 + 4) >= body - 7, "chorus": False})
    # dedupe, earliest first
    seen, res = set(), []
    for x in out:
        if x["at"] not in seen:
            seen.add(x["at"])
            res.append(x)
    return res[:6]


# ---------------------------------------------------------------- simulation + scoring
def simulate(a_an: dict, b_an: dict, ex: dict, en: dict, typ: str, bar_a: float, tempo_b: float,
             b_h: float | None = None, pre_cap: float | None = None, clash: bool = False) -> dict:
    """Approximate level (dB) every 0.5 s around the handover from the two loudness curves and the
    type's gain envelopes; vocal overlap = A singing after the handover while B sings in its pre-roll."""
    h, at = ex["h"], en["at"]
    pre, fade = plan_lengths(typ, ex, en, bar_a, tempo_b)
    if pre_cap is not None:
        pre = min(pre, pre_cap)
    b_at_h = at - 1.0 * bar_a * tempo_b if typ in ("intro_under_line", "drum_handover") else at
    if b_h is not None:                    # TX2: exactly what render_mix puts on the handover
        b_at_h = b_h
    ra_c, rb_c = (rhythm_curve(a_an.get("id")), rhythm_curve(b_an.get("id"))) if BEATSIM else (None, None)
    stems_ok = bool(ra_c and rb_c)
    pts, beat = [], []
    for k in range(int(-pre * 2) - 4, int((fade + 6) * 2)):
        t = k / 2
        ta, tb = h + t, b_at_h + t * tempo_b
        ga = 1.0 if t < 0 else max(0.0, math.cos(min(1.0, t / max(0.25, fade)) * math.pi / 2))
        if t < -pre:
            gb = 0.0
        elif t < 0:
            gb = math.sin((t + pre) / max(0.25, pre) * math.pi / 2) * (0.6 if typ == "drum_handover" else 1.0)
            if TX2 and typ == "intro_under_line":
                gb = min(gb, 0.5)               # render_mix TX2: B's intro at -6 dB under A's line
        else:
            gb = 1.0
        la = level_at(a_an, ta, ta + 0.5) if ta < a_an["len"] else -80
        lb = level_at(b_an, tb, tb + 0.5) if 0 <= tb < b_an["len"] else -80
        if TX2 and clash and t >= 0.5 * bar_a and typ in ("intro_under_line", "outro_intro") and ta < a_an["len"]:
            # render_mix TX2 key clash: A's melody + vocal stems are gone 1/2 bar after the handover, its drums
            # carry the fade (data/rhythm.json = drums + bass; the bass left on the handover: -3 dB)
            rc = rhythm_curve(a_an.get("id"))
            la = 10 * math.log10(min(10 ** (la / 10), _pow_at(rc, ta, ta + 0.5)) + 1e-12) - 3 if rc else la - 6
        if not stems_ok or typ == "phrase_cut":
            pts.append(10 * math.log10(ga ** 2 * 10 ** (la / 10) + gb ** 2 * 10 ** (lb / 10) + 1e-12))
            continue
        # per stem group, the way render_mix.render_plan builds it: R = drums+bass, rest = vocals+other
        PA, PB = 10 ** (la / 10), 10 ** (lb / 10)
        RA = min(PA, _pow_at(ra_c, ta, ta + 0.5)) if ta < a_an["len"] else 0.0
        RB = min(PB, _pow_at(rb_c, tb, tb + 0.5)) if 0 <= tb < b_an["len"] else 0.0
        d_out = fade if typ == "outro_intro" else min(fade, 2 * bar_a)
        gd = max(0.0, math.cos(min(1.0, t / max(0.25, d_out)) * math.pi / 2))   # A's drums after the bar
        if t < 0:
            pa, ra = PA, RA
        elif typ == "drum_handover":
            pa, ra = ga ** 2 * (PA - RA), 0.0               # A's drums + bass leave on the handover bar
        else:
            pa, ra = ga ** 2 * (PA - RA) + gd ** 2 * 0.5 * RA, gd ** 2 * 0.5 * RA   # bass cut, drums fade
        if t >= 0:
            pb, rb = PB, RB
        elif typ == "drum_handover":
            pb, rb = gb ** 2 * (PB - RB), 0.0               # only B's melody under A until the bar
        else:
            gdb = math.sin(min(1.0, max(0.0, (t + pre / 2) / max(0.25, pre / 2))) * math.pi / 2)
            pb, rb = gb ** 2 * (PB - RB) + gdb ** 2 * 0.5 * RB, gdb ** 2 * 0.5 * RB
        pts.append(10 * math.log10(pa + pb + 1e-12))
        if t >= 0:
            beat.append((t, 10 * math.log10(ra + rb + 1e-12)))
    ref_a = level_at(a_an, h - 8, h - 1)
    ref_b = level_at(b_an, b_at_h + (fade + 2) * tempo_b, b_at_h + (fade + 8) * tempo_b)
    worst = min(pts[4:]) if len(pts) > 4 else -60
    dip = max(0.0, min(ref_a, ref_b) - worst - 1.5)
    beat_gap = 0.0
    if stems_ok and beat:
        # a beat is back when drums+bass are within 8 dB of the songs' normal groove (A just before, B's p75)
        ref_beat = min(10 * math.log10(_pow_at(ra_c, h - 8, h - 1) + 1e-12), sorted(rb_c)[int(0.75 * len(rb_c))])
        sm = [sum(v for _, v in beat[max(0, j - 1):j + 1]) / len(beat[max(0, j - 1):j + 1]) for j in range(len(beat))]
        back = next((beat[j][0] for j in range(len(beat)) if sm[j] >= ref_beat - 8), beat[-1][0] + 0.5)
        beat_gap = max(0.0, back)
    # vocal overlap: A sings in [h - pre, h + fade] AND B sings in its timeline mapped to that window. 12-01 review
    # (Gemini, verified): A's last line in the pre-roll was ignored (e > h), so a shout or ad-lib in B's intro under
    # it counted 0 s (4 of 59 random top candidates hid 0.13-0.76 s)
    va = [(s, e) for s, e in (a_an.get("voice") or a_an["vocals"]["v"]) if e > h - pre and s < h + fade
          and not (ex.get("vocal_out") and s >= h)]      # vocal_out: A's later lines are muted
    vb = [(h + (s - b_at_h) / tempo_b, h + (e - b_at_h) / tempo_b) for s, e in (b_an.get("voice") or b_an["vocals"]["v"])]
    ov = 0.0
    for s1, e1 in va:
        for s2, e2 in vb:
            ov += max(0.0, min(e1, e2, h + fade) - max(s1, s2, h - pre))
    return {"dip_db": round(dip, 1), "vocal_overlap_s": round(ov, 2), "pre": round(pre, 2), "fade": round(fade, 2),
            "beat_gap_s": round(beat_gap, 1)}


def plan_lengths(typ: str, ex: dict, en: dict, bar_a: float, tempo_b: float) -> tuple[float, float]:
    """(seconds of B under A before the handover, seconds of A fading after it)."""
    room = min(ex["gap"], 2 * bar_a) if ex["kind"] != "outro" else min(ex["gap"], 4 * bar_a)
    if typ == "phrase_cut":
        return 0.0, min(0.5 * bar_a, max(0.2, ex["gap"]))
    if typ == "outro_intro":
        return min(en["pre"] / tempo_b, 8 * bar_a), min(ex["gap"], 8 * bar_a)
    pre = min(max(en["pre"] / tempo_b - bar_a, 0.0), 8 * bar_a)
    if TX2 and en.get("lead_src") is not None:   # TX2 start entry: B's intro from its first downbeat to the handover
        pre = min(float(en["lead_src"]) / tempo_b, 8 * bar_a)
    if typ == "intro_under_line":   # A's instrumental tail keeps going under B's start (instruments only)
        if TX2 and ex.get("vocal_out"):          # A's vocal stem leaves after its line: its band carries 4 bars
            return pre, 4 * bar_a
        return pre, max(0.3, min(max(ex["gap"] - 0.5, 0.0), (8 if TX2 else 4) * bar_a))
    if typ == "drum_handover":
        return min(pre, 4 * bar_a), max(bar_a, min(ex["gap"], 2 * bar_a))
    return pre, max(0.3, room)


def b_body_start(b: dict, c: dict, bar_a: float) -> float:
    """B's source second where the player's body of B starts after candidate c (the next plan's `start`):
    player.run sets cur_start = info["b_end"] - XF (20 ms); render_mix.render_plan (classic recipe, no breath
    bars - the player sets neither) ends the mix at pos = b_at_h + fade * tempo_b (minus fine_align's <= 70 ms
    shift), then plays TAIL more seconds of B, or, when B is stretched (|tempo_b - 1| > 0.4 %), glides back to
    B's own tempo over 16 of B's bars + max(1, TAIL - 16 bars): ~35-40 s instead of 14. A cut: tempo 1, B
    starts at/just before its entry (quiet_start only moves back), so `at` is the latest it can be."""
    typ = c["type"]
    tempo = 1.0 if typ == "phrase_cut" else float(c["tempo_b"])
    at = float(c["entry"]["at"])
    if typ == "phrase_cut":
        b_h = at
    elif c.get("b_at_h") is not None:          # TX2: the planner's grid-fitted B second on the handover
        b_h = float(c["b_at_h"])
    else:                                      # render_mix: B's bar line near its line - 1 of A's bars
        b_h = at - bar_a * tempo
    pos = max(0.0, b_h) + float(c["fade"]) * tempo
    if abs(tempo - 1) > 0.004:
        glide = 16 * 4 * 60.0 / max(60.0, float(b.get("b") or 120))
        return pos + glide + max(1.0, REACH_TAIL - glide) - 0.02
    return pos + REACH_TAIL - 0.02


def reach_limit(b: dict, bn: dict) -> float:
    """Latest body start from which B's own plan still finds a normal exit (exits(), early=False: a line
    ending >= max(first chorus end, start + 50), so h - LEAD >= start + 25 always holds) and is no quick plan
    (>= REACH_HURRY s left). Monotone in the start, so one exits() call per song: start -1e6 (only the first-
    chorus rule applies), target 1e9 (the latest exit first). exits() itself keeps h <= len - 2: an outro exit
    near the end is fine for a blend (fade_plan's len - 12 is the crossfade's own rule). Cached per song and
    analysis shape: exits() + lines_of cost ~0.1 s."""
    length = float(bn["len"])
    full = float(b.get("l") or length)
    key = (b["i"], length, full, len(bn.get("voice") or []), REACH_HURRY)
    hit = _REACH.get(key)
    if hit is None:
        exs = exits(b, bn, -1e6, 1e9, early=False)
        hit = -1e9
        if exs:
            last = max(exs, key=lambda e: e["h"])
            # exits() tests the line's own end; line_end may have slid past a held note (never into the next line)
            hit = max((float(l["e"]) for l in lines_of(bn) if l["text"] == last["text"]
                       and float(l["e"]) <= last["line_end"] + 0.011), default=last["line_end"]) - 50.0
        hit = min(hit, full - REACH_HURRY)
        if len(_REACH) > 20000:
            _REACH.clear()
        _REACH[key] = hit
    return hit


def reach_ok(b: dict, bn: dict, b_start: float) -> bool:
    """Body start b_start (rounded UP to the second: the strict side) leaves B a normal exit of its own."""
    return math.ceil(b_start) <= reach_limit(b, bn)


VARIETY_MAX_COST = 2.5   # 'never 3 of a kind' switches type only if the best other type is this close


def candidates(a: dict, b: dict, start: float, target: float, last_types: list[str], block: str = "",
               early: bool = False, min_h: float = 0.0) -> list[dict]:
    a_an, b_an = load_analysis(a["i"]), load_analysis(b["i"])
    if not a_an or not b_an:
        return []
    bpm_a, bpm_b = float(a["b"]), float(b["b"])
    gap_pct = tx.bpm_gap(bpm_a, bpm_b)
    f = 2 ** round(math.log2(bpm_b / bpm_a))
    match = gap_pct <= 0.06 and a.get("v", "4") == b.get("v", "4")
    tempo_b = bpm_a * f / bpm_b if match else 1.0
    _, bar_a = bar_grid(a)
    b_lines = lines_of(b_an)
    b_first_chorus = next((l["t"] for l in b_lines if l["chorus"]), None)
    rp_a, rp_b = replay(a["i"]), replay(b["i"])
    crowd_a, crowd_b = (crowd_segs(a["i"]), crowd_segs(b["i"])) if CROWD else ([], [])
    res = []
    exs = exits(a, a_an, start, target, early, min_h)
    # TX2 "vocal-out blend" (host 11-30: I Kissed A Girl -> Freed From Desire was cut): A has no instrumental
    # break, so leave right after a sung line, drop A's VOCAL stem there and blend A's band under B's intro
    vocal_out_ok = TX2 and match and not any(x["kind"] != "line" for x in exs)
    clash = not cam_ok(a.get("k"), b.get("k"))
    ens = entries(b, b_an) if BLENDMAP else None
    for ex in exs:
        for en in (entries(b, b_an) if ens is None else ens):
            for typ in TYPES:
                if typ in ("intro_under_line", "outro_intro") and not match:
                    continue
                if typ == "drum_handover" and match:
                    continue
                if typ == "outro_intro" and not (ex["kind"] == "outro" and ex["gap"] >= 6 * bar_a and en["pre"] >= 6 * bar_a):
                    continue
                vo = vocal_out_ok and typ == "intro_under_line" and ex["kind"] == "line"
                if typ in ("intro_under_line", "drum_handover") and ((ex["kind"] == "line" and not vo)
                                                                     or en["pre"] < 0.8 * bar_a):
                    continue
                ex_used = dict(ex, vocal_out=True) if vo else ex
                if typ == "drum_handover":   # unmatched tempos: A's instrumental tail plays on ~2 bars first
                    k = int(min(max(0.0, ex["gap"] - 1.0), 2 * bar_a) // bar_a)
                    if ex["gap"] < bar_a:
                        continue
                    ex_used = dict(ex, h=round(ex["h"] + k * bar_a, 2), gap=round(ex["gap"] - k * bar_a, 2),
                                   play=round(ex["play"] + k * bar_a, 1), tail_bars=k)
                if typ == "phrase_cut" and not en["loud"]:
                    continue
                en_used, b_h, grid, tempo_c = en, None, None, tempo_b
                if TX2 and typ != "phrase_cut":
                    if typ == "drum_handover" and en.get("b_h") is not None:
                        # unsynced beats: only B's FIRST intro bar (melody) under A's last bar, B drops on bar 2
                        _, bar_b = bar_grid(b)
                        bts, dbs = beats_of(b["i"])
                        bh1 = snap_down(float(en["d0"]) + bar_b, dbs, bts, bar_b)
                        en_used = dict(en, b_h=round(bh1, 3), lead_src=round(bh1 - float(en["d0"]), 3))
                    b_h = tx2_b_h(b, en_used, bar_a, tempo_b)
                    sim = simulate(a_an, b_an, ex_used, en_used, typ, bar_a, tempo_b, b_h=b_h, clash=clash)
                    if match and typ in ("intro_under_line", "outro_intro"):
                        grid = grid_fit(a["i"], b["i"], ex_used["h"], b_h, -sim["pre"], min(sim["fade"], 2 * bar_a), tempo_b)
                        if grid and grid["spread"] > 60 and sim["pre"] > 2 * bar_a + 0.05:
                            # beats drift apart over a long pre-roll: keep only the last 2 bars of it
                            sim = simulate(a_an, b_an, ex_used, en_used, typ, bar_a, tempo_b, b_h=b_h, pre_cap=2 * bar_a,
                                           clash=clash)
                            grid = grid_fit(a["i"], b["i"], ex_used["h"], b_h, -sim["pre"], min(sim["fade"], 2 * bar_a),
                                            tempo_b)
                        if grid and (grid["err"] > 50 or grid["spread"] > 100) and clash and not en["loud"]:
                            continue   # review 11-30: key clash + unsynced + quiet intro = A vanishes, silence
                        if grid:
                            tempo_c, b_h = grid["tempo"], grid["b_h"]
                else:
                    sim = simulate(a_an, b_an, ex_used, en, typ, bar_a, tempo_b)
                if typ != "phrase_cut" and sim["pre"] + sim["fade"] < 2 * bar_a:
                    continue                                          # would feel instant: not a blend
                score = {"intro_under_line": 1.0, "outro_intro": 1.2, "phrase_cut": -1.5, "drum_handover": 0.3}[typ]
                score += 0.12 * min(sim["pre"] + sim["fade"], 16.0)   # listener feedback: instant = "zero vibe"
                score -= 10 * sim["vocal_overlap_s"]
                score -= 0.8 * max(0.0, sim["dip_db"] - (6 if en["kind"] == "start" else 2))   # an intro is quieter by design
                if BEATSIM:   # the floor loses its beat: 1 bar is a DJ breakdown, longer is "zero vibe"
                    score -= 0.5 * max(0.0, sim["beat_gap_s"] - (4 if en["kind"] == "start" else 1) * bar_a)
                score -= 1.0 * max(0.0, abs(tempo_b - 1) * 100 - 3)
                score -= 0.025 * abs(ex_used["play"] - target)
                score -= 0.05 * max(0.0, 130 - ex_used["play"])            # under ~2:10 a hit feels cut short
                jump = gap_pct * 100                                  # tempo jump between the songs
                score -= (0.1 if typ == "phrase_cut" else 0.2) * max(0.0, jump - (10 if typ == "phrase_cut" else 8))
                if not cam_ok(a.get("k"), b.get("k")) and typ != "phrase_cut":
                    score -= 1.0
                if grid:                                             # TX2: beats that don't line up in the overlap
                    score -= 0.01 * max(0.0, grid["spread"] - 60)
                    if grid["err"] > 50 or grid["spread"] > 100:     # render swaps drums hard: nothing of A can stay
                        score -= 1.0 + (1.0 if not cam_ok(a.get("k"), b.get("k")) else 0.0)
                if BLENDMAP:                                         # too little of B left to plan its own exit
                    score -= 0.08 * max(0.0, MIN_LEFT - (b_an["len"] - en["at"]))
                if vo:
                    score -= 0.8                                     # A's singer is cut off by the stem, not a break
                if b.get("p", 5) >= 9 and b_first_chorus is not None and en["at"] > b_first_chorus + 1:
                    score -= 3.0                                     # don't skip an anthem's first chorus
                score -= 0.6 * last_types[-2:].count(typ)            # variety: a tie-breaker only (smooth > varied)
                if en["kind"] == "start":
                    score += 1.6                                     # the song's real intro plays (user preference)
                # YouTube "Most replayed": don't skip B's best part, love loved intros, don't leave A before its best
                b_from = max(0.0, en["at"] - en.get("pre", 0.0) - bar_a)   # ~where B's audio starts in the clip
                skips_peak = bool(rp_b and b_from > rp_b["first_peak"] + 2)
                if skips_peak:
                    score -= 1.0
                if rp_b and en["kind"] == "start" and rp_b["intro"] >= 1.25:   # top ~quarter: a clearly loved intro
                    score += 0.8
                if rp_a and ex_used["h"] < rp_a["first_peak"] + 8:
                    score -= 1.5
                if ex["kind"] == "line" and typ == "phrase_cut":
                    score -= 2.5                                     # cut right after a line: punchy, less smooth
                applause = None
                if CROWD:                                            # leave / enter on applause (Hajde, 12-01)
                    if crowd_hit(crowd_a, ex_used["h"] - CROWD_A_BEFORE, ex_used["h"] + 1.0):
                        applause = "A"
                    elif crowd_hit(crowd_b, b_from, float(en["at"]) + 4.0):
                        applause = "B"
                    if applause:
                        score -= CROWD_PEN
                cand = {"type": typ, "score": round(score, 2), "exit": ex_used, "entry": en,
                        "b_peak": rp_b["first_peak"] if rp_b else None, "skips_b_peak": skips_peak, "jump_pct": round(jump, 1), "tempo_b": round(tempo_b, 4),
                        "beatmatch": tempo_b != 1.0, **sim}
                if TX2 and typ != "phrase_cut":
                    cand.update(entry=en_used, b_at_h=round(b_h, 4), tempo_b=round(tempo_c, 6), tx2=True,
                                key_clash=not cam_ok(a.get("k"), b.get("k")),
                                beatmatch=match and typ in ("intro_under_line", "outro_intro"))
                    if grid:
                        cand["grid"] = grid
                if applause:
                    cand["applause"] = applause                      # only with CROWD on: off = unchanged dicts
                if REACH:
                    cand["b_body"] = round(b_body_start(b, cand, bar_a), 2)
                    cand["reach"] = reach_ok(b, b_an, cand["b_body"])
                res.append(cand)
    if REACH and res:
        # an entry that leaves B no usable exit of its own ends in a quick plan -> cut / crossfade / plain fade
        # (11-30: Chipi Chipi, Кеш кеш, Kazhi Chestno, Мръсна жега). Drop those while another candidate is left;
        # if none is (the player then tries another song): prefer the one that leaves the most of B
        ok = [c for c in res if c["reach"]]
        blends_ok = [c for c in ok if c["type"] != "phrase_cut"]
        top = lambda cs: max(cs, key=lambda c: c["score"])["type"]  # noqa: E731
        if ok and top(res) != "phrase_cut" and top(ok) == "phrase_cut":
            # never trade a blend now for a cut now (12-01 night sims: 3 of 8 REACH changes swapped an intro blend
            # for a phrase_cut, one failing player.check): a sure cut is worse than a possible quick plan later.
            # A reachable blend -> only blends; none -> nothing dropped or re-scored (switch-off order; the cuts'
            # reach=True keeps the player from hunting another song)
            if blends_ok:
                res = blends_ok
        elif ok:
            res = ok
        else:
            first = min(c["b_body"] for c in res)
            for c in res:
                c["score"] = round(c["score"] - 0.1 * (c["b_body"] - first), 2)
    if len(last_types) >= 2 and last_types[-1] == last_types[-2]:   # hard rule: never 3 of a kind in a row
        other = [c for c in res if c["type"] != last_types[-1] and c["type"] != "phrase_cut"]
        # ...but variety never forces a cut (user: cuts = "zero vibe"), nor a much worse transition (12-01 review,
        # verified: ANY other type won, even 10 points worse)
        if other and max(c["score"] for c in other) >= max(c["score"] for c in res) - VARIETY_MAX_COST:
            res = other
    res.sort(key=lambda c: -c["score"])
    # one per (type, exit) to give the chooser real alternatives
    seen, top = set(), []
    for c in res:
        k = (c["type"], c["exit"]["h"], c["entry"]["kind"] == "start")   # keep "from the start" as an alternative
        if k not in seen:
            seen.add(k)
            top.append(c)
    return top


def describe(c: dict) -> str:
    ex, en = c["exit"], c["entry"]
    a_line = f"'{ex['text'][:40]}'" if ex["text"] else "a sung line"
    b_line = f"'{en['text'][:40]}'" if en["text"] else "its first line"
    return (f"{c['type']}: A leaves at {fmt(ex['h'])} right after {a_line} ({ex['kind']}, {ex['gap']:.0f}s without singing after), "
            f"song played {ex['play'] // 60:.0f}:{ex['play'] % 60:02.0f}; B enters on its {en['kind']} {b_line} at {fmt(en['at'])}"
            f"{' with ' + str(round(c['pre'], 1)) + 's of its intro under A' if c['pre'] > 0.3 else ''}; "
            f"vocal overlap {c['vocal_overlap_s']}s, level dip {c['dip_db']}dB, "
            f"{'beat-matched, stretch ' + str(round(abs(c['tempo_b'] - 1) * 100, 1)) + '%' if c['beatmatch'] else 'no beat-matching'}"
            f"{'; applause in ' + ('A before the handover' if c['applause'] == 'A' else 'B at its entry') if c.get('applause') else ''}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("a", type=int)
    ap.add_argument("b", type=int)
    ap.add_argument("--target", type=float, default=170)
    ap.add_argument("--last", default="")
    args = ap.parse_args()
    lib = {t["i"]: t for t in load_library()}
    a, b = lib[args.a], lib[args.b]
    cs = candidates(a, b, 0.0, args.target, [x for x in args.last.split(",") if x])
    print(f"{a['a']} - {a['t']}  ->  {b['a']} - {b['t']}   ({len(cs)} candidates)")
    for c in cs[:6]:
        print(f"  {c['score']:6.2f}  {describe(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
