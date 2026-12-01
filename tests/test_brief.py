"""Tests for dj_brief (booth chat + ✕ learning). Temp copies of queue/control/state/brief: nothing live is written."""
import json
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import autopilot as AP  # noqa: E402
import chooser  # noqa: E402
import dj_brief as B  # noqa: E402
from djcore import DATA, DEFAULT_QUEUE, load_library, read_json  # noqa: E402

tmp = Path(tempfile.mkdtemp())
B.BRIEF, B.CONTROL = tmp / "dj_brief.json", tmp / "control.json"
B.CONTROL.write_text(json.dumps({"mood": "auto", "paused": False}), encoding="utf-8")
FEED = []
B.feed = lambda m, k="ai": FEED.append(m)
ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1
    print("  ok -", msg)


def reset():
    B.BRIEF.write_text(json.dumps(B.DEFAULT), encoding="utf-8")


lib = load_library()
L = {t["i"]: t for t in lib}
print("1. names / rules / expiry")
fake = lambda a, m="C", y="2010s": {"i": 0, "a": a, "t": "x", "m": m, "y": y}  # noqa: E731
check(B.artist_match(fake("Desi Slava, Azis"), "Азис"), "Азис matches 'Desi Slava, Azis'")
check(not B.artist_match(fake("Slavi Trifonov, Ku-Ku"), "Slava"), "'Slava' does not match Slavi Trifonov")
check(B.artist_match(fake("Galena, Fiki"), "galena") and B.artist_match(fake("Галена"), "Galena"), "Galena both scripts")
check(B.artist_match(fake("Preslava"), "preslava") and not B.artist_match(fake("Desi Slava"), "Preslava"), "Preslava exact")
reset()
r1 = B.add_rule("ban", "artist", "Azis", 60, "", "chat")
r2 = B.add_rule("avoid", "style", "L", 20, "", "chat")
B.add_rule("ban", "artist", "Азис", 90, "", "chat")              # same artist, other script: replaces
check(len(B.active()) == 2, "same rule in another script replaces, not duplicates")
check(B.banned(fake("Desi Slava, Azis")) and not B.banned(fake("Galena")), "ban filter")
check(B.nudge(fake("X", m="L"), B.active()) == -4.0, "avoid nudges -4")
d = json.loads(B.BRIEF.read_text(encoding="utf-8"))
d["rules"].append({"id": "old", "kind": "mood", "value": "R", "prev": "auto", "until_ts": time.time() - 1})
B.BRIEF.write_text(json.dumps(d), encoding="utf-8")
B.CONTROL.write_text(json.dumps({"mood": "R"}), encoding="utf-8")
check(B.tick() and json.loads(B.CONTROL.read_text())["mood"] == "auto", "expired timed mood switches back")
check(all(r["id"] != "old" for r in B.load()["rules"]), "expired rule dropped")
print("   describe:", [B.describe(r) for r in B.active()])

print("2. Planner.pick obeys bans (AI picks only) and the brief reaches the ORDER prompt")
reset()
state = {"history": [], "wave_i": 2, "wave_left": 8, "since_anchor": 0, "n_played": 30}
P = AP.Planner(lib, state)
AP.USE_LLM = False
cur = next(t for t in P.lib.values() if t.get("m") == "C" and float(t.get("b") or 0) > 0)
picks = [P.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})[0] for _ in range(12)]
top_lead = max({B.lead_key(t) for t in picks}, key=lambda k: sum(B.lead_key(t) == k for t in picks))
name = next(t for t in picks if B.lead_key(t) == top_lead)["a"].split(",")[0].strip()
B.add_rule("ban", "artist", name, 60, "", "chat")
picks2 = [P.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})[0] for _ in range(20)]
check(not any(B.artist_match(t, name) for t in picks2), f"no {name} in 20 AI picks after the ban")
req = next(t for t in P.lib.values() if B.artist_match(t, name))
b, why = P.pick(cur, "auto", {"up_next": [{"i": req["i"], "by": "Ivan"}], "soon": [], "cooldown": []})
check(b["i"] == req["i"], "a DJ/request up_next song of a banned artist still plays")
seen = {}
chooser.ask_deepseek = lambda prompt, n, timeout=20.0, system=None: seen.update(p=prompt) or (0, "")
AP.USE_LLM = True
B.add_rule("note", None, "birthday of Maria: play duets", 60, "birthday of Maria: play duets", "chat")
P.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})
night = json.loads(seen.get("p", "{}")).get("night", {})
check("dj_brief" in night and any("Maria" in x for x in night["dj_brief"]), f"ORDER prompt gets the brief: {night.get('dj_brief')}")
check("follow it" in chooser.ORDER_SYSTEM, "ORDER system prompt tells DeepSeek to follow dj_brief")
AP.USE_LLM = False

print("3. ✕ learning")
reset()
azis = next(t for t in lib if B.lead_key(t) == "azis")
r = B.learn_from_veto(azis, {"block": "Peak"}, use_llm=False)
check(r is None, "1st veto without LLM: no rule")
r = B.learn_from_veto(dict(azis, i=-1, t="other"), {"block": "Peak"}, use_llm=False)
check(r and r["kind"] == "ban" and B.banned(azis), f"2nd veto of the same lead artist -> ban tonight ({r and B.describe(r)})")
reset()
orig = B.ask_json
B.ask_json = lambda s, p, timeout=20: {"rule": {"kind": "ban", "field": "artist", "value": "Galena", "minutes": 300}}
check(B.learn_from_veto(azis, {}) is None, "LLM rule about an artist not on the vetoed song is dropped")
B.ask_json = lambda s, p, timeout=20: {"rule": {"kind": "ban", "field": "artist", "value": "Azis", "minutes": 300, "text": "no Azis"}}
reset()
r = B.learn_from_veto(azis, {})
check(r and r["kind"] == "avoid" and B.left_min(r) <= 30, f"1st veto: LLM 'ban 300 min' downgraded to a short avoid ({B.describe(r)})")
B.ask_json = orig
reset()
slow = next(t for t in lib if t.get("m") == "L" and float(t.get("p") or 0) >= 6)
t0 = time.time()
r = B.learn_from_veto(slow, {"block": "Peak", "time": "23:30", "now_playing": "Galena - Ti ne si za men"})
print(f"   real DeepSeek on a slow song vetoed in a Peak block ({time.time() - t0:.1f}s): {B.describe(r) if r else None}; feed {FEED[-1:] if r else ''}")
check(r is None or (r["kind"] == "avoid" and B.left_min(r) <= 30), "real 1st veto: nothing or a short soft rule")

print("4. skip_next does not wait for the learning")
import player as PL  # noqa: E402
PL.QUEUE = tmp / "queue.json"
PL.QUEUE.write_text(json.dumps(DEFAULT_QUEUE), encoding="utf-8")
PL.ap.feed = lambda *a, **k: None
PL.dj_brief.learn_from_veto = lambda *a, **k: time.sleep(3)
f = types.SimpleNamespace()
for nm in ("skip_next", "_too_late", "_on_air", "_discard", "restore_queue"):
    setattr(f, nm, types.MethodType(getattr(PL.Player, nm), f))
f.cur = L[next(iter(L))]
f.body = {"t": f.cur, "pos": 30.0, "end": 100.0}
f.nxt = {"b": azis, "info": {"a_from": 100.0}, "c": {"type": "x"}}
f.out, f.timeline, f.gen, f.taken, f.backup, f.cur_start, f.mood = None, [], 0, {}, None, 0.0, "auto"
f.planner = types.SimpleNamespace(block_name=lambda m: "Peak")
f.plan_next = lambda *a, **k: None
t0 = time.time()
f.skip_next()
check(time.time() - t0 < 0.5, f"skip_next returned in {time.time() - t0:.2f}s while the learner sleeps 3 s")

print("5. booth chat (real DeepSeek) on temp queue / control / state")
import server as S  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
for nm in ("QUEUE", "CONTROL", "STATE"):
    src = getattr(S, nm)
    dst = tmp / src.name
    if nm == "QUEUE":
        dst.write_text(json.dumps(DEFAULT_QUEUE), encoding="utf-8")
    elif nm == "CONTROL":
        dst.write_text(json.dumps({"mood": "auto", "paused": False}), encoding="utf-8")
    else:
        shutil.copy(src, dst)
    setattr(S, nm, dst)
B.CONTROL = S.CONTROL
S.feed = lambda m, k="ai": FEED.append(m)
reset()
c = TestClient(S.app)
k = S.KEY
for text in ["more retro for 20 min", "no Azis for a while", "play some Preslava soon", "calm it down, food time",
             "stop playing slow songs", "пусни нещо на Галена следващо", "bez Fiki tazi vecher", "back to normal"]:
    t0 = time.time()
    j = c.post(f"/api/booth/chat?k={k}", json={"text": text}).json()
    print(f"   [{time.time() - t0:4.1f}s] {text!r} -> {j['reply']!r} | done: {j['done']}")
    if text == "stop playing slow songs":
        check(any(r.get("field") == "style" and r.get("value") == "L" and r["kind"] in ("ban", "avoid")
                  for r in B.active()) or read_json(S.CONTROL).get("mood") != "L",
              "slow songs banned/avoided (or the slow mood cancelled)")
    if text == "more retro for 20 min":
        check(read_json(S.CONTROL).get("mood") == "R" and any(r["kind"] == "mood" for r in B.active()), "timed retro mood set")
    if text.startswith("bez Fiki"):
        fk = next(r for r in B.active() if r["kind"] == "ban" and "fiki" in B.name_toks(r["value"]))
        check(B.name_toks(fk["value"]) == ["fiki"], f"'Fiki' stays 'Fiki' ({fk['value']}), so 'Galena, Fiki' songs are banned too")
    if text == "no Azis for a while":
        check(not any(ch in j["reply"] for ch in "абвгдежзийклмнопрстуфхцчшщъьюя"), "English message -> English reply")
q = read_json(S.QUEUE)
ctl = read_json(S.CONTROL)
rules = B.active()
print("   queue:", {kk: [f"{L[x['i']]['a']} – {L[x['i']]['t']}" for x in q.get(kk, [])] for kk in ("up_next", "soon", "cooldown")})
print("   control mood:", ctl.get("mood"), "| rules:", [B.describe(r) for r in rules])
check(any(B.artist_match(L[x["i"]], "Preslava") for x in q.get("soon", []) + q.get("cooldown", [])), "Preslava queued soon")
check(any(B.artist_match(L[x["i"]], "Galena") for x in q.get("up_next", [])), "Galena queued next (Cyrillic input)")
check(any(r["kind"] == "ban" and B.artist_match(azis, r["value"]) for r in rules), "Azis banned")
check(any(r["kind"] == "ban" and r["field"] == "artist" and "fiki" in B.name_toks(r["value"]) for r in rules), "Fiki banned (latin Bulgarian)")
check(ctl.get("mood") == "auto" and not any(r["kind"] == "mood" for r in rules), "'back to normal' -> auto, no timed mood left")
st = c.get(f"/api/state?k={k}").json()
check(len(st["brief"]["rules"]) == len(rules) and st["brief"]["chat"], "/api/state carries rules + chat")
rid = st["brief"]["rules"][0]["id"]
c.post(f"/api/booth/brief/clear?k={k}", json={"id": rid})
check(all(r["id"] != rid for r in B.active()), "booth ✕ clears a rule")
check(c.post("/api/booth/chat", json={"text": "hi"}).status_code == 403, "chat needs the booth key")
print(f"\nALL {ok} CHECKS OK")
