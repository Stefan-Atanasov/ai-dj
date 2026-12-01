"""Retro stays out of the modern blocks (Welcome too, since 12-01), and Close never crashes the energy
(11-30 23:15: 'Dar ot sadbata')."""
import copy
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap
from djcore import load_library

lib = load_library()
by = {t["i"]: t for t in lib}
flt = {b[0]: b[4] for b in ap.BLOCKS}
size = {b[0]: b[1] for b in ap.BLOCKS}


def is_retro(t):                              # written out here, not imported: checks the rule, not the helper
    return t.get("y") in ("1980s", "1990s", "2000s") or t.get("tier") == "R" or t.get("m") == "R"


for name in ("Welcome", "Build", "Peak", "Peak 2", "Close"):
    pool = [t for t in lib if flt[name](t)]
    bad = [t["t"] for t in pool if is_retro(t)]
    print(f"{name}: {len(pool)} songs, {len(bad)} retro")
    assert not bad, f"{name} allows retro songs: {bad[:5]}"
    assert len(pool) >= 3 * size[name], f"{name}: only {len(pool)} songs for {size[name]} slots"
low = [t["t"] for t in lib if flt["Close"](t) and (ap.feats(t).get("energy") or 1.0) < ap.CLOSE_MIN_E]
assert not low, f"Close allows low-energy songs: {low[:5]}"
assert any(flt["Retro singalong"](t) for t in lib if is_retro(t)), "the retro block must still play retro"

# a whole Close block picked by the real planner (no DeepSeek), from a Close song at 0.35-0.5 energy
names = [b[0] for b in ap.BLOCKS]
start = next(t for t in lib if flt["Close"](t) and 0.35 <= (ap.feats(t).get("energy") or 0) <= 0.5)
for night in range(3):
    P = ap.Planner(lib, {"history": [start["i"]], "wave_i": names.index("Close"), "wave_left": size["Close"],
                         "since_anchor": 0, "cur_block": "Close", "n_played": 100})
    P.no_llm = True
    cur, es = start, []
    for _ in range(size["Close"] - 1):
        sim = copy.copy(P)
        t, why = sim.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})
        assert why.startswith("Close"), why
        assert not is_retro(t), f"retro song in Close: {t['t']}"
        e = ap.feats(t).get("energy")
        assert e is None or e >= ap.CLOSE_MIN_E, f"energy {e} in Close: {t['t']}"
        es.append(e)
        P.played(t, "auto")
        cur = t
    print(f"night {night + 1}, Close energies:", es)
print("ok - blocks")
