"""plan.CROWD (2026-12-01, host: Hajde -> V tvoite ochi 'had applause a bit and kinda meh'): a transition that leaves
A right after its applause break (Hajde 2:36-2:43) or enters B on applause costs CROWD_PEN and says so; with the
switch off the candidates are exactly as before (no 'applause' key, same scores). The crowd map is set here, so the
test doesn't depend on data/crowd_map.json."""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import plan  # noqa: E402
from djcore import load_library  # noqa: E402

by = {t["i"]: t for t in load_library()}
a, b = by[960], by[534]                     # Tea Tairovic - Hajde -> Galena, Desi Slava - V tvoite ochi
START = 44.0                                # Hajde's body start in the 12-01 test chain

plan.CROWD = False
off = plan.candidates(a, b, START, 165.0, ["intro_under_line"])
assert off and not any("applause" in c for c in off), "switch off must not change the candidates"

plan.CROWD = True
plan._CROWD = {"960": {"segs": [[156.0, 163.5, 0.48]]}}
on = plan.candidates(a, b, START, 165.0, ["intro_under_line"])
key = lambda c: (c["type"], c["exit"]["h"], c["entry"]["at"])  # noqa: E731
s_off = {key(c): c["score"] for c in off}
hit = [c for c in on if c.get("applause") == "A"]
assert hit, "the exit right after Hajde's applause (h 161.75) was not flagged"
for c in on:
    h = c["exit"]["h"]
    near = 156.0 < h + 1.0 and h - plan.CROWD_A_BEFORE < 163.5
    assert (c.get("applause") == "A") == near, (h, c.get("applause"))
    if key(c) in s_off:
        want = s_off[key(c)] - (plan.CROWD_PEN if c.get("applause") else 0.0)
        assert abs(c["score"] - want) < 0.011, (key(c), c["score"], want)
    assert ("applause in A" in plan.describe(c)) == bool(c.get("applause"))
print("top with CROWD on:", plan.describe(on[0]))

# B side: applause right where B enters
plan._CROWD = {"534": {"segs": [[0.0, 6.0, 0.5]]}}
onb = plan.candidates(a, b, START, 165.0, ["intro_under_line"])
assert any(c.get("applause") == "B" for c in onb if c["entry"]["at"] < 10), "applause at B's entry not flagged"
plan._CROWD, plan.CROWD = None, False
print("ok - crowd")
