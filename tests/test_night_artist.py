"""House rule "no artist (lead or featured) of the last 3 tracks" is a filter in Planner.pick (12-01 simulated night:
as a -8 penalty it lost to anthem/style bonuses, e.g. Galin & Azis -> Azis 3 songs later). 45 auto picks from a
fresh night, no LLM."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
ap._brief_rules = lambda: []
lib = [t for t in load_library() if ap.feats(t).get("energy") is not None]
bad = []
for seed in (1, 3):
    random.seed(seed)
    pl = ap.Planner(lib, {})
    seq, cur = [], None
    for _ in range(45):
        t = pl.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})[0]
        pl.played(t, "auto")
        if ap.artist_clash(t, seq[-3:]):
            bad.append(ap.label(t))
        seq.append(t)
        cur = t
assert not bad, f"artist of the last 3 songs again: {bad}"
print("ok: 90 picks, no artist of the last 3 songs again")
