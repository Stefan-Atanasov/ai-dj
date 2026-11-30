"""Where does each song actually have singing? Demucs vocal stem over the whole track -> data/vocals.json.

Why: a transition is only good where the outgoing singer has STOPPED (an instrumental break or the outro)
and before the incoming singer starts (its intro). Chorus-repetition guesses (structure.py) put mix-outs
right where a new line begins (user, 2026-11-29: "he just started singing and you fade him out").
Per track: {"v": [[start, end], ...] vocal segments (s), "g": [[start, end], ...] instrumental gaps >= 2 s,
            "first": first vocal, "last": last vocal, "len": length}

  python vocal_map.py <id> [<id> ...]       # specific tracks
  python vocal_map.py --top 400             # most popular first (background, low priority)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library  # noqa: E402

OUT = DATA / "vocals.json"
SR = 44100
_M = None


def separate_vocals(path: str) -> np.ndarray:
    """Mono vocal stem (float32) for the whole file at 44.1 kHz."""
    global _M
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model
    from render_mix import decode
    if _M is None:
        _M = get_model("htdemucs")
        _M.eval()
        torch.set_num_threads(8)
    y = decode(path)
    wav = torch.from_numpy(np.ascontiguousarray(y.T, dtype=np.float32))
    with torch.no_grad():
        out = apply_model(_M, wav[None], device="cpu", split=True, overlap=0.1, progress=False)[0]
    return out[_M.sources.index("vocals")].mean(0).numpy()


def segments(v: np.ndarray, rel_db: float = -26.0, merge: float = 0.9, min_seg: float = 0.4) -> list[list[float]]:
    hop = int(0.05 * SR)
    frames = len(v) // hop
    e = np.sqrt((v[:frames * hop].reshape(frames, hop) ** 2).mean(axis=1) + 1e-12)
    e = np.convolve(e, np.ones(4) / 4, mode="same")
    ref = np.percentile(e, 98)
    act = e > ref * 10 ** (rel_db / 20)
    segs, cur = [], None
    for i, a in enumerate(act):
        t = i * hop / SR
        if a and cur is None:
            cur = [t, t]
        elif a:
            cur[1] = t
        elif cur is not None and t - cur[1] > merge:
            segs.append(cur)
            cur = None
    if cur:
        segs.append(cur)
    return [[round(a, 2), round(b + 0.05, 2)] for a, b in segs if b - a >= min_seg]


def analyse(t: dict) -> dict:
    v = separate_vocals(t["f"])
    segs = segments(v)
    length = len(v) / SR
    gaps, prev = [], 0.0
    for a, b in segs:
        if a - prev >= 2.0:
            gaps.append([round(prev, 2), round(a, 2)])
        prev = b
    if length - prev >= 2.0:
        gaps.append([round(prev, 2), round(length, 2)])
    return {"v": segs, "g": gaps, "first": segs[0][0] if segs else None, "last": segs[-1][1] if segs else None,
            "len": round(length, 2)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*", type=int)
    ap.add_argument("--top", type=int, default=0)
    args = ap.parse_args()
    if args.top:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    lib = {t["i"]: t for t in load_library()}
    out = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [lib[i] for i in args.ids if i in lib]
    if args.top:
        todo += sorted((t for t in lib.values() if t.get("m") != "P"), key=lambda t: -t.get("p", 0))[:args.top]
    todo = [t for t in todo if str(t["i"]) not in out]
    for n, t in enumerate(todo, 1):
        t0 = time.time()
        try:
            out[str(t["i"])] = analyse(t)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {t['t']}: {e}", flush=True)
            continue
        OUT.write_text(json.dumps(out), encoding="utf-8")
        r = out[str(t["i"])]
        print(f"{n}/{len(todo)} {t['a'][:20]} - {t['t'][:24]}  {time.time() - t0:.0f}s  first {r['first']} last {r['last']}"
              f"  gaps {r['g']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
