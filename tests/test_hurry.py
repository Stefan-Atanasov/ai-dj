"""Hurry mode: with < 75 s left in a song, the next transition is planned without DeepSeek in about a second."""
import sys, shutil, tempfile, time
from pathlib import Path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import player as P
tmp = Path(tempfile.mkdtemp()) / "queue.json"; shutil.copy(P.QUEUE, tmp); P.QUEUE = tmp
P.ap.feed = lambda *a, **k: None
p = P.Player(dry=True); p.mood = "C"
for title in ("Djeale", "Moy Si Merak", "Горе-долу"):
    cur = next(t for t in p.all.values() if t.get("t") == title)
    L = float(cur["l"]); start = L - 58
    t0 = time.time()
    nx = p.plan_next(cur, start, start + 12, hurry=True)
    print(f"{title}: 58 s left -> {'%s · %s' % (nx['b'].get('t'), nx['c']['type']) if nx else 'NOTHING'} in {time.time() - t0:.1f}s"
          + (f", exit {nx['info']['a_from'] + P.LEAD - start:.0f} s from now" if nx else ""))
p.mood = "P"
print("WhiteGirl Pop emergency picks:", sorted({t.get('m') for t in p.mood_pool(cur)[:15]}))
