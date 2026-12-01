"""Manual booth moods follow their auto block's rules (12-01 review, verified): before, 'Heavy_Kyuchek' etc. were in
no table, so manual K aimed at energy 0.5-0.7. Now K aims at the Kyuchek run's range and L keeps Close's rules.
Simulated picks (no DeepSeek, no live files)."""
import random
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
ap._brief_rules = lambda: []
assert ap.MOOD_BLOCK[ap.BUCKETS["K"]] == "Kyuchek run" and ap.MOOD_BLOCK[ap.BUCKETS["L"]] == "Close"
assert ap.play_target({"p": 5}, ap.BUCKETS["R"]) <= 145          # retro megamix lengths in manual R too

lib = [t for t in load_library() if ap.feats(t).get("energy") is not None]


def night(mood, n=30, seed=3):
    random.seed(seed)
    pl = ap.Planner(lib, {"wave_i": 0, "wave_left": ap.BLOCKS[0][1]})
    cur, es = None, []
    for _ in range(n):
        t = pl.pick(cur, mood, {"up_next": [], "soon": [], "cooldown": []})[0]
        es.append(ap.feats(t)["energy"])
        pl.played(t, mood)
        cur = t
    return sum(es) / len(es)


k = night("K")
assert k >= 0.7, f"manual K mean energy {k:.2f}"
print(f"ok: manual K mean energy {k:.2f}")
