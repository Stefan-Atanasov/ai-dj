"""Offline transition renderer: A -> B rendered to audio with full control (no live-mixing limits).

Why: live Mixxx blends can only use 3-band EQ + volume, Mixxx-beat timing and no stems. Rendering ahead
(what every open-source auto-DJ does: valu-03/auto-dj-mix, ai-remixmate, djMixer) allows:
  * stems (Demucs): A's VOCALS leave before B's vocals arrive - the main cause of clashing chalga blends
  * Linkwitz-Riley band split (zero-phase, bands sum flat): bass handed over on the centre bar, never
    two basslines; A's vocal band ducked; equal-power curves for everything else
  * Rubber Band (ffmpeg) tempo match for B, with an eased glide back to B's own tempo afterwards
  * beat phase fine-aligned by onset cross-correlation (±70 ms), loudness matched (EBU R128)
Plan (where/how long) = the same as live: chorus-end mix-out (structure.json), B enters N beats before its
drop so the drop lands as A leaves (transitions.blend_in_point).

  python render_mix.py demo                       # renders a few transition demos -> data/renders/
  python render_mix.py pair <idA> <idB> [--no-stems]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, read_json  # noqa: E402
import transitions as tx  # noqa: E402

SR = 44100
OUT = DATA / "renders"
# TARGET_LUFS: see the loudness section below (-8 LUFS since 2026-11-30)


# ---------------------------------------------------------------- audio io
def decode(path: str, start: float = 0.0, dur: float | None = None, tempo: float = 1.0) -> np.ndarray:
    """Stereo float32 (n, 2) from `start` (source seconds), optionally time-stretched by Rubber Band
    (tempo > 1 = faster) keeping pitch. dur = source seconds to read."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0.0, start):.4f}"]
    if dur:
        cmd += ["-t", f"{dur:.4f}"]
    cmd += ["-i", path]
    if abs(tempo - 1.0) > 1e-4:
        cmd += ["-af", f"rubberband=tempo={tempo:.6f}:transients=crisp:detector=compound:phase=laminar:"
                       f"window=standard:smoothing=off:formant=preserved:pitchq=quality:channels=together"]
    cmd += ["-f", "f32le", "-ac", "2", "-ar", str(SR), "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def write(path: Path, y: np.ndarray):
    import soundfile as sf
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), y, SR, subtype="PCM_16")


def lufs_gain(y: np.ndarray) -> float:
    import pyloudnorm as pyln
    try:
        l = pyln.Meter(SR).integrated_loudness(y)
        return 10 ** ((TARGET_LUFS - l) / 20) if np.isfinite(l) else 1.0
    except Exception:  # noqa: BLE001
        return 1.0


PEAK_CEIL = 0.97                 # -0.26 dBFS: song gain never pushes a song's own peak above this


def limiter(y: np.ndarray, ceil: float = PEAK_CEIL, look: float = 0.005, hold: float = 0.06) -> np.ndarray:
    """Look-ahead peak limiter (2026-11-30, replaces a tanh soft clipper that would distort at club level):
    gain = min of what every sample needs over [t-hold, t+look], smoothed over 2*look - it is down BEFORE
    the peak arrives, holds 60 ms, recovers in 10 ms. Untouched when nothing exceeds `ceil` (song bodies:
    their gain is capped by their own peak, so only overlapping transitions are ever limited)."""
    a = np.abs(y).max(axis=1) if y.ndim == 2 else np.abs(y)
    if len(a) == 0 or float(a.max()) <= ceil:
        return y
    from scipy.ndimage import minimum_filter1d, uniform_filter1d
    need = np.minimum(1.0, ceil / np.maximum(a, 1e-9)).astype(np.float32)
    L, R = max(1, int(look * SR)), max(1, int(hold * SR))
    g = minimum_filter1d(need, size=R + L + 1, origin=(R - L) // 2, mode="nearest")   # window [t-R, t+L]
    g = uniform_filter1d(g, size=2 * L + 1, mode="nearest")
    out = y * (g[:, None] if y.ndim == 2 else g)
    return np.clip(out, -0.995, 0.995).astype(np.float32)


# ---------------------------------------------------------------- loudness: as loud as the masters
# 2026-11-30, host: "isn't it quieter than Spotify at max volume without normalisation? I want the loudest".
# Before: everything at -14 LUFS (Spotify's normalised level) - the chalga masters are ~-8 (library median
# -8.1, p25 -9.1), so we played ~6 dB below them. Now: -8 LUFS target, and a song is never raised past
# its own peak (PEAK_CEIL), so bodies are never limited/distorted; quiet old masters go up as far as clean.
TARGET_LUFS = float(os.environ.get("AIDJ_TARGET_LUFS") or -8.0)
LOUD_FILE = DATA / "loudness.json"     # {id: [integrated LUFS, sample peak]} of the whole file (loudness_scan.py)
_LOUD: dict | None = None
_LOUD_F: dict[str, str] = {}             # id -> file the cached level belongs to


def measure_file(path: str) -> tuple[float, float]:
    """(integrated LUFS, sample peak) of a whole file."""
    import pyloudnorm as pyln
    y = decode(path)
    if len(y) < SR:
        return float("nan"), 1.0
    try:
        l = float(pyln.Meter(SR).integrated_loudness(y))
    except Exception:  # noqa: BLE001
        l = float("nan")
    return l, float(np.abs(y).max())


def song_gain(t: dict) -> float:
    """THE gain of a song - render_plan, fade_plan and the player's song bodies all use this, so the level
    is the same on both sides of every join."""
    global _LOUD
    if _LOUD is None:
        _LOUD = read_json(LOUD_FILE, {}) or {}
    k = str(t["i"])
    if _LOUD_F.get(k, t["f"]) != t["f"]:      # the file was swapped (upgrade_lowq2): its old level is wrong
        _LOUD.pop(k, None)
    _LOUD_F[k] = t["f"]
    if k not in _LOUD:
        _LOUD[k] = list(measure_file(t["f"]))
    l, peak = _LOUD[k]
    g = 10 ** ((TARGET_LUFS - l) / 20) if l is not None and np.isfinite(l) else 1.0
    # at most MAX_LIMIT_DB of peak limiting: decoded Opus/AAC of 0 dBFS masters overshoots to 1.1-1.3 (what a
    # player without a limiter hard-clips); quiet old masters reach the target with a few dB on their peaks
    return float(min(g, PEAK_CEIL / max(peak, 1e-6) * 10 ** (MAX_LIMIT_DB / 20)))


MAX_LIMIT_DB = 3.0


class StreamLimiter:
    """limiter() for audio that arrives in chunks (song bodies): process(chunk, ahead) with the next 2*look
    seconds as `ahead` gives exactly the whole-signal result - no clicks or gain steps at chunk edges."""

    def __init__(self, ceil: float = PEAK_CEIL, look: float = 0.005, hold: float = 0.06):
        self.ceil, self.L, self.R = ceil, max(1, int(look * SR)), max(1, int(hold * SR))
        self.past = np.ones(self.R + 2 * self.L, np.float32)       # 'need' of the samples already played

    def _need(self, y: np.ndarray) -> np.ndarray:
        if not len(y):
            return np.ones(0, np.float32)
        return np.minimum(1.0, self.ceil / np.maximum(np.abs(y).max(axis=1), 1e-9)).astype(np.float32)

    def process(self, y: np.ndarray, ahead: np.ndarray) -> np.ndarray:
        from scipy.ndimage import minimum_filter1d, uniform_filter1d
        ny = self._need(y)
        need = np.concatenate([self.past, ny, self._need(ahead[:2 * self.L])])
        P = len(self.past)
        self.past = np.concatenate([self.past, ny])[-(self.R + 2 * self.L):]
        if float(need.min()) >= 1.0:
            return y
        L, R = self.L, self.R
        g = minimum_filter1d(need, size=R + L + 1, origin=(R - L) // 2, mode="nearest")
        g = uniform_filter1d(g, size=2 * L + 1, mode="nearest")[P:P + len(y)]
        return np.clip(y * g[:, None], -0.995, 0.995).astype(np.float32)


# ---------------------------------------------------------------- dsp
def bands(y: np.ndarray, lo: float = 180.0, hi: float = 2500.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Zero-phase Linkwitz-Riley-style split: low/mid/high that sum back to the input."""
    from scipy.signal import butter, sosfiltfilt
    low = sosfiltfilt(butter(2, lo, "low", fs=SR, output="sos"), y, axis=0)
    rest = y - low
    high = sosfiltfilt(butter(2, hi, "high", fs=SR, output="sos"), rest, axis=0)
    return low, rest - high, high


def lowband(y: np.ndarray, lo: float = 180.0) -> np.ndarray:
    """The low band of bands() alone (zero-phase): y - lowband(y) is the exact rest."""
    from scipy.signal import butter, sosfiltfilt
    return sosfiltfilt(butter(2, lo, "low", fs=SR, output="sos"), y, axis=0).astype(np.float32)


# Low-end swap (2026-11-30, research: DJs mix with EQ first - Kim et al. DAFx 2022 estimated EQ+fader
# from 50k real DJ transitions; DJtransGAN models a transition as EQ + fader): in a blend, B's kick and
# the low end of its "other" stem stay below 180 Hz-off until the handover bar, then ALL low end swaps on
# that downbeat together with the bass stem. Before: two kicks + two low-mid beds for several bars (mud,
# a level bump, then a dip). Off by default until the host has heard the A/B renders.
LOWSWAP = os.environ.get("AIDJ_LOWSWAP", "0") == "1"
# TX2 (plan.TX2, 2026-11-30 transition audit): longer, softer blends - see plan.py and tx2_env(). OFF by default.
# transitions v2: env AIDJ_TX2=1, or the file data/tx2_on (survives watchdog restarts; delete it + restart = off)
TX2 = os.environ.get("AIDJ_TX2", "0") == "1" or (Path(__file__).resolve().parent.parent / "data" / "tx2_on").exists()


# ---------------------------------------------------------------- transition recipes (variety)
# 2026-11-30, host: "transitions always the same". 92 live changes: 4 types, and every instance of a type used
# the SAME stem envelopes. DJs (and djay Automix: Fade/Filter/EQ/Dissolve/Neural Mix styles) vary HOW the
# stems move, not which effect they add. Recipes only change the instrumental stems (drums/bass/other) -
# vocal timing is the planner's, so "one voice at a time" holds for every recipe. No echo/loop/reverb (host).
#   classic      the original envelopes
#   drums_first  drum swap 2 bars before the handover: B's groove under A's last line, then the rest follows
#   filter       A darkens (low-pass 20k -> 300 Hz over its fade-out), B opens up (high-pass 1.5k -> 20 Hz)
#   staggered    one stem per bar: B drums, B other, then bass on the bar; A other, then A drums after it
#   long         everything of A's band fades over the whole fade window, B's melody over the whole intro
#   loop_out     (blends) A's first bar after its line loops (1-2 bars) and thins out (high-pass) under B
#   echo_out     (cuts, drum handovers) A's last beat goes into a 3/4-beat echo, A stops dry on the downbeat,
#                B drops; the repeats darken and thin out over ~2 bars
#   roll         (cuts, drum handovers) A's first instrumental bar after its line becomes a loop roll
#                (1 beat x2, 1/2 x2, 1/4 x2, 1/8 x4, high-pass rising), B drops on the next downbeat
# (research 2026-11-30: DJ TechTools "loop out", Crossfader looping guide, DJ.Studio echo out)
RECIPES_BLEND = ("classic", "drums_first", "filter", "staggered", "long", "loop_out")
RECIPES_DRUM_HANDOVER = ("classic", "filter", "echo_out", "roll")
RECIPES_CUT = ("classic", "echo_out", "roll")


def recipes_for(c: dict, bar: float) -> list[str]:
    """Recipes that fit this candidate's lengths (pre = B under A before the handover, fade = A after it)."""
    typ, pre, fade = c["type"], float(c["pre"]), float(c["fade"])
    gap = float((c.get("exit") or {}).get("gap") or 0)       # A's instrumental after its line
    if typ == "phrase_cut":
        return ["classic", "echo_out"] + (["roll"] if gap >= bar + 0.3 else [])
    if typ == "drum_handover":
        return (["classic"] + (["filter"] if pre >= bar else []) + ["echo_out"]
                + (["roll"] if gap >= bar + 0.3 else []))
    if typ not in ("intro_under_line", "outro_intro"):
        return ["classic"]
    out = ["classic", "filter"]
    if pre >= 2 * bar - 0.05:
        out.append("drums_first")
    if pre >= 2 * bar - 0.05 and fade >= 2 * bar - 0.05:
        out.append("staggered")
    if typ == "intro_under_line" and fade >= 2 * bar - 0.05:
        out.append("long")
    if fade >= 2 * bar - 0.05 and gap >= bar + 0.3:
        out.append("loop_out")
    return out


def sweep(y: np.ndarray, i0: int, i1: int, f0: float, f1: float, kind: str, order: int = 3) -> np.ndarray:
    """Time-varying Butterworth-shaped low/high-pass (zero-phase, STFT domain): cutoff f0 before sample i0,
    exponential glide to f1 at i1, f1 after. ~18 dB/oct (order 3)."""
    from scipy.signal import istft, stft
    n = len(y)
    f, t, Z = stft(y.T, fs=SR, nperseg=2048, noverlap=1536, boundary="even")
    u = np.clip((t * SR - i0) / max(1, i1 - i0), 0, 1)
    fc = f0 * (f1 / f0) ** u                                 # per frame
    F = np.maximum(f, 1.0)[:, None]
    g = 1 / np.sqrt(1 + (F / fc) ** (2 * order)) if kind == "lp" else 1 / np.sqrt(1 + (fc / F) ** (2 * order))
    _, x = istft(Z * g[None], fs=SR, nperseg=2048, noverlap=1536, boundary=True)
    x = x.T[:n]
    return np.pad(x, ((0, n - len(x)), (0, 0))).astype(np.float32)


def apply_recipe(recipe: str, typ: str, env: dict, nh: int, nf: int, b1: int) -> tuple[dict, dict]:
    """-> (envelopes, filters {stem key: (i0, i1, f0, f1, kind)}) for the recipe; classic = unchanged."""
    beat = max(1, b1 // 4)
    flt: dict = {}
    if recipe in ("classic", "echo_out", "roll"):
        return env, flt
    env = dict(env)
    if recipe == "loop_out":                       # the looped bar thins out (high-pass) and fades over A's window
        env["A_drums"] = [(nh, nh + nf, 1, 0)]
        env["A_other"] = [(nh, nh + nf, 1, 0)]
        flt["A_drums"] = (nh + b1, nh + nf, 40.0, 600.0, "hp")
        flt["A_other"] = (nh + b1, nh + nf, 40.0, 600.0, "hp")
        return env, flt
    if typ == "drum_handover":                     # only "filter": B's melody enters thin, A's darkens away
        flt["B_other"] = (0, nh, 1500.0, 20.0, "hp")
        env["B_other"] = [(0, max(1, nh // 2), 0, 0.8), (nh, nh + beat, 0.8, 1)]
        flt["A_other"] = (nh, nh + nf, 20000.0, 300.0, "lp")
        return env, flt
    if recipe == "drums_first":
        s = nh - 2 * b1
        env["A_drums"] = [(s, s + beat, 1, 0)]
        env["B_drums"] = [(s, s + beat, 0, 1)]
        env["B_other"] = [(nh - b1, nh, 0, 1)]
    elif recipe == "filter":
        flt["A_other"] = (nh, nh + nf, 20000.0, 300.0, "lp")
        flt["A_drums"] = (nh, nh + nf, 20000.0, 300.0, "lp")
        env["A_drums"] = [(nh, nh + nf, 1, 0)]
        flt["B_other"] = (0, nh, 1500.0, 20.0, "hp")
        flt["B_drums"] = (0, nh, 1500.0, 20.0, "hp")
        env["B_other"] = [(0, max(1, nh // 3), 0, 1)]
        env["B_drums"] = [(0, max(1, nh // 3), 0, 1)]
    elif recipe == "staggered":
        env["B_drums"] = [(nh - 2 * b1, nh - 2 * b1 + beat, 0, 1)]
        env["B_other"] = [(nh - b1, nh, 0, 1)]
        env["A_other"] = [(nh, nh + b1, 1, 0)]
        env["A_drums"] = [(nh + b1, nh + 2 * b1, 1, 0)]
    elif recipe == "long":
        env["A_drums"] = [(nh, nh + nf, 1, 0)]
        env["A_other"] = [(nh, nh + nf, 1, 0)]
        env["B_other"] = [(0, nh, 0, 1)]
        env["B_drums"] = [(int(nh * 0.2), nh, 0, 1)]
    return env, flt


def _reps(src: np.ndarray, lens: list[int], xf: int, fade_first: bool = False) -> np.ndarray:
    """src[0:L] played once per entry of lens, back to back; xf-sample equal-power crossfade at every seam
    (each repeat runs xf past its end and fades out under the next one). Output sum(lens) + xf samples."""
    t = np.linspace(0, np.pi / 2, xf, dtype=np.float32)[:, None]
    fin, fout = np.sin(t), np.cos(t)
    out = np.zeros((sum(lens) + xf, src.shape[1]), np.float32)
    o = 0
    for r, L in enumerate(lens):
        x = src[:L + xf]
        x = np.pad(x, ((0, L + xf - len(x)), (0, 0))).copy()
        if r or fade_first:
            x[:xf] *= fin
        x[L:L + xf] *= fout
        out[o:o + L + xf] += x
        o += L
    return out


def roll_bar(src: np.ndarray, b1: int) -> np.ndarray:
    """One bar of slip-roll from src's start: 1-beat loop x2, 1/2 x2, 1/4 x2, 1/8 x4, high-pass rising
    80 Hz -> 2.5 kHz, +3 dB over the bar. b1 + 3 ms samples (the tail fades under B's downbeat)."""
    beat = b1 / 4
    lens = [beat, beat, beat / 2, beat / 2, beat / 4, beat / 4] + [beat / 8] * 4
    lens = [int(round(x)) for x in lens]
    lens[-1] += b1 - sum(lens)
    y = _reps(src, lens, int(0.003 * SR))
    y = sweep(y, 0, b1, 80.0, 2500.0, "hp")
    return (y * np.linspace(1.0, 1.41, len(y), dtype=np.float32)[:, None]).astype(np.float32)


def echo_tail(x: np.ndarray, d: int, fb: float = 0.55, k: int = 6, wet: float = 0.7) -> np.ndarray:
    """Feedback-delay repeats of x (d samples apart, x * wet * fb^(j-1)), darker and thinner with every
    repeat (high-pass 300 -> 800 Hz, low-pass 7 -> 2 kHz across the tail). Output starts at x's start."""
    out = np.zeros((len(x) + k * d, x.shape[1]), np.float32)
    for j in range(1, k + 1):
        out[j * d:j * d + len(x)] += x * (wet * fb ** (j - 1))
    out = sweep(out, 0, len(out), 300.0, 800.0, "hp")
    return sweep(out, 0, len(out), 7000.0, 2000.0, "lp")


def rms_max(v: np.ndarray, i0: int, i1: int) -> float:
    """Loudest 50 ms RMS of v[i0:i1] (0 for an empty range)."""
    seg, w = v[max(0, i0):max(0, i1)], int(0.05 * SR)
    m = len(seg) // w
    return float(np.sqrt((seg[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1)).max()) if m else 0.0


def vocal_ref(v: np.ndarray) -> float:
    """Typical sung level of a vocal stem: 90th percentile of its 50 ms RMS."""
    w = int(0.05 * SR)
    m = len(v) // w
    return float(np.percentile(np.sqrt((v[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1)), 90)) if m else 0.0


def curve(n: int, t0: float, t1: float, kind: str) -> np.ndarray:
    """Gain over n samples: 'in' / 'out' equal-power between fractions t0..t1 of the window."""
    t = np.clip((np.linspace(0, 1, n) - t0) / max(1e-6, t1 - t0), 0, 1)
    g = np.sin(t * np.pi / 2) if kind == "in" else np.cos(t * np.pi / 2)
    return g[:, None].astype(np.float32)


def step(n: int, at: float, kind: str, width: float = 0.004) -> np.ndarray:
    """Near-instant handover (bass): ~width of the window around fraction `at`."""
    return curve(n, at - width / 2, at + width / 2, kind)


def movavg(x: np.ndarray, w: int) -> np.ndarray:
    """Centred moving average in O(n) (cumulative sum) - np.convolve with a 0.4-0.6 s window is O(n*w)."""
    w = max(1, int(w))
    c = np.cumsum(np.pad(x.astype(np.float64), (w // 2 + 1, w - w // 2), mode="edge"))
    return ((c[w:] - c[:-w]) / w)[:len(x)].astype(np.float32)


def level_rider(mix: np.ndarray, before: np.ndarray, after: np.ndarray, max_db: float = 6.0) -> np.ndarray:
    """Fill dips in the blend like a DJ riding the faders: target level glides (in dB) from A's level just
    before to B's level just after; gain only goes UP (<= max_db), smoothed over ~0.6 s."""
    def db(x):
        return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)
    n, w = len(mix), int(0.4 * SR)
    if n < 2 * w:
        return mix
    l0, l1 = db(before), db(after)
    env = np.sqrt(movavg((mix ** 2).mean(axis=1), w) + 1e-12)
    target = 10 ** (np.linspace(l0, l1, n) / 20)
    g = np.clip(target / env, 1.0, 10 ** (max_db / 20))
    g = movavg(g, int(0.6 * SR))
    # back to unity at both edges: the clip is concatenated with a_head / B's rest at gain 1, and a gain > 1 at
    # the edge was a level step at each seam (12-01 review)
    r = min(int(0.3 * SR), n // 4)
    ramp = np.ones(n)
    ramp[:r] = np.linspace(0.0, 1.0, r)
    ramp[n - r:] = np.linspace(1.0, 0.0, r)
    g = 1.0 + (g - 1.0) * ramp
    return (mix * g[:, None]).astype(np.float32)


XF = int(0.02 * SR)       # seam crossfade inside a rendered clip
PRIME = 0.1               # s of source decoded (and dropped) before each Rubber Band piece: its first ~15 ms fade in


def seamless(path: str, pieces: list[tuple[float, float, float]]) -> np.ndarray:
    """B's rest after the mix, decoded in pieces (p0 source s, dur source s, tempo) for the glide back to its own
    tempo, joined with XF crossfades. Returns XF EXTRA samples at the head (source just before pieces[0]) so the
    caller can crossfade the mix's tail into it. 12-01 review (Gemini, verified): the 4 glide pieces and the rest
    were joined with raw np.concatenate; every Rubber Band piece starts with a ~15 ms fade-in (-47 dB), so each
    seam was a dip + a jump = clicks in B for ~30 s after every beat-matched blend."""
    from concurrent.futures import ThreadPoolExecutor
    args = []
    for p0, dur, tp in pieces:
        pre = XF * tp / SR                                    # source seconds of the XF head samples
        prime = PRIME if abs(tp - 1.0) > 1e-4 else 0.0
        args.append((p0, dur, tp, pre, prime))
    with ThreadPoolExecutor(max(1, len(args))) as ex:         # decoded in parallel, as before (render time)
        ys = list(ex.map(lambda a: decode(path, a[0] - a[3] - a[4], a[4] + a[3] + a[1] + 0.05, a[2]), args))
    out = None
    for y, (p0, dur, tp, pre, prime) in zip(ys, args):
        drop = int(round(prime / tp * SR))
        if p0 - pre - prime < 0:                              # clipped at the file start: fewer samples to drop
            drop = max(0, drop - int(round((pre + prime - p0) / tp * SR)))
        want = XF + int(round(dur / tp * SR))                 # head XF (source just before p0) + body
        y = y[drop:drop + want]
        if len(y) < want:
            y = np.pad(y, ((0, want - len(y)), (0, 0)))
        out = y if out is None else xjoin(out, y)
    return out if out is not None else np.zeros((0, 2), np.float32)


def xjoin(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """a's last XF samples and b's first XF samples (its head) END at the same source moment: raised-cosine
    crossfade between them, so the join adds no length and no step."""
    w = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, XF)))[:, None].astype(np.float32)
    return np.concatenate([a[:-XF], a[-XF:] * (1 - w) + b[:XF] * w, b[XF:]])


def voice_active(v: np.ndarray, win_s: float = 0.1, rel_db: float = -24.0) -> np.ndarray:
    """Per-sample bool: is the (separated) vocal stem singing? RMS over 100 ms vs its own peak."""
    w = int(win_s * SR)
    e = np.sqrt(np.convolve((v ** 2).mean(axis=1), np.ones(w) / w, mode="same") + 1e-12)
    return e > e.max() * 10 ** (rel_db / 20)


def first_pause(active: np.ndarray, n: int, start: int, min_len: int, latest: int) -> int:
    """First sample >= start where the voice has been silent for min_len (start of that pause);
    if A sings straight through, the quietest moment before `latest`."""
    run = 0
    for i in range(start, min(n, len(active)), 256):
        run = run + 256 if not active[i] else 0
        if run >= min_len:
            return max(start, i - run + 256)
        if i > latest:
            break
    return min(latest, n - 1)


def onset_env(y: np.ndarray) -> np.ndarray:
    import librosa
    return librosa.onset.onset_strength(y=y.mean(axis=1), sr=SR, hop_length=256)


def fine_align(a: np.ndarray, b: np.ndarray, max_ms: float = 70.0) -> int:
    """Sample offset to delay B (>0) or advance it (<0) so the two beat patterns line up."""
    ea, eb = onset_env(a), onset_env(b)
    n = min(len(ea), len(eb))
    ea, eb = ea[:n] - ea[:n].mean(), eb[:n] - eb[:n].mean()
    k = int(max_ms / 1000 * SR / 256)
    best = max(range(-k, k + 1), key=lambda L: float(np.dot(ea[max(0, L):n + min(0, L)], eb[max(0, -L):n - max(0, L)])))
    return best * 256


# ---------------------------------------------------------------- stems
_SEP = None


def stems(y: np.ndarray) -> dict[str, np.ndarray] | None:
    """Demucs htdemucs on a short region -> {'vocals','drums','bass','other'} (n, 2), or None."""
    global _SEP
    try:
        import torch
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
    except ImportError:
        return None
    if _SEP is None:
        _SEP = get_model("htdemucs")
        _SEP.eval()
        torch.set_num_threads(6)
    import torch
    import torchaudio
    wav = torch.from_numpy(np.ascontiguousarray(y.T, dtype=np.float32))
    if SR != _SEP.samplerate:
        wav = torchaudio.functional.resample(wav, SR, _SEP.samplerate)
    with torch.no_grad():
        out = apply_model(_SEP, wav[None], device="cpu", split=True, overlap=0.15, progress=False)[0]
    res = {}
    for i, name in enumerate(_SEP.sources):
        s = out[i]
        if SR != _SEP.samplerate:
            s = torchaudio.functional.resample(s, _SEP.samplerate, SR)
        s = s.numpy().T
        res[name] = np.pad(s, ((0, max(0, len(y) - len(s))), (0, 0)))[:len(y)].astype(np.float32)
    return res


# ---------------------------------------------------------------- render
def render(a: dict, b: dict, out_a: float, lead: float = 25.0, tail: float = 30.0,
           use_stems: bool = True, beats: int | None = None) -> tuple[np.ndarray, dict]:
    """Audio of A from out_a-lead, the transition, then B for `tail` s after the blend. Returns (y, info)."""
    bpm_a, bpm_b = float(a["b"]), float(b["b"])
    N = beats or tx.blend_beats(a, b)
    T = N * 60.0 / bpm_a                                  # blend length, real seconds
    f = 2 ** round(math.log2(bpm_b / bpm_a))
    tempo_b = bpm_a * f / bpm_b                           # B playback speed during the blend
    in_b = tx.blend_in_point(a, b)
    ga, gb = song_gain(a), song_gain(b)

    A = decode(a["f"], out_a - lead, lead + T + 0.5) * ga
    # B: blend part at A's tempo, then glide back to its own tempo over 8 bars (eased steps)
    Bblend = decode(b["f"], in_b, T * tempo_b + 0.5, tempo=tempo_b) * gb
    glide_src = 32 * 60.0 / bpm_b * f
    if abs(tempo_b - 1) > 0.005:
        parts, pos = [], in_b + T * tempo_b
        for k in range(4):                                # 4 eased steps tempo_b -> 1.0
            w = (1 - math.cos((k + 1) / 5 * math.pi)) / 2
            tp = tempo_b + (1 - tempo_b) * w
            parts.append(decode(b["f"], pos, glide_src / 4, tempo=tp) * gb)
            pos += glide_src / 4
        Bafter = np.concatenate(parts + [decode(b["f"], pos, max(1.0, tail - glide_src)) * gb])
    else:
        Bafter = decode(b["f"], in_b + T * tempo_b, tail) * gb

    nL, nT = int(lead * SR), int(T * SR)
    a_head, a_blend = A[:nL], A[nL:nL + nT]
    bb = Bblend[:nT + 4096]
    shift = fine_align(a_blend, bb[:nT])
    if shift >= 0:
        bb = np.concatenate([np.zeros((shift, 2), np.float32), bb])[:nT]
    else:
        bb = bb[-shift:][:nT]
    bb = np.pad(bb, ((0, nT - len(bb)), (0, 0)))
    a_blend = np.pad(a_blend, ((0, nT - len(a_blend)), (0, 0)))

    vinfo = {}
    sa = stems(a_blend) if use_stems else None
    sb = stems(bb) if (use_stems and sa is not None) else None
    if sa and sb:
        # vocal-aware: A's singer finishes the current line (fade only in the first vocal pause), B's
        # vocals are held until A's are gone; the band (drums/bass/other) carries the blend
        va, vb = voice_active(sa["vocals"]), voice_active(sb["vocals"])
        p_end = first_pause(va, nT, start=0, min_len=int(0.5 * SR), latest=int(0.7 * nT))
        a_voc = np.ones((nT, 1), np.float32)
        fade = int(0.3 * SR)
        a_voc[p_end:p_end + fade, 0] = np.cos(np.linspace(0, np.pi / 2, len(a_voc[p_end:p_end + fade])))
        a_voc[p_end + fade:] = 0
        b_from = p_end + fade                                    # B's singing only after A's is gone
        b_voc = np.zeros((nT, 1), np.float32)
        b_voc[b_from:b_from + fade, 0] = np.sin(np.linspace(0, np.pi / 2, len(b_voc[b_from:b_from + fade])))
        b_voc[b_from + fade:] = 1
        mix = (sa["vocals"] * a_voc
               + sa["other"] * curve(nT, 0.25, 0.85, "out")
               + sa["drums"] * curve(nT, 0.45, 1.0, "out")
               + sa["bass"] * step(nT, 0.5, "out")               # bass handover on the centre bar
               + sb["drums"] * curve(nT, 0.0, 0.5, "in")
               + sb["other"] * curve(nT, 0.1, 0.6, "in")
               + sb["bass"] * step(nT, 0.5, "in")
               + sb["vocals"] * b_voc)
        vinfo = {"a_vocal_out_s": round(p_end / SR, 2), "b_vocal_first_s": round(int(np.argmax(vb)) / SR, 2) if vb.any() else None}
        how = "stems"
    else:
        al, am, ah = bands(a_blend)
        bl, bm_, bh = bands(bb)
        mix = (al * step(nT, 0.5, "out") + am * curve(nT, 0.15, 0.6, "out") + ah * curve(nT, 0.4, 1.0, "out")
               + bl * step(nT, 0.5, "in") + bm_ * curve(nT, 0.35, 0.85, "in") + bh * curve(nT, 0.0, 0.6, "in"))
        how = "eq"
    mix = level_rider(mix, a_head[-4 * SR:], Bafter[:4 * SR])
    y = limiter(np.concatenate([a_head, mix, Bafter]))
    return y, {**(vinfo if how == "stems" else {}), "how": how, "beats": N, "blend_s": round(T, 2), "tempo_b": round(tempo_b, 4),
               "align_ms": round(shift / SR * 1000, 1), "in_b": round(in_b, 2), "out_a": round(out_a, 2)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["demo", "pair"])
    ap.add_argument("ids", nargs="*", type=int)
    ap.add_argument("--no-stems", action="store_true")
    args = ap.parse_args()
    lib = {t["i"]: t for t in load_library()}
    struct = read_json(DATA / "structure.json", {}) or {}
    from autopilot import choose_out

    def find(name):
        return next(t for t in lib.values() if name.lower() in f"{t['a']} {t['t']}".lower())
    if args.mode == "pair":
        pairs = [(lib[args.ids[0]], lib[args.ids[1]])]
    else:
        pairs = [(find("Emanuela, Galin 5, 6, 7, 8"), find("Preslava Iztreznyavash")),
                 (find("Preslava Iztreznyavash"), find("Galin, Azis Тази дискотека")),
                 (find("Azis MMA"), find("GPS-A"))]
    for a, b in pairs:
        out_a = choose_out(a, 0.0, "Peak", struct)["o"]
        for use in ([False] if args.no_stems else [False, True]):
            y, info = render(a, b, out_a, use_stems=use)
            name = f"{a['t'][:24]} -> {b['t'][:24]} [{info['how']}]".replace("/", "-")
            p = OUT / f"{''.join(c for c in name if c not in '<>:\"\\\\|?*')}.wav"
            write(p, y)
            print(f"{p.name}  {json.dumps(info)}", flush=True)
            if use and info["how"] != "stems":
                print("  (demucs not available yet -> EQ version only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- vocal-aware plan (v3)
# DJ "intro under the last line": B's instrumental intro rises UNDER A's final sung line (one voice, A still
# loud -> no energy hole); the handover is the first bar line after A's last word before an instrumental
# stretch; A's band fades inside that stretch; B's first word lands ~1 bar after the handover.
def b_entry(b: dict, vb: dict) -> tuple[float, float]:
    """Where B should come in: the first sung phrase that starts LOUD (within 7 dB of the song's body),
    preceded by an instrumental stretch. Skips soft intros (Spotify-style starts at 0 leave a hole when
    the intro is quiet). Returns (instrumental start, phrase start) in B's seconds."""
    y = decode(b["f"], 0, 80).mean(axis=1)
    hop = SR // 2
    prof = np.array([20 * np.log10(np.sqrt(np.mean(y[k:k + hop] ** 2)) + 1e-9) for k in range(0, len(y) - hop, hop)])
    ref = float(np.median(prof[60:])) if len(prof) > 80 else float(np.median(prof))
    gaps = [g for g in vb.get("g", []) if g[1] <= 75]
    first = float(vb.get("first") or 0)
    if first >= 1.5 and not any(g[0] <= 0.1 for g in gaps):
        gaps.insert(0, [0.0, first])
    for bs, be in gaps:
        lvl = float(np.mean(prof[int(be * 2):int(be * 2) + 8])) if int(be * 2) < len(prof) else -99
        if lvl >= ref - 7:
            return float(bs), float(be)
    return 0.0, first


def plan_vocal(a: dict, b: dict, va: dict, vb: dict, start_a: float, target: float) -> dict:
    bpm_a, bpm_b = float(a["b"]), float(b["b"])
    bar = 4 * 60.0 / bpm_a
    ga = float(a.get("g") or 0.0)
    f = 2 ** round(math.log2(bpm_b / bpm_a))
    tempo_b = bpm_a * f / bpm_b if tx.bpm_gap(bpm_a, bpm_b) <= 0.06 else 1.0
    b_bs, b_first = b_entry(b, vb)        # B comes in on this phrase; only instrumental before it
    length = float(va["len"])
    cands = []
    gaps = [g for g in va.get("g", [])]
    if va.get("last") and not any(g[1] >= length - 0.5 for g in gaps):
        gaps.append([va["last"], length])
    for gs, ge in gaps:
        outro = ge >= length - 0.5
        if gs < start_a + 60 or gs < (va.get("first") or 0) + 45:
            continue
        h = ga + math.ceil((gs + 0.05 - ga) / bar) * bar               # bar line after A's last word
        room = (length - 0.5 if outro else ge - 0.3) - h               # before A sings again / ends
        if room < 1.2:
            continue
        fade_a = min(2 * bar, room)
        d = min(bar, room)                                             # B's first word d after handover
        pre = min(max((b_first - b_bs) / tempo_b - d, 0.0), 8 * bar)   # B's instrumental under A's last line
        in_b = max(0.0, b_first - (pre + d) * tempo_b)
        cands.append({"h": round(h, 2), "pre": round(pre, 2), "fade_a": round(fade_a, 2), "in_b": round(in_b, 2),
                      "why": "outro" if outro else f"break {gs:.0f}-{ge:.0f}s"})
    if not cands:
        h = float(a["o"])
        cands = [{"h": h, "pre": min(b_first, 4 * bar), "fade_a": 2 * bar, "in_b": max(0.0, b_first - 4 * bar - bar),
                  "why": "fallback"}]
    best = min(cands, key=lambda c: abs(c["h"] - start_a - target))
    return {**best, "tempo_b": round(tempo_b, 4), "beatmatch": tempo_b != 1.0, "b_phrase": round(b_first, 2),
            "cands": [(c["h"], c["why"]) for c in cands]}


def _env(n: int, segs: list[tuple[int, int, str]], start_val: float) -> np.ndarray:
    """Piecewise gain: start at start_val, then each (i0, i1, 'in'|'out') equal-power ramp; holds after."""
    g = np.full(n, start_val, np.float32)
    for i0, i1, kind in segs:
        i0, i1 = max(0, min(n, i0)), max(0, min(n, i1))
        if i1 > i0:
            t = np.linspace(0, 1, i1 - i0)
            g[i0:i1] = np.sin(t * np.pi / 2) if kind == "in" else np.cos(t * np.pi / 2)
        g[i1:] = 1.0 if kind == "in" else 0.0
    return g[:, None]


def render_v(a: dict, b: dict, p: dict, lead: float = 25.0, tail: float = 30.0) -> np.ndarray:
    h, pre, fade_a, in_b, tempo_b = p["h"], p["pre"], p["fade_a"], p["in_b"], p["tempo_b"]
    bar = 4 * 60.0 / float(a["b"])
    ga, gb = song_gain(a), song_gain(b)
    t0, L = h - pre, pre + fade_a
    A = (decode(a["f"], t0 - lead, lead + L + 0.5) * ga).astype(np.float32)
    nL, nT, nh = int(lead * SR), int(L * SR), int(pre * SR)
    a_head = A[:nL]
    a_bl = np.pad(A[nL:nL + nT], ((0, max(0, nT - len(A[nL:nL + nT]))), (0, 0)))
    bb = (decode(b["f"], in_b, L * tempo_b + 0.5, tempo=tempo_b) * gb).astype(np.float32)[:nT]
    bb = np.pad(bb, ((0, max(0, nT - len(bb))), (0, 0)))
    if p["beatmatch"] and nh > SR:
        sh = fine_align(a_bl[:nh], bb[:nh])
        bb = np.concatenate([np.zeros((sh, 2), np.float32), bb])[:nT] if sh >= 0 else np.pad(bb[-sh:], ((0, -sh), (0, 0)))
    pos = in_b + L * tempo_b
    if abs(tempo_b - 1) > 0.004:   # glide back to B's own tempo over 16 bars, 8 eased steps
        parts, seg = [], 16 * 4 * 60.0 / float(b["b"]) / 8
        for k in range(8):
            w = (1 - math.cos((k + 1) / 9 * math.pi)) / 2
            parts.append(decode(b["f"], pos, seg, tempo=tempo_b + (1 - tempo_b) * w))
            pos += seg
        after = np.concatenate(parts + [decode(b["f"], pos, max(1.0, tail - 8 * seg))]) * gb
    else:
        after = decode(b["f"], pos, tail) * gb
    sa, sb = stems(a_bl), stems(bb)
    q = int(0.3 * SR)
    fa, b1 = int(fade_a * SR), int(bar * SR)
    if p["beatmatch"]:
        mix = (sa["vocals"] * _env(nT, [(nh, nh + q, "out")], 1)
               + sa["other"] * _env(nT, [(nh, nh + fa, "out")], 1)
               + sa["drums"] * _env(nT, [(nh, nh + min(fa, b1), "out")], 1)
               + sa["bass"] * _env(nT, [(nh - 400, nh, "out")], 1)                  # bass handover on the bar
               + sb["other"] * _env(nT, [(0, nh, "in")], 0)
               + sb["drums"] * _env(nT, [(nh // 2, nh, "in")], 0)
               + sb["bass"] * _env(nT, [(nh, nh + 400, "in")], 0)
               + sb["vocals"])
    else:                          # unmatched tempos: B's beat only after A's beat is gone
        mix = (sa["vocals"] * _env(nT, [(nh, nh + q, "out")], 1)
               + sa["other"] * _env(nT, [(nh, nh + fa, "out")], 1)
               + sa["drums"] * _env(nT, [(nh, nh + int(0.12 * SR), "out")], 1)
               + sa["bass"] * _env(nT, [(nh, nh + int(0.12 * SR), "out")], 1)
               + sb["other"] * _env(nT, [(0, nh, "in")], 0)
               + sb["drums"] * _env(nT, [(nh, nh + int(0.05 * SR), "in")], 0)
               + sb["bass"] * _env(nT, [(nh, nh + int(0.05 * SR), "in")], 0)
               + sb["vocals"])
    mix = level_rider(mix, a_head[-4 * SR:], after[:4 * SR])
    return limiter(np.concatenate([a_head, mix, after]).astype(np.float32))


# ---------------------------------------------------------------- planner candidates -> audio (cached stems)
STEM_NAMES = ("vocals", "drums", "bass", "other")


def stem_region(i: int, start: float, dur: float, tempo: float = 1.0) -> dict[str, np.ndarray]:
    """The 4 cached stems of song i for [start, start+dur], decoded (and stretched) in parallel."""
    from concurrent.futures import ThreadPoolExecutor
    d = DATA / "stems" / str(i)
    with ThreadPoolExecutor(4) as ex:
        futs = {k: ex.submit(decode, str(d / f"{k}.opus"), start, dur, tempo) for k in STEM_NAMES}
        return {k: f.result() for k, f in futs.items()}


def _ramp(n: int, segs: list[tuple[float, float, float, float]]) -> np.ndarray:
    """Gain over n samples from (i0, i1, g0, g1) equal-power-ish segments (sin/cos shaped), held between."""
    g = np.ones(n, np.float32) * (segs[0][2] if segs else 1.0)
    for i0, i1, g0, g1 in segs:
        i0, i1 = int(max(0, min(n, i0))), int(max(0, min(n, i1)))
        if i1 > i0:
            t = np.linspace(0, 1, i1 - i0)
            shape = np.sin(t * np.pi / 2) if g1 > g0 else 1 - np.cos(t * np.pi / 2)
            g[i0:i1] = g0 + (g1 - g0) * shape
        g[i1:] = g1
    return g[:, None]


def _bar_line(x: float, g: float, bar: float, mode: str = "near", dbs: list[float] | None = None) -> float:
    """Bar line nearest to x (mode "near") or the last one at/before x ("down"): real downbeats when known."""
    if dbs:
        import bisect
        k = bisect.bisect_right(dbs, x + 1e-6)
        if mode == "down":
            return dbs[k - 1] if k else dbs[0]
        cands = [dbs[j] for j in (k - 1, k) if 0 <= j < len(dbs)]
        return min(cands, key=lambda d: abs(d - x))
    k = (x - g) / bar
    k = math.floor(k + 1e-6) if mode == "down" else round(k)
    return g + k * bar


def quiet_start(i: int, t: float, back: float = 1.0) -> float:
    """B must not start mid-word (11-30 'Грешна си': its line timestamp was 0.5 s late, the singer was already
    singing where the cut started B). -> t if B's vocal is quiet around t, else the start of the latest quiet
    moment (>= 120 ms) within `back` s before t; ValueError if B sings straight through (candidate skipped)."""
    w0 = max(0.0, t - back - 0.2)
    v = stem_region(i, w0, (t - w0) + 3.0)["vocals"]
    w = int(0.03 * SR)
    m = len(v) // w
    if m < 4:
        return t
    r = np.sqrt((v[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1))
    ref = float(np.percentile(r, 90)) + 1e-6          # the line after t is sung: its level is the reference
    k_t = int((t - w0) / 0.03)
    if r[max(0, k_t - 5):k_t + 2].max() < 0.3 * ref:
        return t
    run = 0
    for k in range(min(k_t, m - 1), -1, -1):          # backwards: the latest quiet run before t
        run = run + 1 if r[k] < 0.15 * ref else 0
        if run >= 4:
            return w0 + (k + run) * 0.03 - 0.03
    raise ValueError(f"B is mid-word at its entry ({t:.2f}s) and has no quiet moment within {back:.1f}s before")


def breath_bars(c: dict, b: dict, bar_a: float, tempo_b: float, want: int) -> int:
    """How many extra instrumental bars between A's last line and B's first line (0..want): B's intro must be
    really instrumental there (vocal stem quiet), A must stay instrumental that long after its line (exit gap)."""
    at, gap = float(c["entry"]["at"]), float((c.get("exit") or {}).get("gap") or 0)
    if want <= 0 or c["type"] not in ("intro_under_line", "outro_intro") or c["entry"].get("kind") == "start":
        return 0
    span = (want + 1) * bar_a * tempo_b
    w0 = max(0.0, at - span - 0.3)
    v = stem_region(b["i"], w0, (at - w0) + 4 * bar_a)["vocals"]
    w = int(0.05 * SR)
    m = len(v) // w
    if m < 4:
        return 0
    r = np.sqrt((v[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1))
    ref = float(np.percentile(r, 90)) + 1e-6
    for k in range(want, 0, -1):
        i0 = int((at - (k + 1) * bar_a * tempo_b - w0) / 0.05)
        i1 = int((at - 0.3 - w0) / 0.05)
        if i0 >= 0 and i1 > i0 and r[i0:i1].max() < 0.2 * ref and gap >= (k + 1) * bar_a + 0.5:
            return k
    return 0


def tx2_env(typ: str, env: dict, nh: int, nf: int, b1: int, gap_s: float, clash: bool,
            unsynced: bool = False, b_voc: int | None = None, vocal_out: bool = False) -> tuple[dict, dict]:
    """TX2 stem envelopes (on top of the classic ones) + filters {stem: (i0, i1, f0, f1, kind)}:
      * A's vocal stem (clarinet, reverb, shouts after the line) fades over 1 bar (was 0.25 s), never into A's
        next sung word (exit gap)
      * B's vocal stem is silent before the handover (blends + drum handovers: one voice at a time)
      * intro_under_line: B's drums + melody under A's line at -6 dB with a 300 -> 20 Hz high-pass sweep, up to
        full level over the last bar; B's bass still only from the handover (bass swap)
      * drum_handover (tempos not synced): B's melody only in the last bar (0 -> 0.6, high-pass), A's melody out
        within 1 bar
      * key clash: the melody stems cross within 1 bar around the handover; the long overlap is drums only
      * unsynced (the beat grids still disagree after the fit): never two drum stems at once, they swap on the bar
      * vocal_out (A has no instrumental break: plan.candidates): A's vocal stem leaves within 1 beat after its
        line, before its next word; A's band carries the blend"""
    env, flt = dict(env), {}
    beat = max(1, b1 // 4)
    va = int(min(b1, max(0.25 * SR, (gap_s - 0.3) * SR)))
    if b_voc is not None:                        # ...and is done before B's vocal stem has anything in it
        va = int(max(0.25 * SR, min(va, b_voc - nh)))
    if vocal_out:
        va = int(max(0.05 * SR, min(beat, (gap_s - 0.1) * SR)))
    env["A_vocals"] = [(nh, nh + va, 1, 0)]
    if typ in ("intro_under_line", "drum_handover"):
        env["B_vocals"] = [(0, 1, 0, 0), (nh, nh + beat, 0, 1)]
    if typ == "intro_under_line" and nh >= b1 // 2:
        ramp_in = min(beat, nh // 4)
        last = max(ramp_in, nh - b1)
        for k in ("drums", "other"):
            env[f"B_{k}"] = [(0, ramp_in, 0, 0.5), (last, nh, 0.5, 1)]
            flt[f"B_{k}"] = (0, nh, 300.0, 20.0, "hp")
    elif typ == "drum_handover":
        s0 = max(0, nh - b1)
        env["B_other"] = [(0, 1, 0, 0), (s0, nh, 0, 0.6), (nh, nh + b1 // 8, 0.6, 1)]
        flt["B_other"] = (s0, nh, 300.0, 20.0, "hp")
        env["A_other"] = [(nh, nh + min(nf, b1), 1, 0)]
    if clash and typ in ("intro_under_line", "outro_intro"):
        x0, x1 = max(0, nh - b1 // 2), nh + b1 // 2
        env["B_other"] = [(0, 1, 0, 0), (x0, x1, 0, 1)]
        env["A_other"] = [(x0, x1, 1, 0)]
        flt.pop("B_other", None)
        env["A_vocals"] = [(nh, nh + min(va, b1 // 2), 1, 0)]
        if not unsynced:                         # the long overlap is drums only: A's drums carry it
            env["A_drums"] = [(nh, nh + nf, 1, 0)]
    if unsynced and typ in ("intro_under_line", "outro_intro"):
        env["A_drums"] = [(nh, nh + int(0.06 * SR), 1, 0)]
        env["B_drums"] = [(nh, nh + int(0.05 * SR), 0, 1)]
        flt.pop("B_drums", None)
    return env, flt


def tx2_voice_onset(i: int | None) -> int | None:
    """Hook (measurement scripts replay the full render's value in single-stem renders)."""
    return i


def render_plan(a: dict, b: dict, c: dict, lead: float = 20.0, tail: float = 25.0) -> tuple[np.ndarray, dict]:
    """Render one plan.py candidate: `lead` s of A before the transition starts, the transition, `tail` s of B."""
    typ, h, pre, fade, tempo_b = c["type"], c["exit"]["h"], c["pre"], c["fade"], c["tempo_b"]
    at = c["entry"]["at"]
    beatmatch = c["beatmatch"]
    tx2 = TX2 and bool(c.get("tx2")) and typ != "phrase_cut"
    if typ == "phrase_cut":          # a cut needs no stretching: B simply starts on its bar at the handover
        tempo_b, beatmatch = 1.0, False
    bar_a = 4 * 60.0 / float(a["b"])
    gb, bar_b = float(b.get("g") or 0.0), 4 * 60.0 / float(b["b"])
    from plan import downbeats
    dbs_b = downbeats(b["i"])
    extra = 0
    if typ == "phrase_cut":
        b_at_h = _bar_line(at - 0.05, gb, bar_b, "down", dbs_b)
        if at - b_at_h > 1.2 * bar_b:
            b_at_h = at - 0.05
        b_at_h = quiet_start(b["i"], b_at_h)         # never start B mid-word
    else:
        # B's first line lands 1 bar after A's last one (classic) or 1 + `extra` bars: a breath of both
        # instrumentals, beat-matched (c["breath_bars"], player AIDJ_BREATH)
        extra = breath_bars(c, b, bar_a, tempo_b, int(c.get("breath_bars") or 0))
        b_at_h = _bar_line(at - (1 + extra) * bar_a * tempo_b, gb, bar_b, "near", dbs_b)
        if extra:
            fade = max(fade, (extra + 3) * bar_a)    # A's instruments carry the breath, then fade around B's line
        elif tx2 and c.get("b_at_h") is not None:
            b_at_h = float(c["b_at_h"])              # TX2: the planner's B second on the handover (grid-fitted)
    b_start = b_at_h - pre * tempo_b
    if b_start < 0:
        pre, b_start = b_at_h / tempo_b, 0.0
    recipe = c.get("recipe") or "classic"
    if recipe not in recipes_for(c, bar_a):
        recipe = "classic"
    if recipe in ("echo_out", "roll"):
        fade = max(fade, 2.5 * bar_a)       # room for the roll + B's drop / the echo tail inside the clip
    L = pre + fade
    ga, gbn = song_gain(a), song_gain(b)
    A = {k: v * ga for k, v in stem_region(a["i"], h - pre - lead, lead + L + 0.3).items()}
    a_orig = decode(a["f"], h - pre - lead, lead + L + 0.3) * ga if tx2 else None   # TX2: A = original + stem edits
    B = {k: v * gbn for k, v in stem_region(b["i"], b_start, L * tempo_b + 0.3, tempo_b).items()}
    nL, n, nh, nf = int(lead * SR), int(L * SR), int(pre * SR), int(fade * SR)
    fit = lambda x, m: np.pad(x[:m], ((0, max(0, m - len(x[:m]))), (0, 0)))  # noqa: E731
    a_head = sum(fit(A[k], nL) for k in STEM_NAMES) if a_orig is None else fit(a_orig, nL)
    Ab = {k: fit(A[k][nL:], n) for k in STEM_NAMES}
    Bb = {k: fit(B[k], n) for k in STEM_NAMES}
    shift = 0
    if beatmatch:
        w = slice(0, max(nh, int(2 * SR))) if nh > SR else slice(0, n)
        g2 = c.get("grid") or {}
        # TX2: B is already placed on A's beat_this grid (fit residual <= 60 ms): onset correlation only trims
        shift = fine_align(sum(Ab.values())[w], sum(Bb.values())[w],
                           25.0 if tx2 and g2 and float(g2.get("spread", 999)) <= 60
                           and float(g2.get("err", 999)) <= 25 else 70.0)   # review 11-30: a constant offset too
        for k in STEM_NAMES:
            Bb[k] = fit(np.concatenate([np.zeros((shift, 2), np.float32), Bb[k]]) if shift >= 0 else Bb[k][-shift:], n)
    q, sw, b1 = int(0.25 * SR), int(0.012 * SR), int(bar_a * SR)
    beat = b1 // 4
    # loops and rolls use A's drums + melody stems only: its vocal stem (which also carries backing shouts,
    # reverb tails and often the clarinet/zurna) stays muted after the line like in every recipe. Whether A
    # sings again is the planner's exit gap (recipes_for: gap >= 1 bar).
    dly, roll, echo_at, echo = 0, None, 0, None
    if recipe == "roll":
        # A's first bar after its line, drums + melody only (bass out = the riser), then B drops one bar later
        roll = roll_bar((Ab["drums"] + Ab["other"])[nh:nh + b1 + int(0.003 * SR)], b1)
        dly = b1
        for k in STEM_NAMES:
            Bb[k] = fit(np.concatenate([np.zeros((dly, 2), np.float32), Bb[k]]), n)
    if recipe == "loop_out":
        gap_s = float((c.get("exit") or {}).get("gap") or 0)
        lp = 2 * b1 if nf >= 4 * b1 and gap_s >= 2 * bar_a + 0.3 else b1
        for k in ("drums", "other"):
            src = Ab[k][nh:nh + lp + int(0.008 * SR)]
            reps = -(-(n - nh) // lp)
            Ab[k] = np.concatenate([Ab[k][:nh], _reps(src, [lp] * reps, int(0.008 * SR))[:n - nh]])
    if recipe == "echo_out":
        # A's last beat before the handover into the echo; its last sung word only if B doesn't sing during
        # the tail (one voice at a time)
        d = int(round(beat * (0.5 if float(a["b"]) > 120 else 1.0 if float(a["b"]) < 90 else 0.75)))
        tail_end = nh + beat + 6 * d
        HA = nL + nh
        full = {k: np.concatenate([A[k][:nL], Ab[k]]) for k in STEM_NAMES}
        b_ref = vocal_ref(Bb["vocals"])
        sing = rms_max(Bb["vocals"], nh, tail_end) < 0.12 * max(b_ref, 1e-4)
        x = full["other"] + 0.6 * full["drums"] + (full["vocals"] if sing else 0)
        x = x[max(0, HA - beat):HA].copy()
        f5 = min(len(x) // 2, int(0.005 * SR))
        x[:f5] *= np.linspace(0, 1, f5, dtype=np.float32)[:, None]
        x[-f5:] *= np.linspace(1, 0, f5, dtype=np.float32)[:, None]
        echo, echo_at = echo_tail(x, d), HA - len(x)
    if typ == "phrase_cut":
        env = {"A_vocals": [(0, int(0.03 * SR), 1, 0)], "A_drums": [(0, int(0.03 * SR), 1, 0)],
               "A_bass": [(0, int(0.03 * SR), 1, 0)], "A_other": [(0, nf, 1, 0)],
               "B_vocals": [(0, int(0.01 * SR), 0, 1)], "B_drums": [(0, int(0.01 * SR), 0, 1)],
               "B_bass": [(0, int(0.01 * SR), 0, 1)], "B_other": [(0, int(0.01 * SR), 0, 1)]}
    elif typ == "drum_handover":
        env = {"A_vocals": [(nh, nh + q, 1, 0)], "A_drums": [(nh, nh + int(0.06 * SR), 1, 0)],
               "A_bass": [(nh, nh + int(0.06 * SR), 1, 0)], "A_other": [(nh, nh + nf, 1, 0)],
               "B_vocals": [(0, 1, 1, 1)], "B_drums": [(nh, nh + int(0.05 * SR), 0, 1)],
               "B_bass": [(nh, nh + int(0.05 * SR), 0, 1)], "B_other": [(0, nh, 0, 0.6), (nh, nh + q * 2, 0.6, 1)]}
    else:  # intro_under_line / outro_intro: beat-matched, bass handed over on the handover bar
        d_out = nf if typ == "outro_intro" else min(nf, 2 * b1)
        env = {"A_vocals": [(nh, nh + q, 1, 0)], "A_drums": [(nh, nh + d_out, 1, 0)],
               "A_bass": [(nh - sw, nh, 1, 0)], "A_other": [(nh, nh + nf, 1, 0)],
               "B_vocals": [(0, 1, 1, 1)], "B_drums": [(int(nh * (0.3 if typ == "outro_intro" else 0.5)), nh, 0, 1)],
               "B_bass": [(nh, nh + sw, 0, 1)], "B_other": [(0, nh, 0, 1)]}
    if extra:
        recipe = "classic"                           # the breath is its own shape
        nl = nh + extra * b1                         # ~ B's first line (1 + extra bars after A's last)
        env["A_drums"] = [(nl, min(n, nl + 2 * b1), 1, 0)]
        env["A_other"] = [(nh + b1, min(n, nl + 2 * b1), 1, 0)]
    env, flt = apply_recipe(recipe, typ, env, nh, nf, b1)
    if tx2 and recipe == "classic" and not extra:
        g_ = c.get("grid")
        bv = Bb["vocals"][nh:]
        wv = int(0.05 * SR)
        mv = len(bv) // wv
        b_voc = None
        if mv:
            rv = np.sqrt((bv[:mv * wv] ** 2).mean(axis=1).reshape(mv, wv).mean(axis=1))
            on = np.nonzero(rv > 0.12 * max(vocal_ref(Bb["vocals"]), 1e-4))[0]
            b_voc = nh + int(on[0]) * wv if len(on) else None
        b_voc = tx2_voice_onset(b_voc)
        env, flt2 = tx2_env(typ, env, nh, nf, b1, float((c.get("exit") or {}).get("gap") or 0),
                            bool(c.get("key_clash")),
                            bool(g_) and (float(g_["err"]) > 50 or float(g_["spread"]) > 100), b_voc,
                            bool((c.get("exit") or {}).get("vocal_out")))
        flt = {**flt, **flt2}
    if recipe in ("echo_out", "roll"):
        cut = [(nh, nh + int(0.01 * SR), 1, 0)]        # A stops dry on the downbeat (10 ms)
        env = dict(env, **{f"A_{k}": cut for k in STEM_NAMES})
        if recipe == "roll":                          # B drops on the downbeat after the roll
            env.update({f"B_{k}": [(nh + dly, nh + dly + int(0.01 * SR), 0, 1)] for k in STEM_NAMES})
    # every overlapping type (blends and drum handovers - the planner's most common pick: 29 of 60 random
    # top-song pairs); phrase cuts have no overlap
    lowswap = LOWSWAP and typ != "phrase_cut" and nh > int(0.5 * SR)
    # TX2 blends: ONE low end at a time - A's kick, low melody and residual below 180 Hz leave on the handover
    # downbeat, B's come in there (B's high-pass sweep stops at 120 Hz until then)
    low2 = tx2 and recipe == "classic" and not extra and typ in ("intro_under_line", "outro_intro") and nh > int(0.5 * SR)
    sw2 = int(0.025 * SR)
    swap_a, swap_b = _ramp(n, [(nh - sw2, nh, 1, 0)]), _ramp(n, [(nh, nh + sw2, 0, 1)])
    mix = np.zeros((n, 2), np.float32)
    if a_orig is not None:
        # TX2: A = its original audio + (g_k - 1) * stem_k: exact while every stem is at 1 (the stem sum misses
        # -20..-24 dB of the original); the residual follows the loudest remaining A stem
        a_res = fit(a_orig[nL:], n) - sum(Ab.values())
        wr = np.max(np.concatenate([_ramp(n, env[f"A_{k}"]) for k in STEM_NAMES], axis=1), axis=1)[:, None]
        if (c.get("exit") or {}).get("vocal_out"):
            wr = _ramp(n, env["A_vocals"])       # the residual carries some of A's voice: it leaves with it
        if low2:
            lo = lowband(a_res)
            mix += lo * np.minimum(wr, swap_a) + (a_res - lo) * wr
        else:
            mix += a_res * wr
    for side, S in (("A", Ab), ("B", Bb)):
        for k in STEM_NAMES:
            r = _ramp(n, env[f"{side}_{k}"])
            if low2 and k in ("drums", "other"):
                if side == "A":
                    lo = lowband(S[k])
                    mix += lo * np.minimum(r, swap_a) + (S[k] - lo) * r
                else:
                    if f"B_{k}" in flt:
                        i0, i1, f0, f1, kind = flt[f"B_{k}"]
                        hi = sweep(S[k], i0, i1, f0, max(f1, 120.0), kind)
                    else:
                        hi = S[k] - lowband(S[k])
                    mix += hi * r + (S[k] - hi) * np.minimum(r, swap_b)
            elif f"{side}_{k}" in flt:
                i0, i1, f0, f1, kind = flt[f"{side}_{k}"]
                mix += sweep(S[k], i0, i1, f0, f1, kind) * r
            elif lowswap and k in ("drums", "other"):
                lo = lowband(S[k])
                sw2 = int(0.025 * SR)        # 25 ms: a DJ's low-EQ swap on the downbeat, no click
                swap = [(nh - sw2, nh, 1, 0)] if side == "A" else [(nh, nh + sw2, 0, 1)]
                mix += lo * _ramp(n, swap) + (S[k] - lo) * r
            else:
                mix += S[k] * r
    if roll is not None:
        mix[nh:nh + len(roll)] += roll[:n - nh]
    # B's source position where the mix ends: fine_align delayed (shift > 0) or advanced B by `shift` output
    # samples, so the rest of B continues from there (2026-11-30 review: `b_start + L * tempo_b` skipped or
    # repeated up to 70 ms of B at the seam after every beat-matched blend)
    pos = b_start + (L - (shift + dly) / SR) * tempo_b
    if abs(tempo_b - 1) > 0.004:   # glide back to B's own tempo over 16 bars: 4 eased steps, then B as it is
        seg, pieces, p = 16 * bar_b / 4, [], pos
        for k in range(4):
            w_ = (1 - math.cos((k + 1) / 5 * math.pi)) / 2
            pieces.append((p, seg, tempo_b + (1 - tempo_b) * w_))
            p += seg
        pieces.append((p, max(1.0, tail - 4 * seg), 1.0))
        b_end = p + max(1.0, tail - 4 * seg)
    else:
        pieces = [(pos, tail, 1.0)]
        b_end = pos + tail
    after = seamless(b["f"], pieces) * gbn        # XF extra head samples: crossfaded with mix's tail
    mix = level_rider(mix.astype(np.float32), a_head[-4 * SR:], after[XF:XF + 4 * SR], 3.0 if tx2 else 6.0)
    y = np.concatenate([a_head, xjoin(mix, after)]).astype(np.float32)
    if echo is not None:
        e = echo[:len(y) - echo_at]
        y[echo_at:echo_at + len(e)] += e
    y = limiter(y)
    return y, {"type": typ, "h": h, "pre": round(pre, 2), "fade": round(fade, 2), "b_start": round(b_start, 2),
               "lowswap": lowswap, "recipe": recipe, "breath": extra, "tx2": tx2,
               "align_ms": round(shift / SR * 1000, 1), "transition_at": round(lead, 1),
               # for the gapless player: the clip replaces A from a_from on and B up to b_end (source seconds)
               "a_from": round(h - pre - lead, 3), "b_end": round(b_end, 3), "ga": float(ga), "gb": float(gbn)}
