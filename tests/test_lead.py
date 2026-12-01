"""Same artist not within 3 songs counts featured artists and any spelling (12-01: lead() took the first comma part
of `a` only, so 'Galin, Lidia' could follow 'Lidia', a '(feat. Lidia)' title wasn't seen, 'Малина' != 'MALINA')."""
import random
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap
from djcore import load_library

ap._brief_rules = lambda: []
lib = load_library()
by = {t["i"]: t for t in lib}


def song(a, t="x"):
    return {"a": a, "t": t}


# the lead key: any script / separator, the same key as dj_brief.lead_key (✕ learning)
import dj_brief
assert ap.lead(song("Малина, Konstantin")) == ap.lead(song("MALINA"))
assert ap.lead(song("Azis feat. Gloria")) == ap.lead(song("Азис"))
assert ap.lead(song("DJ Damyan & Azis")) == ap.lead(song("DJ Damyan"))
for t in lib:
    assert ap.lead(t) == dj_brief.lead_key(t), t["a"]

clash = ap.artist_clash
LIDIA, GALIN = song("Lidia"), song("Galin")
assert clash(song("Galin, Lidia"), [LIDIA]), "featured artist of the candidate = lead of a recent song"
assert clash(LIDIA, [song("x"), song("Galin, Lidia")]), "lead of the candidate = featured artist of a recent song"
assert clash(song("Djena, Galin"), [GALIN, song("y"), song("z")]), "duet after the featured singer's own song"
assert clash(song("Alisia", "Не ме наричай скъпа (feat. Lidia)"), [LIDIA]), "'(feat. X)' only in the title"
assert clash(song("Галин"), [song("Djena, Galin")]), "Cyrillic vs Latin spelling"
assert clash(song("Djena, Galin"), [song("Lorena, Galin")]), "the same featured singer in both"
assert not clash(song("Alisia"), [LIDIA, GALIN, song("Azis")]), "unrelated artists"
assert not clash(song("Boris Dali", "Drink & Drive"), [song("Drive")]), "'&' in a title is not an artist"
assert not clash(GALIN, []), "nothing played yet"

# wired into the planner: the songs the pick hands to score() penalise a '(feat. Lidia)' song after 'Galin, Lidia'
seen = []
_score = ap.score


def spy(t, cur, want_anchor, recent_leads, *a, **k):
    seen.append(recent_leads)
    return _score(t, cur, want_anchor, recent_leads, *a, **k)


ap.score = spy
P = ap.Planner(lib, {"history": [1, 2, 598], "wave_i": 0, "wave_left": 16})
P.no_llm = True
P.pick(by[598], "W", {"up_next": [], "soon": [], "cooldown": []})
ap.score = _score
recent = seen[-1]
random.seed(0)
hit = ap.score(by[40], None, False, recent, False)
random.seed(0)
free = ap.score(by[40], None, False, [], False)
assert free - hit >= 7.99, f"'{by[40]['t']}' right after '{by[598]['a']}' is not penalised ({free - hit:.1f})"
print("ok - artist gap")
