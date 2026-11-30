"""Beat level per song: drums + bass stems -> data/rhythm.json {id: [dB every 0.5 s]}.

Why (2026-11-30 A/B of the low-end swap): the dips in our transitions are not two kicks overlapping, they are
NO kick: a drum handover cuts A's drums + bass on the handover bar, and when B enters on an intro without
drums the floor has no beat until B's drums start (renders measured 3-8 dB holes, low end -3..-7 dB).
plan.simulate only had the full-mix loudness curve, so it could not see this. Same measure as
analysis["loud"] (RMS dB of the mono signal per 0.5 s, file scale), so the two curves can be combined.

  python rhythm_curves.py            # incremental, idle priority, 3 threads
  python rhythm_curves.py --check 5  # also rebuild 'loud' from all 4 stems for 5 songs: scale sanity check
"""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, read_json, write_json  # noqa: E402

OUT = DATA / "rhythm.json"
SR = 22050
HOP = SR // 2


def decode(path: Path) -> np.ndarray:
    # mono = (L+R)/2 exactly like analyze_song's mix.mean(axis=1); ffmpeg's own -ac 1 downmix is +3 dB
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-af", "pan=mono|c0=0.5*c0+0.5*c1",
                          "-f", "f32le", "-ar", str(SR), "-"], capture_output=True, timeout=120).stdout
    return np.frombuffer(raw, np.float32)


def curve(y: np.ndarray) -> list[float]:
    m = len(y) // HOP
    if m == 0:
        return []
    p = (y[:m * HOP].astype(np.float64) ** 2).reshape(m, HOP).mean(axis=1)
    return [round(float(v), 1) for v in 10 * np.log10(p + 1e-18)]


def stem_sum(i: str, names: tuple[str, ...]) -> np.ndarray:
    parts = [decode(DATA / "stems" / i / f"{k}.opus") for k in names]
    n = min(len(p) for p in parts)
    return sum(p[:n] for p in parts)


def one(i: str):
    try:
        return i, curve(stem_sum(i, ("drums", "bass")))
    except Exception as e:  # noqa: BLE001
        return i, f"{type(e).__name__}: {e}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)  # idle
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", type=int, default=0)
    ap.add_argument("--threads", type=int, default=3)
    args = ap.parse_args()

    ids = sorted((d.name for d in (DATA / "stems").iterdir()
                  if d.is_dir() and d.name.isdigit() and (d / "drums.opus").exists() and (d / "bass.opus").exists()),
                 key=int)
    if args.check:
        for i in ids[:: max(1, len(ids) // args.check)][: args.check]:
            an = read_json(DATA / "analysis" / f"{i}.json", {}) or {}
            full = curve(stem_sum(i, ("vocals", "drums", "bass", "other")))
            ref = an.get("loud") or []
            n = min(len(full), len(ref))
            d = np.array(full[:n]) - np.array(ref[:n])
            loud = np.array(ref[:n]) > -40
            print(f"  {i}: stems vs analysis 'loud': median diff {np.median(d[loud]):+.2f} dB, "
                  f"90% within {np.percentile(np.abs(d[loud]), 90):.2f} dB ({n} points)", flush=True)
    have = read_json(OUT, {}) or {}
    todo = [i for i in ids if i not in have]
    print(f"{len(ids)} songs with stems, {len(todo)} to do", flush=True)
    done = 0
    with ThreadPoolExecutor(args.threads) as ex:
        for i, res in ex.map(one, todo):
            done += 1
            if isinstance(res, str):
                print(f"  ! {i}: {res}", flush=True)
            else:
                have[i] = res
            if done % 100 == 0 or done == len(todo):
                write_json(OUT, have, compact=True)
                print(f"  {done}/{len(todo)}", flush=True)
    write_json(OUT, have, compact=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
