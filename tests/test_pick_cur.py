"""Planner.pick counts the current song even before _announce has called played() on it (12-01 review, verified:
the player plans C ~20 s before B is audible, so B was missing from the history: the same artist could follow
B, two fillers in a row, anchor/block counters one behind). The real state must stay untouched (_announce owns it)."""
import json
import random
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
ap._brief_rules = lambda: []
lib = [t for t in load_library() if ap.feats(t).get("energy") is not None]
azis = [t for t in lib if "Azis" in t["a"] and not t.get("foreign")]
cur = max(azis, key=lambda t: t.get("p", 0))
prev = next(t for t in lib if "Azis" not in t["a"] and t["i"] != cur["i"])

clash = anchors = 0
for seed in range(25):
    random.seed(seed)
    pl = ap.Planner(lib, {"wave_i": 2, "wave_left": 8, "history": [prev["i"]], "since_anchor": 5})
    before = json.dumps(pl.s, sort_keys=True)
    t = pl.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})[0]
    assert json.dumps(pl.s, sort_keys=True) == before, "pick changed the real state"
    clash += ap.artist_clash(t, [cur])
    anchors += t.get("p", 0) >= ap.ANCHOR_POP
assert clash == 0, f"{clash} of 25 picks repeated the current song's artist right after it"
# cur is an anthem: once it counts, the anchor slot is 3 songs away, so the next pick is not an anthem
# (old code: since_anchor 5 -> 'anthem due' -> anthem right after anthem in 25 of 25)
assert anchors <= 3, f"{anchors} of 25 picks were anthems right after an anthem"
print(f"ok: 25 picks, no artist repeat, {anchors} anthems after the anthem, state untouched")
