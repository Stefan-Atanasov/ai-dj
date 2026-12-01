"""A booth mood switch rebuilds the AI queue in seconds, only with songs that fit the new mood."""
import sys, shutil, tempfile, time
from pathlib import Path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import player as P
tmp = Path(tempfile.mkdtemp())
shutil.copy(P.QUEUE, tmp / "queue.json"); P.QUEUE = tmp / "queue.json"; P.FORECAST = tmp / "forecast.json"
P.ap.feed = lambda *a, **k: None
p = P.Player(dry=True)
p.cur = next(t for t in p.all.values() if t.get("m") == "K" and p.all and t["i"] in p.ready_ids)
for mood in ("K", "C", "P", "R"):
    p.mood = mood; p.fc_full = p.fc_dirty = True
    t0 = time.time(); p.refill_forecast(); dt = time.time() - t0
    ms = [p.all[x["i"]].get("m") for x in p.forecast]
    print(f"mood {mood}: queue rebuilt in {dt:.1f}s, buckets {ms} {'OK' if set(ms) == {mood} else 'WRONG'}")
    # the rule is ap.mood_fits (e.g. K = kyuchek bucket OR kyuchek feel: W songs like "По, по, по" fit), not the letter
    unfit = [P.ap.label(p.all[x["i"]]) for x in p.forecast if not P.ap.mood_fits(p.all[x["i"]], mood)]
    assert not unfit, f"mood {mood}: AI queue has songs that do not fit: {unfit}"
# stale queue: built for R, mood switched to C -> pick() must not take an R song
p.mood = "C"
b, why = p.pick(p.cur, set(), fast=True)
print(f"stale R queue, mood C -> pick: [{b.get('m')}] {P.ap.label(b)} {'OK' if b.get('m') == 'C' else 'WRONG'}")
assert P.ap.mood_fits(b, "C"), "a stale queue's song was picked after the mood switch"
