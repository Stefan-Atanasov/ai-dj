"""update_json can't wipe a big file by saving a popped entry (11-30: heatmap.json and structure.json were lost)."""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
from djcore import update_json

f = Path(tempfile.mkdtemp()) / "big.json"
big = {str(i): {"pts": [i], "vid": "x"} for i in range(200)}
f.write_text(json.dumps(big), encoding="utf-8")
try:
    update_json(f, {}, lambda h: h.pop("7", None))          # the old bug
    raise SystemExit("the wipe was not refused")
except ValueError as e:
    print("refused:", e)
assert json.loads(f.read_text(encoding="utf-8")) == big, "the file must be unchanged after a refusal"


def drop(h):
    h.pop("7", None)


update_json(f, {}, drop)                                     # the right way removes one entry
assert len(json.loads(f.read_text(encoding="utf-8"))) == 199
small = f.with_name("small.json")
small.write_text(json.dumps({"a": 1, "b": 2}), encoding="utf-8")
update_json(small, {}, lambda h: {})                         # small state files may still be cleared
assert json.loads(small.read_text(encoding="utf-8")) == {}

root = Path(__file__).resolve().parents[1]
bad = []
for p in [*(root / "scripts").glob("*.py"), root / "app" / "server.py"]:
    for m in re.finditer(r"update_json\([^\n]*lambda [^:\n]*:\s*\w+\.(pop|setdefault)\(", p.read_text(encoding="utf-8")):
        bad.append(f"{p.name}: {m.group(0)[:90]}")
assert not bad, f"update_json lambdas that return an entry: {bad}"
print("ok - update_json")
