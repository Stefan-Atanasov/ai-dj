"""No fitting anthem left (12-01 review: 28 club anthems for ~29 slots a night): the anchor slot takes one of the
biggest remaining hits (p >= HIT_POP) and that resets the anchor count, so the 3x popularity weight doesn't stay on."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
ap._brief_rules = lambda: []
lib = [t for t in load_library() if ap.feats(t).get("energy") is not None and t.get("p", 0) < ap.ANCHOR_POP]
hits = 0
for seed in range(10):
    random.seed(seed)
    pl = ap.Planner(lib, {"wave_i": 2, "wave_left": 10, "history": [], "since_anchor": 5})
    cur = next(t for t in lib if t["m"] == "C" and 0.7 < ap.feats(t)["energy"] < 0.9)
    pl.played(cur, "auto")
    pl.s["since_anchor"] = 5
    t = pl.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})[0]
    hits += t.get("p", 0) >= ap.HIT_POP
    pl.played(t, "auto")
    if t.get("p", 0) >= ap.HIT_POP:
        assert pl.s["since_anchor"] == 0, "the stand-in must reset the anchor count"
assert hits >= 9, f"only {hits}/10 anchor slots got a big hit"
print(f"ok: {hits}/10 anchor slots without anthems got a big hit, count reset")
