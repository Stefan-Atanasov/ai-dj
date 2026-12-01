"""StreamLimiter in 0.5 s chunks == whole-signal limiter() (no edge artefacts), on a real loud song."""
import sys
import numpy as np
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import render_mix as rm
from djcore import load_library
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
lib = {t["i"]: t for t in load_library()}
for i in (129, 1208, 1):
    t = lib[i]
    g = rm.song_gain(t)
    y = rm.decode(t["f"], 40, 30) * g
    whole = rm.limiter(y)
    lim, out, ch = rm.StreamLimiter(), [], rm.SR // 2
    for s in range(0, len(y), ch):
        out.append(lim.process(y[s:s + ch], y[s + ch:s + ch + 2 * lim.L]))
    st = np.concatenate(out)
    gr = 20 * np.log10(np.maximum(np.abs(st).max(1), 1e-9) / np.maximum(np.abs(y).max(1), 1e-9))
    print(f"{t['a'][:15]:15s} gain {20*np.log10(g):+5.1f} dB  stream vs whole max diff {np.abs(st - whole).max():.2e}  "
          f"out peak {np.abs(st).max():.3f}  limited {100*np.mean(gr < -0.1):.1f}% of samples, max GR {-gr.min():.1f} dB")
    assert np.abs(st - whole).max() < 1e-3 and np.abs(st).max() <= 1.0, "stream limiter differs from the whole-signal one"
