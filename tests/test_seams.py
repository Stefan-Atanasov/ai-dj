"""No dropouts at the joins inside a rendered clip (12-01 review, verified): the tempo glide back was 4 Rubber Band
pieces + the rest joined with raw np.concatenate, and every piece starts with a ~15 ms fade-in. Old renders:
Gleday -> Centrofuga -32 dB at a glide seam, Kazhi Chestno -> Прощавам ти -70 dB where the mix hands over to B.
Now render_mix.seamless crossfades every join. Real render (stems + song files of 358/980 and 130/411)."""
import sys

import numpy as np
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from scipy.ndimage import median_filter

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library  # noqa: E402

lib = {t["i"]: t for t in load_library()}
SR = rm.SR


def deepest_dip(y, s0, secs=35):
    m = y.mean(axis=1)[s0 - SR // 10: s0 + secs * SR]
    w, hop = SR // 200, SR // 800
    n = (len(m) - w) // hop
    idx = np.arange(n)[:, None] * hop + np.arange(w)[None, :]
    db = 10 * np.log10((m[idx] ** 2).mean(axis=1) + 1e-12)
    return float((db - median_filter(db, size=97)).min())


for ai, bi in [(358, 980), (130, 411)]:
    a, b = lib[ai], lib[bi]
    c = plan.candidates(a, b, 0.0, 200, [], "Peak")[0]
    y, info = rm.render_plan(a, b, c)
    s0 = int(round((info["transition_at"] + info["pre"] + info["fade"]) * SR))
    d = deepest_dip(y, s0)
    assert d > -27, f"{a['t']} -> {b['t']}: a {d:.1f} dB dip after the mix (seam dropout)"
    print(f"ok: {a['t'][:16]} -> {b['t'][:16]} deepest 5 ms dip {d:.1f} dB")
