"""Find songs that sound botched (2026-11-30 host: "hangover song rly low bitrate ... check all files"):
  * cut   - highest frequency with real content (a bad upload / old 128k MP3 source = brick wall at 11-16 kHz;
            a good file reaches ~19-20 kHz). Measured on two 25 s windows, the higher one counts.
  * wall  - how sharp the drop at `cut` is (dB over 1 kHz): an encoder low-pass is a wall, a dark mix is a slope
  * clip  - clipped runs (>= 4 samples at full scale) per minute
  * kbps / codec from ffprobe
-> data/quality_scan.json {id: {...}}, a ranked list on stdout. Low priority, 2 worker processes.

  python quality_scan.py [--dir C:\\Music\\Chalga\\WhiteGirl] [--workers 2]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, set_priority, write_json  # noqa: E402

OUT = DATA / "quality_scan.json"
SR = 44100


def _low_prio():
    set_priority(0x4000)      # BELOW_NORMAL


def decode(f: str, start: float, dur: float) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{dur:.2f}", "-i", f, "-ac", "2",
                        "-ar", str(SR), "-f", "f32le", "-"], capture_output=True, timeout=120,
                       creationflags=0x08000000 if sys.platform == "win32" else 0)
    return np.frombuffer(r.stdout, dtype=np.float32).reshape(-1, 2)


def spectrum_cut(x: np.ndarray) -> tuple[float, float]:
    m = x.mean(axis=1)
    if len(m) < SR * 5 or np.sqrt((m ** 2).mean()) < 1e-3:
        return 0.0, 0.0
    n = 8192
    frames = np.lib.stride_tricks.sliding_window_view(m, n)[::n // 2]
    S = (np.abs(np.fft.rfft(frames * np.hanning(n), axis=1)) ** 2).mean(axis=0)
    fr = np.fft.rfftfreq(n, 1 / SR)
    db = 10 * np.log10(np.convolve(S, np.ones(9) / 9, "same") + 1e-14)
    ref = db[(fr > 2000) & (fr < 6000)].mean()
    above = fr[(db > ref - 50) & (fr > 6000) & (fr < 21500)]
    cut = float(above.max()) if len(above) else 6000.0
    lo, hi = db[np.abs(fr - (cut - 600)).argmin()], db[np.abs(fr - min(cut + 600, 21900)).argmin()]
    return cut, float(lo - hi)


def scan(t: dict) -> dict:
    f, L = t["f"], float(t.get("l") or 200)
    out = {"t": f"{t.get('a')} – {t.get('t')}", "f": f}
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=bit_rate:stream=codec_name", "-of",
                            "json", f], capture_output=True, text=True, timeout=30,
                           creationflags=0x08000000 if sys.platform == "win32" else 0)
        d = json.loads(p.stdout or "{}")
        out["kbps"] = round(int(d.get("format", {}).get("bit_rate") or 0) / 1000)
        out["codec"] = (d.get("streams") or [{}])[0].get("codec_name")
        best, clip, secs = (0.0, 0.0), 0, 0.0
        for frac in (0.3, 0.62):
            x = decode(f, max(0.0, L * frac), 25.0)
            if not len(x):
                continue
            c = spectrum_cut(x)
            if c[0] > best[0]:
                best = c
            a = (np.abs(x).max(axis=1) >= 0.995).astype(np.int8)
            runs = np.diff(np.concatenate([[0], a, [0]]))
            st, en = np.where(runs == 1)[0], np.where(runs == -1)[0]
            clip += int(((en - st) >= 4).sum())
            secs += len(x) / SR
        out.update(cut=round(best[0]), wall=round(best[1], 1), clip=round(clip / max(secs, 1) * 60, 1))
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"[:120]
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=None)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--ids", nargs="*", type=int, help="re-measure these songs only (after an upgrade)")
    args = ap.parse_args()
    lib = [t for t in load_library() if t.get("f") and Path(t["f"]).exists()]
    if args.ids:
        lib = [t for t in lib if t["i"] in args.ids]
    if args.dir:
        lib = [t for t in lib if str(Path(t["f"]).parent).lower() == str(Path(args.dir)).lower()]
    print(f"scanning {len(lib)} songs with {args.workers} workers", flush=True)
    res, t0 = {}, time.time()
    with cf.ProcessPoolExecutor(args.workers, initializer=_low_prio) as ex:
        futs = {ex.submit(scan, t): t["i"] for t in lib}
        for n, fu in enumerate(cf.as_completed(futs), 1):
            res[futs[fu]] = fu.result()
            if n % 100 == 0:
                print(f"  {n}/{len(lib)} ({time.time() - t0:.0f}s)", flush=True)
    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    old.update({str(k): v for k, v in res.items()})
    write_json(OUT, old)
    ok = [(i, r) for i, r in res.items() if "cut" in r]
    bad = sorted([(i, r) for i, r in ok if r["cut"] < 16000], key=lambda x: x[1]["cut"])
    print(f"\n{len(ok)} scanned in {time.time() - t0:.0f}s, errors {len(res) - len(ok)}")
    for lo, hi in ((0, 13000), (13000, 15000), (15000, 16000), (16000, 17500), (17500, 30000)):
        print(f"  cut {lo/1000:4.1f}-{hi/1000:4.1f} kHz: {sum(lo <= r['cut'] < hi for _, r in ok)}")
    print("\nmuffled (< 16 kHz), worst first:  cut kHz | wall dB | clips/min | kbps codec | id song")
    for i, r in bad:
        print(f"  {r['cut']/1000:5.1f} | {r['wall']:5.1f} | {r['clip']:6.1f} | {r['kbps']:4d} {r['codec']:5s} | {i} {r['t'][:60]}")
    heavy = sorted([(i, r) for i, r in ok if r["clip"] > 300], key=lambda x: -x[1]["clip"])[:15]
    print("\nheaviest clipping (> 300 runs/min):")
    for i, r in heavy:
        print(f"  {r['clip']:7.1f}/min | cut {r['cut']/1000:4.1f} | {i} {r['t'][:60]}")
    print("BAD_IDS", " ".join(str(i) for i, r in bad if r["cut"] < 15000))
    return 0


if __name__ == "__main__":
    sys.exit(main())
