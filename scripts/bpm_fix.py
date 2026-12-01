"""Real tempo per song from beat_this beats (Colab) -> data/bpm_fix.json, overlaid by djcore.load_library.

Why (2026-11-29): library.json's "b" comes from librosa's beat_track (start_bpm=110), which is often 4/3
or 3/4 of the real tempo on chalga rhythms. On 47 songs with all three, beat_this agreed with Mixxx's own
analysis on 34, with the library on 11. Wrong "b" broke the BPM flow (gaps reported 1% that were 30%),
transition timing and stretch ratios.

Tempo = beats / seconds over the steady runs (consecutive intervals within 8% of the median), which
avoids the 20 ms frame quantisation of a plain median. Octave: the one closest to Mixxx's grid when
Mixxx analysed the song (so sync and our numbers agree), else folded into 80-160. Songs whose beat
tracking is irregular (< 60% steady intervals, e.g. some 9/8 kyuchek) keep the library value.

  python bpm_fix.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library_raw, write_json  # noqa: E402

OUT = DATA / "bpm_fix.json"


def mixxx_bpms() -> dict[int, float]:
    db = Path(os.environ["LOCALAPPDATA"]) / "Mixxx" / "mixxxdb.sqlite"
    if not db.exists():
        return {}
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute("SELECT comment, bpm FROM library WHERE mixxx_deleted = 0 AND comment LIKE 'aidj%'").fetchall()
    finally:
        con.close()
    out = {}
    for c, b in rows:
        try:
            if b and b > 0:
                out[int(c[4:9])] = float(b)
        except ValueError:
            pass
    return out


def tempo(beats: list[float]) -> tuple[float | None, float]:
    """-> (bpm, steady share)"""
    b = np.asarray(beats, dtype=float)
    if len(b) < 24:
        return None, 0.0
    ibi = np.diff(b)
    med = float(np.median(ibi))
    ok = np.abs(ibi / med - 1) < 0.08
    share = float(ok.mean())
    if share < 0.6:
        return None, share
    return 60.0 * ok.sum() / float(ibi[ok].sum()), share


def fold(bpm: float, ref: float | None) -> float:
    cands = [bpm * k for k in (0.5, 1.0, 2.0)]
    if ref:
        return min(cands, key=lambda x: abs(np.log(x / ref)))
    while bpm < 80:
        bpm *= 2
    while bpm >= 160:
        bpm /= 2
    return bpm


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    mx = mixxx_bpms()
    out, changed, irregular = {}, 0, 0
    for t in load_library_raw():
        p = DATA / "stems" / str(t["i"]) / "beats.json"
        if not p.exists():
            continue
        j = json.loads(p.read_text(encoding="utf-8"))
        bpm, share = tempo(j.get("beats") or [])
        if bpm is None:
            irregular += 1
            continue
        ref = mx.get(t["i"])
        if ref and min(abs(bpm * k / ref - 1) for k in (0.5, 1, 2)) > 0.04:
            ref = None                      # Mixxx's grid is a different family (e.g. 3/2): don't follow it
        bpm = round(fold(bpm, ref), 2)
        dbs = j.get("downbeats") or []
        out[str(t["i"])] = {"b": bpm, "g": round(float(dbs[0]), 3) if dbs else None, "steady": round(share, 2),
                            "b_lib": t.get("b")}
        lib_b = float(t.get("b") or 0)
        if lib_b and min(abs(bpm * k / lib_b - 1) for k in (0.5, 1, 2)) > 0.03:
            changed += 1
    write_json(OUT, out)   # atomic: the live player reads this file (12-01 review)
    print(f"{len(out)} songs with a beat_this tempo ({changed} differ from the library by > 3% after octave "
          f"folding); {irregular} irregular kept their library tempo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
