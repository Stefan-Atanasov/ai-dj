import sys, tempfile, json, types
from pathlib import Path
sys.path.insert(0, r"C:\AI-DJ\scripts")
import player as P
from djcore import update_json, read_json, DEFAULT_QUEUE
P.QUEUE = Path(tempfile.mkdtemp()) / "queue.json"
P.QUEUE.write_text(json.dumps({"up_next": [], "soon": [{"i": 129, "by": "Ivan", "at": 3, "votes": 2, "rids": ["r1"]},
                                                       {"i": 1207, "by": "Maria", "at": 4, "votes": 1, "rids": ["r2"]}], "cooldown": []}))
class F: pass
f = F(); f.taken = {}
f.restore_queue = types.MethodType(P.Player.restore_queue, f)
def take(i):
    update_json(P.QUEUE, DEFAULT_QUEUE, lambda q: q.__setitem__("soon", [y for y in q["soon"] if y["i"] != i]))
# case 1: both requests tried, 1207 rejected, 129 used
def inner(cur, start, nb, target, earliest, prefer, exclude):
    take(1207); exclude.add(1207); take(129); exclude.add(129)
    return {"b": {"i": 129}}
f._plan_next = inner
nx = P.Player.plan_next(f, {}, 0, 0)
q = read_json(P.QUEUE, {})
print("case1 soon:", [(x["i"], x["rids"]) for x in q["soon"]], "taken:", list(f.taken))
assert [x["i"] for x in q["soon"]] == [1207] and 129 in f.taken
# case 2: everything fails -> 1207 restored again (no duplicate)
def inner2(*a):
    take(1207); a[-1].add(1207); return None
f._plan_next = inner2
P.Player.plan_next(f, {}, 0, 0)
q = read_json(P.QUEUE, {}); print("case2 soon:", [x["i"] for x in q["soon"]]); assert [x["i"] for x in q["soon"]] == [1207]
# case 3: skip replaced the announced request 129 -> restored from taken with its votes
f.restore_queue([f.taken.pop(129)])
q = read_json(P.QUEUE, {}); print("case3 soon:", [(x["i"], x["votes"]) for x in q["soon"]]); assert [x["i"] for x in q["soon"]] == [129, 1207]
print("ALL OK")
