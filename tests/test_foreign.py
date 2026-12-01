"""Bulgarian-only AI picks unless the host asks (chat -> prefer style F); temp files, real DeepSeek for the chat."""
import json
import random
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import autopilot as ap  # noqa: E402
import dj_brief as B  # noqa: E402
from djcore import DEFAULT_QUEUE, load_library, read_json  # noqa: E402
from render_chain import ready  # noqa: E402

tmp = Path(tempfile.mkdtemp())
B.BRIEF = tmp / "dj_brief.json"
B.BRIEF.write_text(json.dumps(B.DEFAULT), encoding="utf-8")
ap.USE_LLM = False
lib = [t for t in load_library() if t.get("b") and ready(t)]
ok = 0


def check(c, m):
    global ok
    assert c, m
    ok += 1
    print("  ok -", m)


def night(mood, n=60, seed=1, wave=0):
    random.seed(seed)
    pl = ap.Planner(lib, {"wave_i": wave, "history": [], "n_played": 0})
    cur, out = None, []
    for _ in range(n):
        b, _ = pl.pick(cur, mood, {})
        out.append(b)
        pl.played(b, mood)
        cur = b
    return out


names = [b[0] for b in ap.BLOCKS]
check("Balkan" not in names and min(b[1] for b in ap.BLOCKS) >= 10, f"blocks: {[(b[0], b[1]) for b in ap.BLOCKS]}")
for mood in ("auto", "C", "K", "W"):
    songs = night(mood, 70, wave=0 if mood != "auto" else 2)
    fo = [t for t in songs if t.get("foreign")]
    check(not fo, f"mood {mood}: 70 AI picks, 0 foreign")
pop = night("P", 20)
check(all(t.get("m") == "P" for t in pop), "WhiteGirl Pop mood still plays foreign pop")
# chat unlocks foreign songs
import server as S  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
for nm in ("QUEUE", "CONTROL", "STATE"):
    src, dst = getattr(S, nm), tmp / getattr(S, nm).name
    if nm == "QUEUE":
        dst.write_text(json.dumps(DEFAULT_QUEUE), encoding="utf-8")
    elif nm == "CONTROL":
        dst.write_text(json.dumps({"mood": "C", "paused": False}), encoding="utf-8")
    else:
        shutil.copy(src, dst)
    setattr(S, nm, dst)
B.CONTROL = S.CONTROL
S.feed = lambda m, k="ai": None
c = TestClient(S.app)
for text in ("play some Serbian songs for 20 min", "pusni malko srabsko"):
    B.BRIEF.write_text(json.dumps(B.DEFAULT), encoding="utf-8")
    r = c.post(f"/api/booth/chat?k={S.KEY}", json={"text": text}).json()
    print(f"     '{text}' -> {r.get('reply')} | done {r.get('done')}")
    check(B.foreign_ok(), f"'{text}' unlocks foreign songs")
songs = night("C", 40, seed=3)
check(any(t.get("foreign") for t in songs), f"with the rule: foreign songs come back ({sum(bool(t.get('foreign')) for t in songs)}/40)")
r = c.post(f"/api/booth/chat?k={S.KEY}", json={"text": "no more serbian"}).json()
print(f"     'no more serbian' -> {r.get('reply')} | done {r.get('done')}")
check(not B.foreign_ok(), "'no more serbian' locks them again")
print(f"\nALL {ok} CHECKS OK")
