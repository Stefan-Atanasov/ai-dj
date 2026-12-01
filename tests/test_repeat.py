"""No AI pick repeats a song from the last 40 plays (11-30 22:41: 'Окадар' twice in 20 min); requests are exempt."""
import sys
import types

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap
import player as P
from djcore import load_library

lib = {t["i"]: t for t in load_library()}
ids = list(lib)


class F:
    pass


f = F()
f.all = lib
f._too_recent = types.MethodType(P.Player._too_recent, f)
song = ids[0]
f.s = {"history": [song] + ids[1:ap.S_REPEAT_AFTER - 5]}          # played 35 songs ago
assert f._too_recent(lib[song], "Peak 2 · anchor · encore"), "AI pick within 40 songs must be refused"
assert f._too_recent(lib[song], "AI queue"), "AI queue item within 40 songs must be refused"
assert not f._too_recent(lib[song], "queue (request from Maria)"), "a guest request may repeat"
assert not f._too_recent(lib[song], "queue"), "the DJ's own pick may repeat"
f.s = {"history": [song] + ids[1:ap.S_REPEAT_AFTER + 5]}          # 44 songs ago: an encore is fine again
assert not f._too_recent(lib[song], "Peak 2 · encore"), "after 40 songs an encore is allowed"
print("ok - repeat guard")
