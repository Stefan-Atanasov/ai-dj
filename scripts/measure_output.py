"""Record what an output device plays (WASAPI loopback) and report how loud and clean it is.

  python measure_output.py jbl 180          # record 3 min from the output whose name contains "jbl"
  python measure_output.py usb-c 60 --wav C:\\AI-DJ\\data\\test.wav

Reports: integrated loudness (LUFS; Spotify plays at about -14, club masters at -8 to -6), sample peak,
clipped samples, loudness every 10 s (to spot dips or jumps at transitions) and silent gaps (dead air).
"""
from __future__ import annotations

import argparse
import sys
import warnings

import numpy as np
import pyloudnorm as pyln
import soundcard as sc

RATE = 48000


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("device", help="part of the output device name")
    ap.add_argument("seconds", type=float)
    ap.add_argument("--wav", default=None)
    a = ap.parse_args()

    spk = [s for s in sc.all_speakers() if a.device.lower() in s.name.lower()]
    if not spk:
        print("no output matches; outputs:", [s.name for s in sc.all_speakers()])
        return 1
    mic = sc.get_microphone(spk[0].id, include_loopback=True)
    print(f"recording {a.seconds:.0f}s from {spk[0].name} ...", flush=True)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # soundcard warns about discontinuities on silence
        with mic.recorder(samplerate=RATE, channels=2, blocksize=4800) as r:
            chunks = [r.record(numframes=RATE) for _ in range(int(a.seconds))]
    x = np.concatenate(chunks).astype(np.float64)
    if a.wav:
        import wave
        with wave.open(a.wav, "wb") as w:
            w.setnchannels(2); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())

    meter = pyln.Meter(RATE)
    peak = float(np.max(np.abs(x))) or 1e-9
    clipped = int(np.sum(np.abs(x) >= 0.999))
    lufs = meter.integrated_loudness(x) if peak > 1e-4 else float("-inf")
    print(f"integrated loudness: {lufs:6.1f} LUFS   sample peak: {20 * np.log10(peak):5.1f} dBFS   "
          f"clipped samples: {clipped}")

    print("loudness per 10 s (LUFS):", end=" ")
    for i in range(0, len(x) - RATE * 3, RATE * 10):
        seg = x[i:i + RATE * 10]
        v = meter.integrated_loudness(seg) if np.max(np.abs(seg)) > 1e-4 else float("-inf")
        print(f"{v:.0f}" if np.isfinite(v) else "silent", end=" ")
    print()

    # dead air: 0.1 s windows below -50 dBFS RMS, report runs >= 0.5 s
    w = RATE // 10
    rms = np.sqrt(np.mean(x[: len(x) // w * w].reshape(-1, w, 2) ** 2, axis=(1, 2)))
    quiet = 20 * np.log10(rms + 1e-12) < -50
    gaps, start = [], None
    for i, q in enumerate(np.append(quiet, False)):
        if q and start is None:
            start = i
        elif not q and start is not None:
            if i - start >= 5:
                gaps.append((start / 10, (i - start) / 10))
            start = None
    print("silent gaps:", ", ".join(f"at {t:.0f}s for {d:.1f}s" for t, d in gaps) or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
