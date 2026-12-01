"""Restart resume: a request that was planned as next goes back to its queue lane after a restart."""
import sys, tempfile, json, types
from pathlib import Path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import player as P
from djcore import read_json
P.QUEUE = Path(tempfile.mkdtemp()) / "queue.json"
P.QUEUE.write_text(json.dumps({"up_next": [{"i": 5}], "soon": [], "cooldown": []}))
P.ap.feed = lambda *a, **k: print("feed:", a[0])
class F: pass
f = F(); f.all = {129: {"i": 129, "a": "Azis", "t": "Hop"}, 7: {"i": 7, "a": "X", "t": "Y"}}
f.restore_queue = types.MethodType(P.Player.restore_queue, f)
R = lambda st, rw=None: P.Player._restore_planned_request(f, st, rw)
R({"next": {"id": 7, "why": "Welcome · anchor"}, "n_played": 12})                  # AI pick: nothing
R({"next": {"id": 129, "why": "request from Ivan · due now"}, "n_played": 12}, 129)  # already resumed with it: nothing
assert [x["i"] for x in read_json(P.QUEUE, {})["up_next"]] == [5]
R({"next": {"id": 129, "why": "request from Ivan · due now"}, "n_played": 12})
q = read_json(P.QUEUE, {})["up_next"]; print([(x["i"], x.get("by")) for x in q]); assert [x["i"] for x in q] == [129, 5]
print("ALL OK")
