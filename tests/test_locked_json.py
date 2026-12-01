"""update_json on a LOCKED file (12-01 review, verified): read_json returns None for a PermissionError too, and after
~1 s update_json renamed the healthy file to .bad and reset it to the default (queue.json = guest requests gone).
Now a locked file is waited for, and if it stays locked the update fails with the file unchanged. A file that
really doesn't parse is still set aside. Temp files only."""
import builtins
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import djcore  # noqa: E402

tmp = Path(tempfile.mkdtemp())
q = tmp / "queue.json"
q.write_text(json.dumps({"up_next": [{"i": 5}], "soon": [], "cooldown": [], "skip": []}), encoding="utf-8")

real_open = builtins.open
lock_until = [0.0]


def fake_open(path, *a, **k):
    if str(path) == str(q) and time.time() < lock_until[0] and "r" in (a[0] if a else k.get("mode", "r")):
        raise PermissionError(13, "locked (test)")
    return real_open(path, *a, **k)


djcore.open = fake_open                     # module global shadows the builtin inside djcore

# locked for 2 s (longer than the old 1.25 s): the update waits and keeps the request
lock_until[0] = time.time() + 2.0
res = djcore.update_json(q, djcore.DEFAULT_QUEUE, lambda d: d["soon"].append({"i": 7}))
assert res["up_next"] == [{"i": 5}] and res["soon"] == [{"i": 7}], res
assert not list(tmp.glob("*.bad-*")), "a locked file was set aside"

# locked for good: the update fails, the file is unchanged
lock_until[0] = time.time() + 60
try:
    djcore.update_json(q, djcore.DEFAULT_QUEUE, lambda d: d["soon"].append({"i": 9}))
    raise AssertionError("update on a permanently locked file did not fail")
except OSError as e:
    assert "locked" in str(e), e
lock_until[0] = 0
assert json.loads(q.read_text(encoding="utf-8"))["soon"] == [{"i": 7}]
assert not list(tmp.glob("*.bad-*"))

# really broken JSON is still set aside and reset
q.write_text("{broken", encoding="utf-8")
res = djcore.update_json(q, djcore.DEFAULT_QUEUE, lambda d: None)
assert list(tmp.glob("*.bad-*")) and res.get("up_next") == []
djcore.open = real_open
print("ok: locked = wait or fail with the file unchanged; broken = set aside")
