"""player.check catches a SHORT dropout inside the transition (12-01 host: "st05on has silence"): 0.7 s at -40 dB
in -15 dB music passed as 'hole 4.6 dB' (3 s average) and above the absolute -45 dB silence line. The same clip
without the gap, and a gap outside the transition, still pass."""
import sys

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import player  # noqa: E402

SR = player.SR
rng = np.random.default_rng(7)


def clip(gap_at=None, gap_len=0.7, gap_db=-40.0):
    n = int(50 * SR)
    y = np.clip(rng.normal(size=(n, 2)) * 10 ** (-15 / 20), -0.9, 0.9).astype(np.float32)   # no "clipping" fail
    if gap_at is not None:
        a, b = int(gap_at * SR), int((gap_at + gap_len) * SR)
        y[a:b] *= 10 ** ((gap_db + 15) / 20)
    return y


info = {"transition_at": 20.0, "pre": 2.4, "fade": 5.6}
ok, why = player.check(clip(), info, {})
assert ok, why
ok, why = player.check(clip(19.0), info, {})
assert not ok and "dropout" in why, why
ok, why = player.check(clip(19.0, gap_len=0.15), info, {})       # a 0.15 s break (a stop-time hit) is fine
assert ok, why
ok, why = player.check(clip(42.0), info, {})                      # B's own break 14 s after the transition
assert ok, why
print("ok:", player.check(clip(19.0), info, {})[1])
