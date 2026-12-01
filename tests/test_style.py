"""autopilot.STYLE (2026-12-01, host: test pairs that jumped style mid-block were 'songs kinda unmatching'):
style_bonus is 0 with the switch off, 0 for a song without a fingerprint, positive for a song that sounds like the
current one, negative for one that doesn't, and capped. stylesim reads a fake data file here (not the live
data/style_emb.npz) and closes it at once, so scan_style.py can replace the file while the player runs."""
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
import stylesim  # noqa: E402

rng = np.random.default_rng(5)
base = rng.normal(size=(3, 768))                      # 3 "styles"
ids, emb = [], []
for k in range(90):
    ids.append(1000 + k)
    emb.append(base[k % 3] * 3 + rng.normal(size=768))   # songs 1000, 1003, 1006... share a style
tmp = Path(tempfile.mkdtemp()) / "style_emb.npz"
with open(tmp, "wb") as fh:
    np.savez_compressed(fh, ids=np.array(ids, np.int32), emb=np.array(emb, np.float16))
stylesim.EMB = tmp
stylesim._S["checked"] = 0.0

same, other = stylesim.z(1000, 1003), stylesim.z(1000, 1001)
assert same is not None and other is not None
assert same > 1.0 and other < -0.5, (same, other)   # 1 in 3 random pairs share a style here
assert stylesim.z(1000, 5) is None and not stylesim.known(5)

A, B, C, NEW = {"i": 1000}, {"i": 1003}, {"i": 1001}, {"i": 5}
ap.STYLE = False
assert ap.style_bonus(A, B) == 0.0 and ap.style_bonus(A, C) == 0.0, "switch off: no bonus"
ap.STYLE = True
assert ap.style_bonus(A, B) > 0 > ap.style_bonus(A, C)
assert abs(ap.style_bonus(A, B)) <= ap.STYLE_W * ap.STYLE_CAP + 1e-9
assert ap.style_bonus(A, NEW) == 0.0 and ap.style_bonus(None, B) == 0.0
ap.STYLE = False

# the file is not held open: it can be replaced (scan_style.py's save) while a planner has it loaded
tmp.with_suffix(".x.npz").write_bytes(tmp.read_bytes())
os.replace(tmp.with_suffix(".x.npz"), tmp)
print(f"ok: same-style z {same:+.2f}, other-style z {other:+.2f}, bonus {ap.STYLE_W * ap.STYLE_CAP:.1f} max")
