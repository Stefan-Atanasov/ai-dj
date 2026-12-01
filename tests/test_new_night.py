"""player.new_night_reset (12-01 review, verified): a new party starts unpaused and with an empty ✕ skip list, and
keeps the host's queued requests. On temp copies of control/queue, never the live files."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import autopilot as ap  # noqa: E402
import player  # noqa: E402

tmp = Path(tempfile.mkdtemp())
ctl, q = tmp / "control.json", tmp / "queue.json"
ctl.write_text(json.dumps({"mood": "K", "paused": True, "skip": True}), encoding="utf-8")
q.write_text(json.dumps({"up_next": [{"i": 5}], "soon": [{"i": 7, "at": 80}], "cooldown": [], "skip": [1, 2, 3]}),
             encoding="utf-8")
player.CONTROL, player.QUEUE = ctl, q
ap.feed = lambda *a, **k: None
player.new_night_reset()
c, qq = json.loads(ctl.read_text(encoding="utf-8")), json.loads(q.read_text(encoding="utf-8"))
assert c["paused"] is False and c["skip"] is False and c["mood"] == "K", c
assert qq["skip"] == [] and qq["up_next"] == [{"i": 5}] and qq["soon"][0]["i"] == 7, qq
print("ok: paused/skip reset, requests kept")
