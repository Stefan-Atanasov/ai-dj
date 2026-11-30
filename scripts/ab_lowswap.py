"""A/B test of the low-end swap (render_mix.LOWSWAP): the planner's own pick for random top-song pairs that
really overlap (blends, drum handovers; >= 2 s before the handover), rendered without and with it, plus
numbers, plus two listening files.

  python ab_lowswap.py [--n 6] [--min-p 8] [--seed 7]

Writes data/renders/ab_lowswap OLD.mp3 and ab_lowswap NEW.mp3 (transition k at the same place in both,
a 1.5 s gap between transitions) and ab_lowswap.txt (pairs + measurements). Runs at idle CPU priority.
Measurements per render (window = the transition: from A's handover-pre to B's handover + 8 s):
  low_bump  dB: peak 3 s level below 180 Hz in the window vs the median just before (two kicks = bump)
  hole      dB: the player's check() hole (3 s loudness dip vs A's level)
"""
from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library, song_key  # noqa: E402
from render_chain import TARGET, best_smooth, ready, short  # noqa: E402

OUT = rm.OUT
SR = rm.SR


def db_curve(y: np.ndarray, win: float = 0.05) -> np.ndarray:
    w = int(win * SR)
    m = len(y) // w
    return 20 * np.log10(np.sqrt((y[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1) + 1e-12))


def measure(y: np.ndarray, info: dict) -> dict:
    t0 = float(info["transition_at"])                    # handover-pre starts at lead
    t1 = t0 + float(info["pre"]) + float(info["fade"]) + 8
    full, low = db_curve(y), db_curve(rm.lowband(y))
    k = int(3 / 0.05)
    sm_full = np.convolve(full, np.ones(k) / k, mode="valid")
    sm_low = np.convolve(low, np.ones(k) / k, mode="valid")
    i0, i1 = int(t0 / 0.05), min(len(sm_low), int(t1 / 0.05))
    ref_low = float(np.median(low[max(0, i0 - int(10 / 0.05)):i0]))
    ref = float(np.median(full[: i0]))
    return {"low_bump": round(float(sm_low[i0:i1].max()) - ref_low, 1),
            "hole": round(ref - float(sm_full.min()), 1)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":     # idle priority (inherited by ffmpeg children): the party keeps playing
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--min-p", type=float, default=8)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    import random
    lib = [t for t in load_library() if t.get("b") and float(t.get("p") or 0) >= args.min_p and ready(t)
           and t.get("m") != "P"]
    rnd = random.Random(args.seed)
    gap = np.zeros((int(1.5 * SR), 2), np.float32)
    old_all, new_all, lines, used, tries = [], [], [], set(), 0
    k = 0
    while k < args.n and tries < 400:        # random top-song pairs whose planner pick really overlaps
        tries += 1
        cur, b = rnd.choice(lib), rnd.choice(lib)
        if song_key(cur) == song_key(b) or song_key(cur) in used or song_key(b) in used:
            continue
        cs = plan.candidates(cur, b, 0.0, TARGET, [])
        if not cs or cs[0]["type"] == "phrase_cut" or float(cs[0]["pre"]) < 2.0:
            continue
        c = cs[0]                             # exactly what the planner would play
        k += 1
        used |= {song_key(cur), song_key(b)}
        res = {}
        for mode in (False, True):
            rm.LOWSWAP = mode
            y, info = rm.render_plan(cur, b, c)
            res[mode] = (y, measure(y, info))
        (yo, mo), (yn, mn) = res[False], res[True]
        old_all += [yo, gap]
        new_all += [yn, gap]
        line = (f"{k}. {short(cur)} ({float(cur['b']):.0f}) -> {short(b)} ({float(b['b']):.0f}) [{c['type']}, "
                f"overlap {float(c['pre']):.1f}s before the handover]\n"
                f"   OLD low_bump {mo['low_bump']:+.1f} dB  hole {mo['hole']:.1f} dB | "
                f"NEW low_bump {mn['low_bump']:+.1f} dB  hole {mn['hole']:.1f} dB   (clip {len(yo) / SR:.0f}s, "
                f"handover at {float(info['transition_at']) + float(info['pre']):.0f}s into the clip)")
        print(line, flush=True)
        lines.append(line)
    for tag, parts in (("OLD", old_all), ("NEW", new_all)):
        wav = OUT / f"ab_lowswap {tag}.wav"
        rm.write(wav, np.concatenate(parts))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "192k",
                        str(wav.with_suffix(".mp3"))])
        wav.unlink()
    (OUT / "ab_lowswap.txt").write_text("\n".join(lines), encoding="utf-8")
    print("wrote", OUT / "ab_lowswap OLD.mp3", "and NEW.mp3", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
