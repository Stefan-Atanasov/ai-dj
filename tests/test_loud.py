"""Limiter correctness + level of a real render at the new target, vs the old -14 LUFS level."""
import sys
import numpy as np
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import render_mix as rm
import pyloudnorm as pyln
from djcore import load_library
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
SR = rm.SR
# 1) limiter: hot synthetic signal (kick-like bursts at 2.0 amplitude on a 0.5 music bed)
t = np.arange(SR * 3) / SR
y = (0.5 * np.sin(2 * np.pi * 220 * t))[:, None].repeat(2, 1).astype(np.float32)
for s in range(0, len(y), SR // 2):
    y[s:s + 2000] *= 4.0
o = rm.limiter(y)
print(f"limiter: in peak {np.abs(y).max():.2f} -> out peak {np.abs(o).max():.4f} (ceil {rm.PEAK_CEIL}); "
      f"untouched bed ratio {np.abs(o[SR//4:SR//4+100]).max() / np.abs(y[SR//4:SR//4+100]).max():.3f}")
quiet = (0.3 * y / 2).astype(np.float32)
print("below ceil returns input unchanged:", rm.limiter(quiet) is quiet)
assert np.abs(o).max() <= rm.PEAK_CEIL + 1e-3 and rm.limiter(quiet) is quiet   # 12-01 review: no asserts before
# 2) real songs: gain, resulting LUFS/peak, old vs new
lib = {t["i"]: t for t in load_library()}
meter = pyln.Meter(SR)
for i in (129, 1207, 1208, 1):
    tr = lib[i]
    l, pk = rm.measure_file(tr["f"])
    g = rm.song_gain(tr)
    old = 10 ** ((-14 - l) / 20)
    print(f"{tr['a'][:18]:18s} {tr['t'][:22]:22s} file {l:6.1f} LUFS peak {pk:.2f} -> gain {20*np.log10(g):+5.1f} dB "
          f"=> {l + 20*np.log10(g):6.1f} LUFS, peak {pk*g:.2f}   (old: {l + 20*np.log10(old):6.1f} LUFS)")
