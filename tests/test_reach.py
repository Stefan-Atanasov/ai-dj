"""plan.REACH (AIDJ_REACH / data/reach_on): off = identical candidates; on = no candidate leaves B without a usable exit."""
import functools
import importlib.util
import json
import math
import random
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import player as P  # noqa: E402
import plan  # noqa: E402
import transitions as tx  # noqa: E402
from djcore import DATA  # noqa: E402

tmp = Path(tempfile.mkdtemp())
shutil.copy(P.QUEUE, tmp / "queue.json")
P.QUEUE = tmp / "queue.json"                     # never the live queue
P.ap.feed = lambda *a, **k: None

# 0) the switch is off unless someone turned it on; the constants mirror the player
if not (DATA / "reach_on").exists() and __import__("os").environ.get("AIDJ_REACH", "0") != "1":
    assert plan.REACH is False, "REACH must default to off"
assert (plan.REACH_LEAD, plan.REACH_TAIL) == (P.LEAD, P.TAIL), "plan.REACH_LEAD/TAIL != player.LEAD/TAIL"
assert plan.REACH_MIN_PLAY == max(25.0, P.AHEAD_S + 6) and P.XF == int(0.02 * P.SR)
print(f"switch default off, constants = player (LEAD {P.LEAD}, TAIL {P.TAIL}); TX2 {plan.TX2}")

# per-song caches (pure: same inputs, same output) keep the test at a few seconds
_lines = {}
plan.load_analysis = functools.lru_cache(maxsize=None)(plan.load_analysis)
plan.downbeats = functools.lru_cache(maxsize=None)(plan.downbeats)
plan.replay = functools.lru_cache(maxsize=None)(plan.replay)
_lo = plan.lines_of
plan.lines_of = lambda an: _lines[an["id"]] if an["id"] in _lines else _lines.setdefault(an["id"], _lo(an))

lib = [t for t in P.load_library() if P.ready(t)]
by_t = {(t.get("a"), t.get("t")): t for t in lib}
voy = next((t for t in lib if t.get("t") == "Voayor" and "Diona" in t.get("a", "")), None)
chipi = next((t for t in lib if t.get("t") == "Chipi Chipi" and t.get("a") == "Fiki"), None)
assert voy and chipi, "test songs (Voayor, Chipi Chipi) not ready"
rnd = random.Random(7)
pairs = [(voy, chipi, 0.0, 165.0, [])]
while len(pairs) < 14:
    a, b = rnd.sample(lib, 2)
    if tx.bpm_gap(float(a["b"]), float(b["b"])) <= 0.06 and a.get("v", "4") == b.get("v", "4"):
        pairs.append((a, b, 0.0, rnd.choice([115.0, 160.0, 205.0]), rnd.choice([[], ["intro_under_line"] * 2])))


def run(on):
    plan.REACH = on
    return [plan.candidates(a, b, s, tg, lt, "Peak") for a, b, s, tg, lt in pairs]


def brute(b, start):
    """Independent of reach_limit: B's own plan from this body start (exits at that start, the player's rules)."""
    s = math.ceil(start)
    an = plan.load_analysis(b["i"])
    return float(b["l"]) - s >= plan.REACH_HURRY and \
        any(e["h"] - P.LEAD >= s + max(25.0, P.AHEAD_S + 6) for e in plan.exits(b, an, s, 0.0))


# 1) off: no new keys, and identical to the pre-blend-map baseline when it is still around
off = run(False)
assert not any("reach" in c or "b_body" in c for cs in off for c in cs)
base = DATA / "plan.py.bak-blend"
if base.exists():
    spec = importlib.util.spec_from_file_location("plan_base_t", shutil.copy(base, tmp / "plan_base_t.py"))
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    for f in ("load_analysis", "downbeats", "replay", "lines_of"):
        setattr(old, f, getattr(plan, f))
    old.TX2 = plan.TX2
    same = sum(json.dumps(old.candidates(a, b, s, tg, lt, "Peak")) == json.dumps(c)
               for (a, b, s, tg, lt), c in zip(pairs, off))
    print(f"off == data/plan.py.bak-blend: {same}/{len(pairs)} pairs")
    assert same == len(pairs)
else:
    print("data/plan.py.bak-blend gone: baseline comparison skipped")

# 2) on: every returned candidate leaves B a usable exit (checked by brute force) whenever one exists,
#    and nothing changes for pairs where nothing had to go
on = run(True)
dropped = 0
for (a, b, *_), c_off, c_on in zip(pairs, off, on):
    bar_a = plan.bar_grid(a)[1]
    strip = [{k: v for k, v in c.items() if k not in ("reach", "b_body")} for c in c_on]
    blend_only_unreachable = (not any(c["reach"] and c["type"] != "phrase_cut" for c in c_on)
                              and c_off and c_off[0]["type"] != "phrase_cut")
    if any(c["reach"] for c in c_on) and any(c["type"] != "phrase_cut" for c in c_off):
        assert c_on[0]["type"] != "phrase_cut" or c_off[0]["type"] == "phrase_cut", \
            ("REACH traded a blend for a cut", a["i"], b["i"])
    if blend_only_unreachable and any(c["reach"] for c in c_on):
        # 12-01: only cuts would be left -> nothing is dropped (never trade a blend for a cut): switch-off order
        assert json.dumps(strip) == json.dumps(c_off), ("blend-for-cut exception changed the list", a["i"], b["i"])
        kept_blend = globals().get("kept_blend", 0) + 1
        globals()["kept_blend"] = kept_blend
    elif any(c["reach"] for c in c_on):
        for c in c_on:
            assert c["reach"] and brute(b, c["b_body"]), (a["i"], b["i"], c["type"], c["entry"]["at"])
    else:
        assert not any(brute(b, plan.b_body_start(b, c, bar_a)) for c in c_off)
    if all(brute(b, plan.b_body_start(b, c, bar_a)) for c in c_off):
        strip = [{k: v for k, v in c.items() if k not in ("reach", "b_body")} for c in c_on]
        assert json.dumps(strip) == json.dumps(c_off), (a["i"], b["i"])
    else:
        dropped += 1
print(f"on: {sum(map(len, on))} candidates, all with a reachable exit; {dropped}/{len(pairs)} pairs lost some")

# 3) the 11-30 case: Voayor -> Chipi Chipi (144 s) entered on its chorus at 50.9 s: B's body started at 83 s, no exit
#    left (quick plan -> crossfade). Off offers that entry; on never does, and still blends from Chipi's intro
bar_a = plan.bar_grid(voy)[1]
late = [c for c in off[0] if c["entry"]["at"] > 40]
assert late and not any(brute(chipi, plan.b_body_start(chipi, c, bar_a)) for c in late)
assert on[0] and all(c["entry"]["at"] < 40 for c in on[0])
assert any(c["type"] in ("intro_under_line", "outro_intro") for c in on[0])
print(f"Voayor -> Chipi Chipi: off {len(late)} late entr{'y' if len(late) == 1 else 'ies'} (B body "
      f"{plan.b_body_start(chipi, late[0], bar_a):.0f} s, latest usable {plan.reach_limit(chipi, plan.load_analysis(chipi['i'])):.0f}); "
      f"on: {[(c['type'], c['entry']['at'], c['b_body']) for c in on[0]]}")

# 4) player._plan_next: B whose only blends are unreachable -> next song; a request still plays; off = as before
p = P.Player(dry=True)
p.ana_q.put = lambda i: None
cur, b1, b2 = voy, chipi, next(t for t in lib if t["i"] not in (voy["i"], chipi["i"]))
smooth = {"type": "intro_under_line", "exit": {"h": 150.0}, "pre": 2.0, "entry": {"at": 5.0}}


def fake_cands(reach_b1):
    def f(a, b, *args, **kw):
        c = dict(smooth)
        if plan.REACH:
            c["reach"] = reach_b1 if b["i"] == b1["i"] else True
        return [c]
    return f


def plan_with(on, why1):
    plan.REACH = on
    seq = iter([(b1, why1), (b2, "AI pick")])
    p.pick = lambda cur, ex, fast=False: next(seq, (None, ""))
    p._too_recent = lambda b, why: False
    p._render_best = lambda cur, b, why, cs, llm=True: {"b": b, "c": cs[0]}
    plan.candidates, keep = fake_cands(False), plan.candidates
    try:
        return p._plan_next(cur, 0.0, 0.0, 170.0, False, None, set())["b"]["i"]
    finally:
        plan.candidates = keep


assert plan_with(False, "AI pick") == b1["i"]                  # off: unchanged
assert plan_with(True, "AI pick") == b2["i"]                   # on: unreachable -> another song
assert plan_with(True, "request (guest)") == b1["i"]           # requests always play
print("player: off keeps B, on skips B to the next song, a request still plays")
plan.REACH = False
print("ok")
