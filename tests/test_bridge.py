"""Bridge (host 12-01, after Djeale -> pinned Окадар was a hard cut, and Mix out soon into it a cut again): a pinned
song / request that only a hard cut reaches gets one AI-queue song first that blends in from the current song AND out
into the request. Real songs and analyses; the render is stubbed. Also: ▶ Next (force) is marked in the why so the
player never bridges it."""
import sys
import threading
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
import plan  # noqa: E402
import player  # noqa: E402
from djcore import load_library  # noqa: E402

ap.USE_LLM = False
ap.feed = lambda *a, **k: None
lib = {t["i"]: t for t in load_library()}
cur = next(t for t in lib.values() if t["t"].startswith("Djeale"))
req = next(t for t in lib.values() if t["a"] == "DJ Damyan" and t["t"] == "Окадар")
blk = "Peak 2"
cs = plan.candidates(cur, req, 0.0, 170, [], blk)
assert cs and all(c["type"] == "phrase_cut" for c in cs), [c["type"] for c in cs]   # the case from the live night

import transitions as tx  # noqa: E402

ready = {i for i in lib if plan.load_analysis(i)}
hits = [t for t in lib.values() if t["i"] in ready and t["m"] in ("C", "K") and t.get("p", 0) >= 7
        and not t.get("foreign")]
# live 22:09: none of the 6 AI-queue songs bridged -> the block pool (closest tempo first) has to find one
far = sorted(hits, key=lambda t: -tx.bpm_gap(cur["b"], t["b"]))[:6]
near = sorted(hits, key=lambda t: tx.bpm_gap(cur["b"], t["b"]))
rendered = []
p = types.SimpleNamespace(
    planner=types.SimpleNamespace(block_name=lambda mood: blk), mood="auto", fc_lock=threading.Lock(), fc_ver=0,
    fc_dirty=False, forecast=[{"i": t["i"]} for t in far], all=lib, ready_ids=ready, last_types=[],
    _too_recent=lambda b, why: False, mood_pool=lambda c: near,
    _render_best=lambda c, b, why, cs, llm=True: rendered.append((b, why, cs)) or {"b": b, "why": why, "cs": cs})
nx = player.Player._bridge(p, cur, req, 0.0, 0.0, 170, set())
assert nx, "no bridge found in the AI queue + block pool"
br = nx["b"]
assert all(c["type"] != "phrase_cut" for c in nx["cs"]), "the way into the bridge must not be a cut"
out = plan.candidates(br, req, 0.0, ap.play_target(br, blk), [], blk)
assert any(c["type"] != "phrase_cut" for c in out), "the bridge must reach the request without a cut"
assert br["i"] not in [x["i"] for x in p.forecast] and p.fc_dirty, "the bridge leaves the AI queue"
assert "bridge into" in nx["why"]

# ▶ Next = force: the planner says so in the why (the player then never bridges)
pl = ap.Planner(list(lib.values()), {"history": [cur["i"]], "wave_i": 6, "wave_left": 8})
_, why_f = pl.pick(cur, "auto", {"up_next": [{"i": req["i"], "force": True, "by": "DJ"}], "soon": [], "cooldown": []})
_, why_p = pl.pick(cur, "auto", {"up_next": [{"i": req["i"], "force": False, "by": "DJ"}], "soon": [], "cooldown": []})
assert "▶ next" in why_f and "▶ next" not in why_p, (why_f, why_p)
print(f"ok: {ap.label(cur)} -> {ap.label(br)} ({nx['cs'][0]['type']}) -> {ap.label(req)} "
      f"({max(out, key=lambda c: c['score'])['type']}); ▶ Next never bridges")
