"""One song never plays twice in a night under two spellings or as a second copy of the same audio (12-01:
'Edin na million' / 'Един на милион', 'Vij Kakvo' / 'Виж какво'; song_key only merged exact transliterations)."""
import random
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap
from djcore import load_library, song_key

ap._brief_rules = lambda: []            # tonight's host rules don't belong in a test
lib = load_library()
by = {t["i"]: t for t in lib}

# end to end: only the twin and one weak song are left -> the planner must take the weak one, also when the twin
# is the song playing now (cur) rather than in the history
weak = next(t for t in lib if ap.mood_fits(t, "K") and t.get("p", 5) <= 4 and t["i"] not in (434, 437)
            and t.get("d") is not None and t.get("o"))
for hist, cur in (([434], None), ([], by[434])):
    for seed in range(3):
        random.seed(seed)
        Q = ap.Planner(lib, {"history": list(hist), "wave_i": 0, "wave_left": 16})
        Q.no_llm = True
        Q.exclude = {i for i in by if i not in (437, weak["i"])}
        t, why = Q.pick(cur, "K", {"up_next": [], "soon": [], "cooldown": []})
        assert t["i"] != 437, f"'{by[437]['t']}' picked right after '{by[434]['t']}' ({why})"

TWINS = [(434, 437), (755, 756), (300, 314), (601, 749), (936, 1190),   # Latin / Cyrillic, loose spelling
         (800, 1072), (19, 968)]                                       # same audio file under another title
NOT = [(97, 110), (616, 1165), (400, 402)]   # same loose title by other artists / 'Mashup' vs 'Mashup 2'
P = ap.Planner(lib, {})
for a, b in TWINS:
    print(f"{by[a]['a']} - {by[a]['t']}  =  {by[b]['a']} - {by[b]['t']}")
    assert song_key(by[b]) in P.twin_keys([a]), (a, b)
    assert song_key(by[a]) in P.twin_keys([b]), (b, a)
for a, b in NOT:
    assert song_key(by[b]) not in P.twin_keys([a]), f"not the same song: {by[a]['t']} / {by[b]['t']}"

# the player's last guard (_too_recent: AI queue, retries) also refuses the other spelling (2026-12-01)
import player  # noqa: E402


class _Stub:
    pass


st = _Stub()
st.all, st.s, st.planner = by, {"history": [434]}, P
assert player.Player._too_recent(st, by[437], "planner"), "player guard let the twin through"
assert not player.Player._too_recent(st, by[437], "request"), "requests are never refused"
assert not player.Player._too_recent(st, by[97], "planner"), "an unrelated song was refused"
print("ok - twins")
