"""Booth mood switch (12-01): the player publishes the outcome as state.json `mood_ack` {mood, t, msg} so the booth
clears its "re-planning" note when the switch has landed instead of after a 15 s guess. Stub player, no audio."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import player  # noqa: E402

p = types.SimpleNamespace(mood="K", nxt=None, body=None, cur=None)
p._mood_replan = lambda: player.Player._mood_replan(p)
player.Player.mood_replan(p)
assert p.mood_ack["mood"] == "K" and p.mood_ack["msg"] == "the new mood starts with the next pick", p.mood_ack

p.mood = "C"
p._mood_replan = lambda: None
player.Player.mood_replan(p)
assert p.mood_ack["mood"] == "C" and "already fits" in p.mood_ack["msg"], p.mood_ack

src = (Path(__file__).resolve().parents[1] / "app" / "server.py").read_text(encoding="utf-8")
assert "st.mood_ack" in src and "ak.t!==NXP.ak" in src, "booth no longer reads mood_ack"
print("ok:", p.mood_ack)
