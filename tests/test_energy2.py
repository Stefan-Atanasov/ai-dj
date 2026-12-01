"""Energy E2 (12-01 energy study, host by ear: "more accurate"): song_feats.finalize with the switch on ranks the L
(late-night ballad) bucket below the rest clearly better than v1 and keeps the known bangers high; with it off,
energy is v1. On a copy of song_feats.json, never the live file."""
import copy
import json
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import song_feats  # noqa: E402
from djcore import DATA, load_library  # noqa: E402

lib = {t["i"]: t for t in load_library()}
base = json.loads((DATA / "song_feats.json").read_text(encoding="utf-8"))


def run(on: bool) -> dict:
    f = copy.deepcopy(base)
    os.environ["AIDJ_ENERGY2"] = "1" if on else "0"
    song_feats.finalize(f, lib)
    return f


on, off = run(True), run(False)
ids = [i for i in on if "energy" in on[i] and int(i) in lib]
isL = np.array([lib[int(i)]["m"] == "L" for i in ids])


def auc(F):
    s = np.array([F[i]["energy"] for i in ids])
    return float(np.mean(s[isL][:, None] < s[~isL][None, :]))


a_on, a_off = auc(on), auc(off)
assert all(off[i]["energy"] == off[i]["energy_v1"] for i in ids), "switch off must give v1"
assert a_on >= 0.77 and a_on > a_off + 0.05, (a_on, a_off)
bang = {b: on[str(b)]["energy"] for b in (453, 136, 298, 540, 980) if str(b) in on}
assert all(v >= 0.7 for v in bang.values()), bang
assert on["411"]["energy"] < 0.55, on["411"]["energy"]                 # Прощавам ти, the host's example
print(f"ok: AUC ballads-below v1 {a_off:.3f} -> E2 {a_on:.3f}; bangers {bang}; 411 {on['411']['energy']}")
