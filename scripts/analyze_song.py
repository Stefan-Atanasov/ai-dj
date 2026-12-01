"""Phase 1 song analysis (PLAN_transitions.md 2.1) -> data/analysis/<id>.json + data/stems/<id>/*.opus

Per song, once:
  1. Demucs htdemucs stems (vocals/drums/bass/other), cached as Opus 160k: renders later take seconds.
  2. Vocal map from the vocal stem: sung segments, instrumental gaps, first/last word.
  3. Synced lyrics from LRCLIB (free, no key), offset-aligned to the vocal map; repeated lines = chorus.
  4. Loudness curve (0.5 s) of the full mix + integrated LUFS.
Later passes add beat_this downbeats and Whisper lyrics for songs LRCLIB doesn't have.

  python analyze_song.py --top 400            # most popular first, low CPU priority, resumable
  python analyze_song.py --ids 390 845        # specific songs (requests)
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, norm, set_priority, write_json  # noqa: E402

AN = DATA / "analysis"
STEMS = DATA / "stems"
SR = 44100
UA = "aidj-local-analyzer/0.1 (personal party DJ)"
_M = None


# ---------------------------------------------------------------- stems
def separate(path: str) -> dict[str, np.ndarray]:
    global _M
    import torch
    from demucs.apply import apply_model
    from demucs.pretrained import get_model
    if _M is None:
        _M = get_model("htdemucs")
        _M.eval()
        torch.set_num_threads(int(os.environ.get("AIDJ_THREADS") or max(2, (os.cpu_count() or 8) // 2)))
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                         capture_output=True, timeout=300).stdout
    y = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()
    wav = torch.from_numpy(np.ascontiguousarray(y.T, dtype=np.float32))
    dev = "cpu"
    if os.environ.get("AIDJ_DEVICE") == "dml":  # AMD GPU via DirectML (.venv-gpu, patched demucs)
        import torch_directml
        dev = torch_directml.device()
    with torch.no_grad():
        out = apply_model(_M, wav[None], device=dev, split=True, overlap=0.1, progress=False)[0]
    return {name: out[i].numpy().T.astype(np.float32) for i, name in enumerate(_M.sources)}, y


def _decode(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                         capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def save_opus(path: Path, y: np.ndarray):
    path.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                        "-c:a", "libopus", "-b:a", "160k", str(path)], input=y.astype(np.float32).tobytes(),
                       capture_output=True, timeout=300)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[-200:])


# ---------------------------------------------------------------- lyrics
def lrclib(artist: str, title: str, dur: float) -> dict | None:
    """Synced lyrics: exact get, then search; picks the version whose duration is closest."""
    first = re.split(r",|&| feat\.| ft\.| x ", artist, flags=re.I)[0].strip()
    clean = re.sub(r"\(.*?\)|\[.*?\]|feat\..*|ft\..*", "", title).strip()
    tries = [("get", {"artist_name": first, "track_name": clean, "duration": str(round(dur))}),
             ("search", {"artist_name": first, "track_name": clean}),
             ("search", {"q": f"{first} {clean}"})]
    for kind, q in tries:
        url = f"https://lrclib.net/api/{kind}?" + urllib.parse.urlencode(q)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=15) as r:
                d = json.loads(r.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 (404 = not found)
            d = None
        time.sleep(1.0)
        cands = [d] if isinstance(d, dict) else (d or [])
        cands = [c for c in cands if c and c.get("syncedLyrics")
                 and (norm(clean) in norm(c.get("trackName", "")) or norm(c.get("trackName", "")) in norm(clean))]
        if cands:
            return min(cands, key=lambda c: abs(float(c.get("duration") or dur) - dur))
    return None


def parse_lrc(text: str) -> list[list]:
    out = []
    for line in text.splitlines():
        m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)", line.strip())
        if m:
            out.append([int(m.group(1)) * 60 + float(m.group(2)), m.group(3).strip()])
    return out


def align_lines(lines: list[list], segs: list[list], length: float) -> tuple[list[dict], float]:
    """Shift the LRC by the offset (-10..+10 s) that best matches sung segments; add end times + chorus flag."""
    if not lines:
        return [], 0.0
    hop = 0.1
    act = np.zeros(int(length / hop) + 1)
    for a, b in segs:
        act[int(a / hop):int(b / hop) + 1] = 1
    starts = [t for t, txt in lines if txt]

    def score(off):
        idx = [int((t + off) / hop) for t in starts]
        return sum(act[i:i + 8].mean() for i in idx if 0 <= i < len(act) - 8) / max(1, len(idx))
    best = max(np.arange(-10, 10.01, 0.1), key=score)
    texts = [norm(txt) for _, txt in lines]
    rep = {t for t in texts if t and texts.count(t) >= 2}
    out = []
    for k, (t, txt) in enumerate(lines):
        if not txt:
            continue
        s = t + best
        nxt = lines[k + 1][0] + best if k + 1 < len(lines) else s + 5
        e = min(nxt, s + 8)
        for a, b in segs:   # end the line where the singing actually stops
            if a <= s + 0.3 <= b:
                e = min(e, b)
                break
        out.append({"t": round(s, 2), "e": round(e, 2), "text": txt, "chorus": norm(txt) in rep})
    return out, round(float(best), 2)


# ---------------------------------------------------------------- per song
def analyse(t: dict) -> dict:
    from vocal_map import segments
    t0 = time.time()
    sd = STEMS / str(t["i"])
    if all((sd / f"{k}.opus").exists() and (sd / f"{k}.opus").stat().st_size > 10000 for k in ("vocals", "drums", "bass", "other")):
        mix = _decode(t["f"])               # stems already made (e.g. on Colab): skip the slow separation
        st = {}
        for k in ("vocals", "drums", "bass", "other"):
            y = _decode(str(sd / f"{k}.opus"))
            st[k] = np.pad(y, ((0, max(0, len(mix) - len(y))), (0, 0)))[:len(mix)]
    else:
        st, mix = separate(t["f"])
        for name, y in st.items():
            save_opus(sd / f"{name}.opus", y)
    length = len(mix) / SR
    segs = segments(st["vocals"].mean(axis=1))
    gaps, prev = [], 0.0
    for a, b in segs:
        if a - prev >= 2.0:
            gaps.append([round(prev, 2), round(a, 2)])
        prev = b
    if length - prev >= 2.0:
        gaps.append([round(prev, 2), round(length, 2)])
    m = mix.mean(axis=1)
    hop = SR // 2
    curve = [round(float(20 * np.log10(np.sqrt(np.mean(m[k:k + hop] ** 2)) + 1e-9)), 1) for k in range(0, len(m) - hop, hop)]
    try:
        import pyloudnorm as pyln
        lufs = round(float(pyln.Meter(SR).integrated_loudness(mix)), 2)
    except Exception:  # noqa: BLE001
        lufs = None
    cached = sd / "lrclib.json"                 # looked up on Colab already
    if cached.exists():
        c = json.loads(cached.read_text(encoding="utf-8"))
        lr = None if c.get("none") else c
    else:
        lr = lrclib(t.get("a", ""), t.get("t", ""), length)
    lines, off = align_lines(parse_lrc(lr["syncedLyrics"]), segs, length) if lr else ([], 0.0)
    return {"id": t["i"], "len": round(length, 2), "lufs": lufs, "loud": curve,
            "vocals": {"v": segs, "g": gaps, "first": segs[0][0] if segs else None, "last": segs[-1][1] if segs else None},
            "lyrics": {"src": "lrclib" if lr else None, "offset": off, "lines": lines,
                       "match": f"{lr.get('artistName')} - {lr.get('trackName')}" if lr else None},
            "stems": str(STEMS / str(t["i"])), "secs": round(time.time() - t0, 1)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=0)
    ap.add_argument("--ids", nargs="*", type=int, default=[])
    ap.add_argument("--all", action="store_true", help="every song (incl. the pop playlist)")
    ap.add_argument("--reverse", action="store_true", help="least popular first (for a 2nd parallel worker)")
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--gpu", action="store_true", help="Demucs on the AMD GPU (run with .venv-gpu)")
    args = ap.parse_args()
    if os.name == "nt":
        # djcore.set_priority: the raw windll call fails silently on 64-bit, so request analysis during a party
        # ran at NORMAL priority next to the player (12-01 review)
        set_priority(0x40 if os.environ.get("AIDJ_PRIORITY") == "idle" else 0x4000)
    AN.mkdir(parents=True, exist_ok=True)
    lib = {t["i"]: t for t in load_library()}
    if args.threads:
        os.environ["AIDJ_THREADS"] = str(args.threads)
    if args.gpu:
        os.environ["AIDJ_DEVICE"] = "dml"
    todo = [lib[i] for i in args.ids if i in lib]
    if args.all:
        todo += sorted(lib.values(), key=lambda t: (t.get("m") == "P", -t.get("p", 0), t["i"]))
    if args.reverse:
        todo = todo[::-1]
    if args.top:
        todo += sorted((t for t in lib.values() if t.get("m") != "P"), key=lambda t: (-t.get("p", 0), t["i"]))[:args.top]
    todo = [t for k, t in enumerate(todo) if t not in todo[:k] and not (AN / f"{t['i']}.json").exists()]
    print(f"{len(todo)} songs to analyse", flush=True)
    t_start, done = time.time(), 0
    for t in todo:
        out, lock = AN / f"{t['i']}.json", AN / f"{t['i']}.lock"
        if out.exists():
            continue
        try:  # another worker may be on this song
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except FileExistsError:
            if time.time() - lock.stat().st_mtime < 900:
                print(f"  - {t['a'][:20]} - {t['t'][:30]}: locked by another worker (delete {lock.name} if none)",
                      flush=True)
                continue
        try:
            r = analyse(t)
            write_json(out, r, compact=True)   # atomic (12-01 review)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {t['a'][:20]} - {t['t'][:30]}: {str(e)[:150]}", flush=True)
            continue
        finally:
            lock.unlink(missing_ok=True)
        done += 1
        eta = (time.time() - t_start) / done * (len(todo) - done) / 3600
        lyr = f"lyrics {len(r['lyrics']['lines'])} lines (off {r['lyrics']['offset']:+.1f}s)" if r["lyrics"]["src"] else "no lyrics"
        print(f"{done}/{len(todo)} {t['a'][:18]} - {t['t'][:26]}  {r['secs']:.0f}s  {lyr}  ~{eta:.1f} h left", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
