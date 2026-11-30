"""A/B test of the stem-aware planner simulation (plan.BEATSIM): for random top-song pairs, the planner's
pick with the old simulation vs the new one, both rendered and MEASURED.

  python ab_beatsim.py [--n 30] [--min-p 7] [--seed 11]

Per pair (measured on the rendered audio, handover = transition_at + pre):
  hole      the player's check(): 3 s loudness dip vs A's level (dB)
  low_dip   below-180 Hz level drop in the 8 s after the handover vs the 8 s before (dB) - the lost kick
  beat_gap  seconds after the handover until the low end is back within 8 dB of its level before
Also: how well each simulation predicted the measured hole (correlation of predicted dip vs measured hole).
Writes data/renders/ab_beatsim OLD.mp3 / NEW.mp3 (only pairs where the pick changed, same order) and
ab_beatsim.txt. Idle CPU priority: safe next to the playing party.
"""
from __future__ import annotations

import argparse
import ctypes
import random
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library, song_key  # noqa: E402
from render_chain import TARGET, ready, short  # noqa: E402

SR, W = rm.SR, 0.05


def db_curve(y: np.ndarray) -> np.ndarray:
    w = int(W * SR)
    m = len(y) // w
    return 10 * np.log10((y[:m * w].astype(np.float64) ** 2).mean(axis=1).reshape(m, w).mean(axis=1) + 1e-12)


def smooth(x: np.ndarray, sec: float) -> np.ndarray:
    k = max(1, int(sec / W))
    return np.convolve(x, np.ones(k) / k, mode="same")


def measure(y: np.ndarray, info: dict) -> dict:
    h = float(info["transition_at"]) + float(info["pre"])          # handover, seconds into the clip
    full, low = db_curve(y), smooth(db_curve(rm.lowband(y)), 1.0)
    st = np.convolve(full, np.ones(int(3 / W)) / int(3 / W), mode="valid")
    ref = float(np.median(full[: int(float(info["transition_at"]) / W)]))
    i_h = int(h / W)
    ref_low = float(np.median(low[max(0, i_h - int(8 / W)):i_h]))
    after = low[i_h:i_h + int(8 / W)]
    back = next((j * W for j, v in enumerate(after) if v >= ref_low - 8), 8.0)
    return {"hole": round(ref - float(st.min()), 1), "low_dip": round(ref_low - float(after.min()), 1),
            "beat_gap": round(back, 1)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)  # idle
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--min-p", type=float, default=7)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    lib = [t for t in load_library() if t.get("b") and float(t.get("p") or 0) >= args.min_p and ready(t)
           and t.get("m") != "P" and plan.rhythm_curve(t["i"])]
    rnd = random.Random(args.seed)
    rows, old_audio, new_audio, lines = [], [], [], []
    gap = np.zeros((int(1.5 * SR), 2), np.float32)
    tries = 0
    while len(rows) < args.n and tries < 500:
        tries += 1
        a, b = rnd.choice(lib), rnd.choice(lib)
        if song_key(a) == song_key(b):
            continue
        plan.BEATSIM = False
        cs_old = plan.candidates(a, b, 0.0, TARGET, [])
        plan.BEATSIM = True
        cs_new = plan.candidates(a, b, 0.0, TARGET, [])
        if not cs_old or not cs_new:
            continue
        co, cn = cs_old[0], cs_new[0]
        same = (co["type"], co["exit"]["h"], co["entry"]["at"]) == (cn["type"], cn["exit"]["h"], cn["entry"]["at"])
        # the old pick's prediction under the new model (for the prediction-accuracy comparison)
        co_new = next((c for c in cs_new if (c["type"], c["exit"]["h"], c["entry"]["at"]) ==
                       (co["type"], co["exit"]["h"], co["entry"]["at"])), None)
        yo, io = rm.render_plan(a, b, co)
        mo = measure(yo, io)
        if same:
            mn = mo
        else:
            yn, inf = rm.render_plan(a, b, cn)
            mn = measure(yn, inf)
            old_audio += [yo, gap]
            new_audio += [yn, gap]
        rows.append({"same": same, "old": mo, "new": mn, "pred_old": co["dip_db"],
                     "pred_new": co_new["dip_db"] if co_new else None, "gap_pred": co_new["beat_gap_s"] if co_new else None})
        line = (f"{len(rows):2d}. {short(a)} -> {short(b)}\n"
                f"    OLD {co['type']:16s} hole {mo['hole']:4.1f}  low_dip {mo['low_dip']:4.1f}  beat_gap {mo['beat_gap']:3.1f}s"
                f"  (predicted dip old {co['dip_db']}, new {co_new['dip_db'] if co_new else '?'}; gap {co_new['beat_gap_s'] if co_new else '?'}s)\n"
                + ("    NEW = same pick" if same else
                   f"    NEW {cn['type']:16s} hole {mn['hole']:4.1f}  low_dip {mn['low_dip']:4.1f}  beat_gap {mn['beat_gap']:3.1f}s"
                   f"   <- listening pair {len(old_audio) // 2}"))
        print(line, flush=True)
        lines.append(line)

    def stat(key, side):
        v = np.array([r[side][key] for r in rows])
        return f"median {np.median(v):.1f}, worst {v.max():.1f}, >=6: {int((v >= 6).sum())}/{len(v)}"
    summary = [f"\n{len(rows)} pairs, picks changed in {sum(not r['same'] for r in rows)}",
               *(f"{k:9s} OLD {stat(k, 'old')}   NEW {stat(k, 'new')}" for k in ("hole", "low_dip", "beat_gap"))]
    pr = [r for r in rows if r["pred_new"] is not None]
    if len(pr) >= 5:
        meas = np.array([r["old"]["hole"] for r in pr])
        for name, key in (("old sim", "pred_old"), ("new sim", "pred_new")):
            pred = np.array([r[key] for r in pr], float)
            cc = float(np.corrcoef(pred, meas)[0, 1]) if pred.std() > 0 else float("nan")
            summary.append(f"{name}: predicted dip vs measured hole r = {cc:.2f}, mean error {np.mean(meas - pred):+.1f} dB")
        gp = np.array([r["gap_pred"] for r in pr], float)
        gm = np.array([r["old"]["beat_gap"] for r in pr])
        if gp.std() > 0:
            summary.append(f"beat gap: predicted vs measured r = {float(np.corrcoef(gp, gm)[0, 1]):.2f}")
    print("\n".join(summary), flush=True)
    lines += summary
    for tag, parts in (("OLD", old_audio), ("NEW", new_audio)):
        if parts:
            wav = rm.OUT / f"ab_beatsim {tag}.wav"
            rm.write(wav, np.concatenate(parts))
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "192k",
                            str(wav.with_suffix(".mp3"))])
            wav.unlink()
    (rm.OUT / "ab_beatsim.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
