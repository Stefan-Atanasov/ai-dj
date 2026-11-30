"""Deterministic, beat-quantized transitions (replaces the planned osc_transitions.py:
stock Mixxx has no OSC, so these go over MIDI SysEx and run inside Mixxx's JS engine,
timed by Mixxx's own beat clock - no LLM latency involved).

Rules (user listening tests 2026-11-29: the 1/4-beat loop roll and long echoes sounded bad; Spotify
Automix-style blends are the reference. Recipe from open-source auto-DJs valu-03/auto-dj-mix and
Chunduri-Aditya/ai-remixmate: phrase-aligned, equal-power, bass handed over on the centre bar line,
incoming track tempo-synced, stretch <= ~6%):
  * same feel, octave-folded BPM gap <= 6%  -> blend (32 beats if gap <= 3%, else 16; B from its intro
                                               so its drop lands as A finishes; A's mids ducked)
  * kyuchek <-> 4/4, or gap 6-8%            -> cut  (half-bar echo on A, B lands on the beat at its drop)
  * gap > 8%                                -> echo (4-beat echo-out, B slams in at its drop)
BPM gaps are octave-folded: 80 vs 160 BPM is the same groove (detectors read chalga at half/double).
"""
from __future__ import annotations

import math
import time

from mixxx_link import MixxxLink, ch

BLEND_LIMIT = 0.04   # tempo-synced blends only up to 6% (folded): more stretch is audible on vocals
CUT_LIMIT = 0.08     # above 8%: echo-out
SYNC_LIMIT = BLEND_LIMIT


def bpm_gap(a: float, b: float) -> float:
    """Relative tempo gap with octave folding: min over k in {-1,0,1} of |log2(b*2^k/a)| -> 2^d - 1."""
    if not a or not b:
        return 1.0
    d = min(abs(math.log2(b * 2 ** k / a)) for k in (-1, 0, 1))
    return 2 ** d - 1


def choose(cur: dict, nxt: dict, block_change: bool = False) -> str:
    gap = bpm_gap(cur.get("b", 0), nxt.get("b", 0))
    if gap > CUT_LIMIT:
        return "echo"
    if cur.get("v", "4") != nxt.get("v", "4") or gap > BLEND_LIMIT:
        return "cut"
    return "blend"


def blend_beats(cur: dict, nxt: dict) -> int:
    """Longest blend that fits B's intro (so B's drop lands as A leaves, never mid-blend):
    32 beats only when the tempos are within 3%, else 16; 8 if the intro is short."""
    a, b = float(cur.get("b") or 120), float(nxt.get("b") or 120)
    f = 2 ** round(math.log2(b / a))
    intro = float(nxt.get("d") or 0) - float(nxt.get("g") or 0)
    for n in ((32, 16, 8) if bpm_gap(a, b) <= 0.03 else (16, 8)):
        if n * 60.0 * f / b <= intro + 0.25:
            return n
    return 8


def blend_in_point(cur: dict, nxt: dict) -> float:
    """Where B starts (its own seconds): N of A's beats before B's drop, so B's drop arrives as A is gone.
    B is synced to A, so N A-beats last N*60*f/bpm_B of B's time (f = octave factor). Falls back to B's
    first downbeat when the intro is shorter than the blend."""
    a, b = float(cur.get("b") or 120), float(nxt.get("b") or 120)
    f = 2 ** round(math.log2(b / a))
    dur_b = blend_beats(cur, nxt) * 60.0 * f / b
    return max(float(nxt.get("g") or 0.0), float(nxt["d"]) - dur_b)


def start_time(kind: str, cur: dict, beat_sec: float) -> float:
    """Second in the outgoing track where the transition job begins."""
    outro = float(cur["o"])           # = a chorus end on the bar grid (structure.py)
    if kind in ("loop", "echo"):
        return outro - 4 * beat_sec     # 4-beat roll / echo build, the next song drops exactly on the chorus end
    if kind == "cut":
        return outro - 2 * beat_sec     # half-bar echo, then the next song lands on the chorus end
    return outro                        # blend/fade: starts right as A's chorus ends


def _prep_incoming(link: MixxxLink, to: int, sec: float, sync: bool):
    g = ch(to)
    link.reset_deck(to, volume=0.0)
    link.seek(to, sec)
    time.sleep(0.1)
    if sync:
        link.set(g, "sync_enabled", 1)


def outro_fade(link: MixxxLink, from_deck: int, to_deck: int, at: float, bpm: float, beats: int = 8, sync: bool = True):
    """8-beat outro->intro blend with a bass swap halfway; incoming starts from its intro."""
    _prep_incoming(link, to_deck, 0.0, sync)
    link.arm({"type": "fade", "from": from_deck, "to": to_deck, "at": round(at, 3), "beats": beats, "bpm": bpm})


def echo_out_drop(link: MixxxLink, from_deck: int, to_deck: int, at: float, bpm: float, drop_sec: float):
    """4-beat Echo build on the outgoing deck, dry cut on beat 5, incoming slams in at Hotcue 1.
    Safe for any BPM jump (no sync, no time-stretch)."""
    _prep_incoming(link, to_deck, drop_sec, sync=False)
    link.set(ch(to_deck), "volume", 1.0)
    link.arm({"type": "echo", "from": from_deck, "to": to_deck, "at": round(at, 3), "bpm": bpm,
              "drop": round(drop_sec, 3)})


def loop_filter_drop(link: MixxxLink, from_deck: int, to_deck: int, at: float, bpm: float, drop_sec: float):
    """Quantized 1/4-beat loop roll + high-pass sweep for 1 bar, hard cut on the downbeat into Hotcue 1.
    Only for tracks within 6% BPM (incoming is synced)."""
    _prep_incoming(link, to_deck, drop_sec, sync=True)
    link.arm({"type": "loop", "from": from_deck, "to": to_deck, "at": round(at, 3), "bpm": bpm,
              "drop": round(drop_sec, 3)})


def cut_to_drop(link: MixxxLink, from_deck: int, to_deck: int, at: float, bpm: float, drop_sec: float):
    """Hard cut on the outgoing beat: incoming starts at its drop, outgoing gone within half a beat.
    The chalga DJ default for style/meter changes and 5-8% tempo gaps (no overlap, no stretching)."""
    _prep_incoming(link, to_deck, drop_sec, sync=False)
    link.set(ch(to_deck), "volume", 1.0)
    link.arm({"type": "cut", "from": from_deck, "to": to_deck, "at": round(at, 3), "bpm": bpm,
              "drop": round(drop_sec, 3)})


def blend(link: MixxxLink, from_deck: int, to_deck: int, at: float, bpm: float, in_sec: float, beats: int):
    """Phrase blend (see module doc). B is tempo-synced to A, starts at in_sec with volume 0."""
    _prep_incoming(link, to_deck, in_sec, sync=True)
    link.arm({"type": "blend", "from": from_deck, "to": to_deck, "at": round(at, 3), "beats": beats, "bpm": bpm})


def mixxx_grid_gap(link: MixxxLink, a: int, b: int) -> float:
    """Tempo gap as Mixxx's sync will see it (its own beatgrids, octave-folded). Mixxx's grid is in a
    different tempo family (3/2, 4/3) on some chalga songs; sync then shifts B by 15% (2026-11-29)."""
    import math
    try:
        fa, fb = float(link.get(ch(a), "file_bpm") or 0), float(link.get(ch(b), "file_bpm") or 0)
    except Exception:  # noqa: BLE001
        return 0.0
    if fa <= 0 or fb <= 0:
        return 0.0
    r = fb / fa
    r /= 2 ** round(math.log2(r))
    return abs(r - 1)


def arm(link: MixxxLink, kind: str, from_deck: int, to_deck: int, cur: dict, nxt: dict) -> float:
    beat = 60.0 / max(60.0, float(cur.get("b") or 120))
    if kind in ("blend", "loop") and mixxx_grid_gap(link, from_deck, to_deck) > SYNC_LIMIT:
        kind = "cut"                    # sync would wreck the tempo: hand over on A's exit instead
        print(f"! Mixxx grids {mixxx_grid_gap(link, from_deck, to_deck):.0%} apart - cut instead of synced {kind}", flush=True)
    at = start_time(kind, cur, beat)
    bpm = float(cur.get("b") or 120)
    if kind == "blend":
        blend(link, from_deck, to_deck, at, bpm, nxt.get("cue_in", blend_in_point(cur, nxt)),
              nxt.get("blend_n", blend_beats(cur, nxt)))   # cue_in/blend_n: voice-aware plan (autopilot)
    elif kind == "cut":
        cut_to_drop(link, from_deck, to_deck, at, bpm, nxt.get("land", nxt["d"]))
    elif kind == "loop":
        loop_filter_drop(link, from_deck, to_deck, at, bpm, nxt["d"])
    elif kind == "fade":
        outro_fade(link, from_deck, to_deck, at, bpm, sync=bpm_gap(bpm, nxt.get("b", 0)) <= SYNC_LIMIT
                    and mixxx_grid_gap(link, from_deck, to_deck) <= SYNC_LIMIT)
    else:
        echo_out_drop(link, from_deck, to_deck, at, bpm, nxt["d"])
    return at
