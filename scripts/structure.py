"""Song structure -> data/structure.json: where each chorus ends = the natural mix-out points.

Why: chalga DJs leave a song at the end of a chorus (or the instrumental break after it), never before the
first full chorus, and how long a song plays depends on the song: ~1:20-2:30 in retro blocks, ~2:45-3:00
at the peak, the whole thing for big singalongs (research: dj_practice.md / auto_transitions.md;
digitaldjtips "How pro DJs know where to transition"; Zehren et al. 2020 cue points; CUE-DETR 2024).
The old outro cue (end of the last loud stretch) gave one fixed exit per song; this gives the autopilot a
choice of exits on phrase boundaries.

Method (no ML, CPU only): beats + downbeat phase (librosa) -> bar-synchronous chroma/MFCC/loudness ->
4-bar time-delay embedding -> self-similarity matrix -> "repetition" per bar (how strongly this passage
recurs elsewhere in the song). Bars that are both repeated and loud are chorus-like; runs of chorus-like
4-bar phrases are choruses; the phrase boundary right after each run is a mix-out candidate.

  python structure.py [--workers 3] [--only-new]      (low CPU priority: safe while Mixxx plays)
Per track id: {"x": [chorus-end seconds], "c1": first chorus end, "s": [[start, end], ...] chorus runs}
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("NUMBA_NUM_THREADS", "1")
sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library_raw  # noqa: E402

OUT = DATA / "structure.json"
SR = 22050
HOP = 512


def _low_priority():
    if os.name == "nt":  # BELOW_NORMAL_PRIORITY_CLASS, inherited by the worker processes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)


def analyze(path: str) -> dict:
    import librosa
    import numpy as np
    from tag_library import decode

    y = decode(path, SR)
    if y.size < SR * 30:
        raise ValueError("too short")
    dur = y.size / SR
    oenv = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    _, beats = librosa.beat.beat_track(onset_envelope=oenv, sr=SR, hop_length=HOP, start_bpm=110, units="frames")
    if len(beats) < 64:
        raise ValueError("no stable beat")
    bt = librosa.frames_to_time(beats, sr=SR, hop_length=HOP)
    ibi = float(np.median(np.diff(bt)))
    step = 2 if ibi < 0.36 else 1          # beat tracker locked to double time (>165 bpm): use every 2nd
    beats, bt = beats[::step], bt[::step]
    strength = oenv[np.minimum(beats, len(oenv) - 1)]
    phase = int(np.argmax([strength[p::4].sum() for p in range(4)]))
    bar_f = beats[phase::4]                 # downbeat frames
    if len(bar_f) < 24:
        raise ValueError("too few bars")
    bar_t = librosa.frames_to_time(bar_f, sr=SR, hop_length=HOP)

    chroma = librosa.feature.chroma_cqt(y=y, sr=SR, hop_length=HOP)
    mfcc = librosa.feature.mfcc(y=y, sr=SR, hop_length=HOP, n_mfcc=13)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    n = min(chroma.shape[1], mfcc.shape[1], len(rms))
    cb = librosa.util.sync(chroma[:, :n], bar_f, aggregate=np.median)      # 12 x (bars+1)
    mb = librosa.util.sync(mfcc[:, :n], bar_f, aggregate=np.mean)
    rb = librosa.util.sync(rms[None, :n], bar_f, aggregate=np.mean)[0]
    nb = len(bar_t)
    cb, mb, rb = cb[:, 1:nb + 1], mb[:, 1:nb + 1], rb[1:nb + 1]           # column k = bar k
    nb = cb.shape[1]
    bar_t = bar_t[:nb]

    # 4-bar windows: chroma (harmony/melody) + timbre, each column = bars k..k+3
    feat = np.vstack([librosa.util.normalize(cb, axis=0), 0.5 * librosa.util.normalize(mb[1:], axis=0)])
    emb = librosa.feature.stack_memory(feat, n_steps=4, delay=-1, mode="edge")
    emb = librosa.util.normalize(emb, axis=0)
    sim = emb.T @ emb                                                       # cosine similarity
    rep = np.zeros(nb)
    for k in range(nb):
        far = np.r_[0:max(0, k - 7), min(nb, k + 8):nb]                      # >= 8 bars away
        if len(far):
            rep[k] = np.sort(sim[k, far])[-2:].mean() if len(far) > 1 else sim[k, far].max()
    loud = rb / (np.percentile(rb, 95) + 1e-9)

    def prank(v):
        return np.argsort(np.argsort(v)) / max(1, len(v) - 1)
    score = 0.6 * prank(rep) + 0.4 * prank(loud)

    # 4-bar phrases on the downbeat grid; chorus-like = high score and not quiet
    ph = [(k, min(k + 4, nb)) for k in range(0, nb - 1, 4)]
    ps = np.array([score[a:b].mean() for a, b in ph])
    pl = np.array([loud[a:b].mean() for a, b in ph])
    hot = (ps >= np.percentile(ps, 55)) & (pl >= np.median(pl) * 0.9)
    runs, cur = [], None
    for i, h in enumerate(hot):
        if h and cur is None:
            cur = i
        if (not h or i == len(hot) - 1) and cur is not None:
            end = i if not h else i + 1
            if end - cur >= 2:                                               # >= 8 bars = a real chorus
                runs.append((cur, end))
            cur = None

    def t_of_phrase(i):  # start time of phrase i (or the track end)
        return float(bar_t[ph[i][0]]) if i < len(ph) else float(dur)
    sect = [[round(t_of_phrase(a), 2), round(t_of_phrase(b), 2)] for a, b in runs]
    ends = [e for _, e in sect if 45 <= e <= dur - 6]
    return {"x": ends, "c1": sect[0][1] if sect else None, "s": sect, "bar": round(float(np.median(np.diff(bar_t))), 3)}


def _job(path: str):
    try:
        return path, analyze(path), None
    except Exception as e:  # noqa: BLE001
        return path, None, str(e)[:120]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--only-new", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    _low_priority()
    lib = load_library_raw()
    out = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [t for t in lib if not (args.only_new and str(t["i"]) in out) and Path(t["f"]).exists()]
    if args.limit:
        todo = todo[:args.limit]
    by_path = {t["f"]: t for t in todo}
    print(f"{len(todo)} tracks ({args.workers} workers, low priority)", flush=True)
    t0, done = time.time(), 0
    pending = list(by_path)
    while pending:
        ex = ProcessPoolExecutor(max_workers=args.workers)
        futs = {ex.submit(_job, p): p for p in pending}
        left = set(futs)
        while left:
            fin, left = wait(left, timeout=240, return_when=FIRST_COMPLETED)
            if not fin:
                break
            for f in fin:
                path, res, err = f.result()
                done += 1
                if res:
                    out[str(by_path[path]["i"])] = res
                else:
                    print(f"  ! {Path(path).name}: {err}", flush=True)
                if done % 50 == 0:
                    OUT.write_text(json.dumps(out), encoding="utf-8")
                    print(f"  {done}/{len(todo)}  {done / (time.time() - t0):.2f}/s", flush=True)
        if not left:
            ex.shutdown()
            break
        stuck = [futs[f] for f in left if f.running()]
        print(f"  ! stalled, skipping {[Path(p).name for p in stuck]}", flush=True)
        for pr in list(getattr(ex, "_processes", {}).values()):
            pr.kill()
        ex.shutdown(wait=False, cancel_futures=True)
        pending = [futs[f] for f in left if futs[f] not in stuck]
    OUT.write_text(json.dumps(out), encoding="utf-8")
    xs = [v for v in out.values() if v.get("x")]
    import statistics as st
    print(f"done: {len(out)} tracks, {len(xs)} with chorus ends; choruses/track median "
          f"{st.median(len(v['s']) for v in out.values()) if out else 0}, first chorus end median "
          f"{st.median(v["c1"] for v in xs if v.get("c1")) if xs else 0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
