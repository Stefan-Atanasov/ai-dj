"""Root cause of 11-30 22:41 ('Окадар' 8 songs after it played, though ✕'d): excluded songs were faked into the
history, which padded the 40-song encore gap and let the encore rule pick them (replayed with the real 11-30 state:
old way 'Окадар [ENCORE]' 7x in 9 retries, new way never). Here: a synthetic night, the new way (Planner.exclude)
must never pick an excluded / recent song or the same song twice in one retry loop."""
import copy
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap
from djcore import load_library

lib = load_library()
by = {t["i"]: t for t in lib}
ids = [t["i"] for t in lib if t.get("m") != "P" and t.get("d") is not None and t.get("o")]
anthem = 260 if 260 in by else next(i for i in ids if by[i].get("tier") == "S")
others = [i for i in ids if i != anthem and by[i].get("tier") != "S"]
hist = others[:124] + [anthem] + others[124:131]                  # the anthem played 7 songs ago
skip = [anthem] + others[200:252]                                  # the DJ's ✕ list: 53 songs, incl. the anthem
names = [b[0] for b in ap.BLOCKS]
st = {"history": hist, "wave_i": names.index("Peak 2"), "wave_left": 2, "since_anchor": 5, "cur_block": "Peak 2"}
P = ap.Planner(lib, st)
cur = by[others[131]]
recent = {ap.song_key(by[i]) for i in hist[-ap.S_REPEAT_AFTER:]}


def run(old: bool) -> list[int]:
    exclude, got = set(skip), []
    for _ in range(9):                                             # player._plan_next: 9 attempts
        sim = copy.copy(P)
        if old:
            sim.s = dict(P.s, history=hist + [i for i in exclude if i not in hist])
        else:
            sim.s = dict(P.s, history=list(hist))
            sim.exclude = set(exclude)
        sim.no_llm = True
        t, _ = sim.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})
        got.append(t["i"])
        exclude.add(t["i"])
    return got


bad_old = sum(1 for _ in range(3) for i in run(True) if i in skip or ap.song_key(by[i]) in recent)
new = [i for _ in range(3) for i in run(False)]
bad_new = [i for i in new if i in skip or ap.song_key(by[i]) in recent]
print(f"old way: {bad_old} excluded/recent picks (the bug) | new way: {len(bad_new)} of {len(new)}")
assert not bad_new, f"new way picked excluded or recent songs: {bad_new}"
assert len(set(new[:9])) == 9, "a retry loop must never pick the same song twice"
print("ok - excluded songs never come back, repeat gaps count real plays only")
