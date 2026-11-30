"""beat_this beats + downbeats on the laptop (what the Colab job does) -> data/stems/<id>/beats.json.
For guest requests analysed locally (player.analyser): real bar grid for transitions + bpm_fix tempo.
Run with .venv-gpu (beat_this installed there). CPU: ~10-30 s per song, below-normal priority.

  .venv-gpu\\Scripts\\python.exe beats_local.py --ids 1207 1208
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

DATA = Path(r"C:\AI-DJ\data")
SR = 44100


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="+", required=True)
    args = ap.parse_args()
    lib = json.loads((DATA / "library.json").read_text(encoding="utf-8"))
    lib = {str(t["i"]): t for t in (lib.get("tracks", lib) if isinstance(lib, dict) else lib)}
    todo = [i for i in args.ids if i in lib and not (DATA / "stems" / i / "beats.json").exists()]
    if not todo:
        return 0
    import torch
    torch.set_num_threads(2)
    from beat_this.inference import Audio2Beats
    model = Audio2Beats(checkpoint_path="final0", device="cpu", dbn=False)
    for i in todo:
        t0 = time.time()
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", lib[i]["f"], "-f", "f32le", "-ac", "1",
                              "-ar", str(SR), "-"], capture_output=True, timeout=300).stdout
        y = np.frombuffer(raw, np.float32)
        b, db = model(y, SR)
        out = DATA / "stems" / i
        out.mkdir(parents=True, exist_ok=True)
        (out / "beats.json").write_text(json.dumps({"beats": [round(float(x), 3) for x in b],
                                                    "downbeats": [round(float(x), 3) for x in db]}), encoding="utf-8")
        print(f"  {i}: {len(b)} beats, {len(db)} downbeats ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
