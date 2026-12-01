"""A restart never changes the style block or its song count (11-30 23:20: back to Close with 18 songs)."""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap

names = [b[0] for b in ap.BLOCKS]
song = {"i": 1, "p": 5}


def restart(state: dict) -> dict:
    s = dict(state)
    ap.Planner([], s)
    return s


# restart after every song of two full loops, across every block change (incl. Close -> Build)
state = {"wave_i": 0, "wave_left": ap.BLOCKS[0][1]}
P = ap.Planner([], state)
changes = 0
for n in range(2 * sum(b[1] for b in ap.BLOCKS)):
    before = P.block()[0]
    P.played(song, "auto")
    changes += P.block()[0] != before
    r = restart(P.s)
    assert (r["wave_i"], r["wave_left"]) == (P.s["wave_i"], P.s["wave_left"]), \
        f"song {n + 1} ({before} -> {P.block()[0]}): {P.s['wave_i']}/{P.s['wave_left']} became {r['wave_i']}/{r['wave_left']}"
assert changes >= 2 * len(ap.BLOCKS) - 2, changes

# BLOCKS edited since state.json was written: still follows the block that was playing
r = restart({"wave_i": names.index("Peak"), "wave_left": 3, "cur_block": "Retro singalong"})
assert names[r["wave_i"]] == "Retro singalong", r
# never more songs left than the block has
r = restart({"wave_i": names.index("Close"), "wave_left": 18, "cur_block": "Close"})
assert r["wave_left"] == dict((b[0], b[1]) for b in ap.BLOCKS)["Close"], r
print(f"ok - {n + 1} restarts, {changes} block changes, block and count always kept")
