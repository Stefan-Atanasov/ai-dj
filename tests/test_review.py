"""Tests for the 2026-11-30 review fixes in player.py - temp queue/requests files, nothing live touched."""
import json
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import player as P  # noqa: E402
from djcore import DEFAULT_QUEUE, read_json, update_json  # noqa: E402

tmp = Path(tempfile.mkdtemp())
P.QUEUE = tmp / "queue.json"
P.DATA = tmp
feed = []
P.ap.feed = lambda m, k="ai": feed.append(m)


def setq(q):
    P.QUEUE.write_text(json.dumps(q), encoding="utf-8")


class F:
    pass


def make():
    f = F()
    for name in ("pick", "restore_queue", "_discard", "_quick_pick", "_run_skip", "_too_late", "_on_air",
                 "_reconcile_requests", "refresh_lib", "_fits", "mood_pool", "_requeue_fc", "_too_recent"):
        setattr(f, name, types.MethodType(getattr(P.Player, name), f))
    f.refresh_lib = lambda: None
    f.pick_lock, f.skip_lock, f.fc_lock = threading.Lock(), threading.Lock(), threading.Lock()
    f.taken, f.forecast, f.fc_ver, f.fc_dirty = {}, [], 0, False
    f._tl = threading.local()                                   # player 11-30: per-thread AI-queue bookkeeping
    f.s = {"history": [1, 2, 3]}
    f.mood = "auto"
    f.all = {i: {"i": i, "a": "A", "t": f"song {i}", "f": "x"} for i in range(1, 40)}
    f.ready_ids = set(f.all)
    f.cur, f.nxt, f.body, f.box, f.gen = f.all[10], None, {"t": None, "end": None}, {}, 0
    f.out, f.timeline, f.cur_start = None, [], 0.0
    return f


ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("  ok -", msg)


# A. the planner runs outside the queue.json lock; only its removals are committed
f = make()
setq({"up_next": [], "soon": [{"i": 20, "at": 0}, {"i": 21, "at": 0}], "cooldown": [], "skip": [21]})


class Slow:
    def pick(self, cur, mood, q):
        time.sleep(1.0)                           # DeepSeek
        x = q["soon"].pop(0)
        return f.all[x["i"]], "request"


f.planner = Slow()
res = {}
th = threading.Thread(target=lambda: res.update(r=f.pick(f.cur, set())))
th.start()
time.sleep(0.2)
t0 = time.time()
update_json(P.QUEUE, DEFAULT_QUEUE, lambda q: q["up_next"].append({"i": 30}))   # a booth edit meanwhile
waited = time.time() - t0
th.join()
q = read_json(P.QUEUE)
check(waited < 0.3, f"booth edit not blocked by the planner ({waited:.2f}s)")
check(res["r"][0]["i"] == 20, "picked the request")
check([x["i"] for x in q["soon"]] == [21] and [x["i"] for x in q["up_next"]] == [30],
      "commit removed only the picked song, kept the booth's edit (vetoed 21 stays in the file, hidden from the planner)")

# B. _discard restores a superseded plan's request, not a live one
f = make()
setq({"up_next": [], "soon": [], "cooldown": []})
f.taken = {25: ("soon", {"i": 25, "by": "Ivan", "votes": 2}), 26: ("soon", {"i": 26})}
f._discard({"b": f.all[25]})
f.nxt = {"b": f.all[26]}
f._discard({"b": f.all[26]})
q = read_json(P.QUEUE)
check([x["i"] for x in q["soon"]] == [25] and q["soon"][0]["votes"] == 2, "superseded plan's request back with its votes")
check(26 in f.taken, "the live next song is not put back")

# C. _quick_pick: up_next head, else AI queue head, else a random ready song, never the current one
f = make()
setq({"up_next": [{"i": 10}, {"i": 31}], "soon": [], "cooldown": []})
b, why = f._quick_pick(f.cur)
check(b["i"] == 31, "emergency: DJ's up_next head (skipping the current song)")
time.sleep(0.3)
setq({"up_next": [], "soon": [], "cooldown": []})
f.forecast = [{"i": 32, "why": "AI"}]
b, why = f._quick_pick(f.cur)
check(b["i"] == 32 and not f.forecast, "emergency: AI queue head")
class _Pl:                                                 # Auto Wave block filter: allow all
    def block(self): return (None, None, None, None, lambda t: True)
f.planner = _Pl()
b, why = f._quick_pick(f.cur)
check(b["i"] not in (10, 1, 2, 3), "emergency: random ready song, not recent")

# D. _run_skip: a skip that cancelled the plan and then crashed -> normal planning restarts
f = make()
started = []
f._plan_bg = lambda *a: started.append(a)
body = {"t": f.cur, "end": None}
f.body = body


def bad_skip():
    f.gen += 1
    raise RuntimeError("boom")


bad_skip.__name__ = "skip_now"
f._run_skip(bad_skip)
time.sleep(0.2)
check(len(started) == 1, "crashed skip -> background planning restarted")
started.clear()
f._run_skip(lambda: None)
time.sleep(0.2)
check(not started, "a skip that changed nothing restarts nothing")

# E. _too_late: speakers still on the old song while cur is already the next one
f = make()


class Out:
    played = 1000


f.out = Out()
f.timeline = [{"g0": 0, "t": f.all[9]}, {"g0": 5000, "t": f.all[10]}]
check(f._too_late(), "too late while the clip into the next song is buffered")
f.timeline = [{"g0": 0, "t": f.all[9]}, {"g0": 500, "t": f.all[10]}]
check(not f._too_late(), "not too late once the next song is on air")

# F. _reconcile_requests: lost request back, played/vetoed/queued/old ones not
f = make()
setq({"up_next": [], "soon": [{"i": 33}], "cooldown": [], "skip": [34]})
(tmp / "requests.json").write_text(json.dumps({"items": [
    {"id": "a", "track": 35, "status": "queued", "n0": 10, "name": "Ivan"},    # lost -> back
    {"id": "b", "track": 35, "status": "queued", "n0": 11, "name": "Maria"},   # same song, 2nd vote
    {"id": "c", "track": 33, "status": "queued", "n0": 10},                    # still queued
    {"id": "d", "track": 34, "status": "queued", "n0": 10},                    # vetoed
    {"id": "e", "track": 36, "status": "queued", "n0": 10},                    # played since
    {"id": "f", "track": 37, "status": "queued", "n0": 100},                   # another night (count was higher)
    {"id": "g", "track": 38, "status": "failed", "n0": 10},
    {"id": "h", "track": 39, "status": "next", "n0": 12}]}), encoding="utf-8")   # played long ago (history drift)
f._reconcile_requests({"history": [39] + [1] * 60 + [5, 36, 7], "n_played": 14}, {None})
q = read_json(P.QUEUE)
soon = {x["i"]: x for x in q["soon"]}
check(set(soon) == {33, 35}, f"only the lost request comes back ({sorted(soon)})")
check(soon[35]["votes"] == 2 and soon[35]["rids"] == ["a", "b"], "with both votes")

print(f"\nALL {ok} CHECKS OK")
