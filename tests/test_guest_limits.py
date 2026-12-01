"""Guest request limits (2026-12-01 fixes): last night's requests don't block a phone; free text obeys the replay rule."""
import asyncio
import json
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import server as S  # noqa: E402
from djcore import DEFAULT_QUEUE, read_json  # noqa: E402
from fastapi import HTTPException  # noqa: E402

tmp = Path(tempfile.mkdtemp())
S.REQUESTS, S.STATE, S.QUEUE, S.CONTROL = (tmp / "requests.json", tmp / "state.json", tmp / "queue.json",
                                           tmp / "control.json")
S.feed = lambda *a, **k: None
NAMES = ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India", "Juliet", "Kilo",
         "Lima", "Mike", "November", "Oscar", "Papa", "Quebec", "Romeo", "Sierra", "Tango"]
LIB = [{"i": i, "a": "Artist", "t": n, "b": 90.0, "m": "W", "f": f"x{i}"} for i, n in enumerate(NAMES)]
S.load_library = lambda: LIB


def no_net(q):
    raise RuntimeError("no network in tests")


S.download = no_net
IP = "192.168.0.242"
ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("  ok -", msg)


def setup(items, n_played, history=None, queue=None, auto=False):
    S.REQUESTS.write_text(json.dumps({"items": items}), encoding="utf-8")
    S.STATE.write_text(json.dumps({"n_played": n_played, "history": history or [], "epoch": time.time()}),
                       encoding="utf-8")
    S.QUEUE.write_text(json.dumps(queue or {"up_next": [], "soon": [], "cooldown": []}), encoding="utf-8")
    S.CONTROL.write_text(json.dumps({"auto_requests": auto}), encoding="utf-8")


class Req:                                  # what api_request reads from a starlette Request
    def __init__(self, body, ip=IP):
        self.body, self.client = body, types.SimpleNamespace(host=ip)

    async def json(self):
        return self.body


def guest(body, ip=IP):
    """POST /api/request -> (status code, detail)."""
    try:
        asyncio.run(S.api_request(Req(body, ip)))
        return 200, ""
    except HTTPException as e:
        return e.status_code, str(e.detail)


def old(rid, track, n0, status="queued", **kw):
    return {"id": rid, "q": "x", "name": "", "ip": IP, "ts": "17:36", "status": status, "track": track, "n0": n0, **kw}


# A. bug 1: requests left from last night (the player's play counter restarts at 0 on a new night)
setup([old("a", 5, 9)], n_played=0)
code, msg = guest({"q": "artist golf"})
check(code == 200, f"last night's request (n0 9 > tonight's count 0) doesn't block via the 3-song gap ({code} {msg})")

setup([old("a", 5, 1), old("b", 6, 3), old("c", 7, 9)], n_played=0)
code, msg = guest({"q": "artist golf"})
check(code == 200, f"last night's 'queued' songs don't count as waiting ({code} {msg})")

setup([old("a", 5, 30, t=time.time() - 13 * 3600), old("b", 6, 31, t=time.time() - 13 * 3600)], n_played=40)
code, msg = guest({"q": "artist golf"})
check(code == 200, f"requests older than 12 h don't count even when the counter is past their n0 ({code} {msg})")

setup([old("a", 5, 5), old("b", 6, 6)], n_played=40)
code, msg = guest({"q": "artist golf"})
check(code == 200, f"'queued' 30+ songs ago and in no queue lane (lost / old format, no timestamp) doesn't count ({code} {msg})")

# A2. the limits still work tonight
setup([old("a", 5, 39, t=time.time())], n_played=40, queue={"up_next": [], "soon": [{"i": 5}], "cooldown": []})
code, msg = guest({"q": "artist golf"})
check(code == 429 and "next request in 2 songs" in msg, f"a request 1 song ago still blocks ({code} {msg})")

setup([old("a", 5, 30, t=time.time()), old("b", 6, 31, t=time.time())], n_played=40,
      queue={"up_next": [], "soon": [], "cooldown": [{"i": 5}, {"i": 6}]})
code, msg = guest({"q": "artist golf"})
check(code == 429 and "2 songs waiting" in msg, f"2 songs still waiting in the queue block ({code} {msg})")

setup([], n_played=40)
code, msg = guest({"q": "artist golf"})
items = read_json(S.REQUESTS)["items"]
check(code == 200 and abs(items[-1].get("t", 0) - time.time()) < 60 and items[-1]["n0"] == 40,
      "a new request stores its time (t) and the play count (n0)")

# B. bug 2: free text that resolves to a library song obeys the 12-song replay rule
hist = list(range(10, 20)) + [6, 1]              # Golf (6) played 1 song ago, Alpha (1) is playing


def piped(q, ip=IP, guest_req=True, n0=12):
    setup([{"id": "r", "q": q, "name": "Ivan", "ip": ip, "ts": "21:00", "status": "approved", "track": None,
            "n0": n0}], n_played=n0, history=hist)
    if guest_req:
        S.pipeline("r", "soon", None, guest=True)
    else:
        S.pipeline("r", "soon", None)
    r = read_json(S.REQUESTS)["items"][0]
    q = read_json(S.QUEUE, DEFAULT_QUEUE)
    return r, [x["i"] for k in ("up_next", "soon", "cooldown") for x in q.get(k, [])]


r, inq = piped("artist golf")
check(r["status"] == "too_soon" and "try again in 11 songs" in r.get("msg", "") and 6 not in inq,
      f"guest free text for a song played 1 song ago is refused like the library path ({r['status']} {r.get('msg')})")
code, msg = guest({"i": 6})
check(code == 409 and "try again in 11 songs" in msg, f"library path says the same ({code} {msg})")
r, inq = piped("artist golf", ip="booth", guest_req=False)
check(r["status"] == "queued" and 6 in inq, "the host's own download/request (booth) is never limited")
r, inq = piped("artist golf", guest_req=False)
check(r["status"] == "queued" and 6 in inq, "a guest request the host approves/forces in the booth is not limited")
r, inq = piped("artist hotel")
check(r["status"] == "queued" and 7 in inq, "free text for a song not played recently is queued")

# B2. a refused (too_soon) request doesn't use up the phone's request slot
setup([{"id": "r", "q": "artist golf", "ip": IP, "status": "too_soon", "track": 6, "n0": 40, "t": time.time()}],
      n_played=40)
code, msg = guest({"q": "artist hotel"})
check(code == 200, f"a refused request doesn't start the 3-song wait ({code} {msg})")

print(f"\nALL {ok} CHECKS OK")
