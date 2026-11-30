"""Whole-file loudness + peak of every library song -> data/loudness.json {id: [LUFS, sample peak]}.
render_mix.song_gain uses it (target -8 LUFS, never past the song's own peak). Incremental; songs missing
from the file are measured on the fly by the player (~1-2 s each).

  python loudness_scan.py [--threads 3]      # idle priority, ~10 min for the whole library
"""
from __future__ import annotations

import argparse
import ctypes
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import render_mix as rm  # noqa: E402
from djcore import load_library, read_json, write_json  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)  # idle
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=3)
    args = ap.parse_args()
    have = read_json(rm.LOUD_FILE, {}) or {}
    todo = [t for t in load_library() if str(t["i"]) not in have and Path(t["f"]).exists()]
    print(f"{len(have)} measured, {len(todo)} to do", flush=True)

    def one(t):
        try:
            return str(t["i"]), list(rm.measure_file(t["f"]))
        except Exception as e:  # noqa: BLE001
            return str(t["i"]), f"{type(e).__name__}: {e}"
    with ThreadPoolExecutor(args.threads) as ex:
        for k, (i, res) in enumerate(ex.map(one, todo), 1):
            if isinstance(res, str):
                print(f"  ! {i}: {res}", flush=True)
            else:
                have[i] = [round(res[0], 2) if res[0] == res[0] else None, round(res[1], 4)]
            if k % 100 == 0 or k == len(todo):
                write_json(rm.LOUD_FILE, have, compact=True)
                print(f"  {k}/{len(todo)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
