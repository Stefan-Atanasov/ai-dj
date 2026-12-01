"""Booth night plan (12-01, host: "all blocks choosable in the app, then on automatically, with a small preview"):
/api/booth/blocks lists every Auto Wave block with a song preview; the control "block" makes the player continue
the wave from that block with its full length (manual mood -> Auto), and the wave then advances by itself.
Temp control/state files only."""
import json
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))
import autopilot as ap  # noqa: E402
import player  # noqa: E402
import server  # noqa: E402

tmp = Path(tempfile.mkdtemp())
ctl, st = tmp / "control.json", tmp / "state.json"
ctl.write_text(json.dumps({"mood": "K", "block": "Retro singalong"}), encoding="utf-8")
player.CONTROL = ctl
ap.feed = lambda *a, **k: None

# player: jump
s = {"wave_i": 1, "wave_left": 3, "history": [], "n_played": 10}
p = types.SimpleNamespace(s=s, planner=types.SimpleNamespace(s=s), mood="K", fc_dirty=False, fc_full=False)
player.Player.jump_block(p, "Retro singalong")
i = [b[0] for b in ap.BLOCKS].index("Retro singalong")
c = json.loads(ctl.read_text(encoding="utf-8"))
assert s["wave_i"] == i and s["wave_left"] == ap.BLOCKS[i][1] and p.mood == "auto" and p.fc_dirty, s
assert "block" not in c and c["mood"] == "auto", c
assert p.mood_ack["mood"] == "block:Retro singalong", p.mood_ack
# ...and the wave moves on by itself after the block's songs
pl = ap.Planner([], s)
for _ in range(ap.BLOCKS[i][1]):
    pl.advance("auto")
assert pl.block()[0] == ap.BLOCKS[(i + 1) % len(ap.BLOCKS)][0], pl.block()[0]

# server: block list with previews
server.STATE = st
st.write_text(json.dumps({"wave_i": 2, "wave_left": 7, "history": []}), encoding="utf-8")
server.require_key = lambda r: None
server._BLOCKS_CACHE["v"] = None
v = server.api_booth_blocks(None)
names = [b["name"] for b in v["blocks"]]
assert names == [b[0] for b in ap.BLOCKS], names
now = [b for b in v["blocks"] if b["now"]]
assert len(now) == 1 and now[0]["name"] == ap.BLOCKS[2][0] and now[0]["left"] == 7, now
assert all(b["preview"] for b in v["blocks"]), "a block without preview songs"
peak = next(b for b in v["blocks"] if b["name"] == "Peak")
welcome = next(b for b in v["blocks"] if b["name"] == "Welcome")
assert [x["i"] for x in peak["preview"]] != [x["i"] for x in welcome["preview"]], "previews ignore the energy range"
print("ok: jump to a block (manual mood -> auto), wave continues; block list with previews")
