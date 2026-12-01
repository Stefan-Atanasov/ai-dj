"""A slow guest request parked in "cooldown" during a peak plays as a breather after COOLDOWN_MAX_AGE songs (12-01
review, verified: it waited for the next Warmup/Close block, ~74 songs). Not before, and never right after a slow song."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
ap._brief_rules = lambda: []
lib = [t for t in load_library() if ap.feats(t).get("energy") is not None]
slow = next(t for t in lib if t["m"] == "L" and not t.get("foreign"))
club = [t for t in lib if t["m"] == "C" and not t.get("foreign")]
cur = club[0]


def pick(n_played: int, at: int, prev_slow: bool = False):
    hist = [club[1]["i"], (slow if prev_slow else club[2])["i"]]
    pl = ap.Planner(lib, {"wave_i": 2, "wave_left": 8, "history": hist, "n_played": n_played, "since_anchor": 1})
    q = {"up_next": [], "soon": [], "cooldown": [{"i": slow["i"], "at": at, "by": "guest"}]}
    if prev_slow:
        q["cooldown"][0]["i"] = next(t for t in lib if t["m"] == "L" and t["i"] != slow["i"])["i"]
    t, why = pl.pick(cur, "auto", q)
    return t, why, q


t, why, q = pick(30, 30 - ap.COOLDOWN_MAX_AGE)
assert t["i"] == slow["i"] and "breather" in why and not q["cooldown"], (ap.label(t), why)
t, why, q = pick(30, 25)
assert t["i"] != slow["i"] and q["cooldown"], "played before its time"
t, why, q = pick(30, 0, prev_slow=True)
assert "breather" not in why, "a slow request right after a slow song"
print(f"ok: due after {ap.COOLDOWN_MAX_AGE} songs, not earlier, not after a slow song")
