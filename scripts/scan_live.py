"""Find live / concert recordings that slipped into the library (YouTube matched a concert video instead of
the studio track): applause, cheering, crowd noise, or a length far from Spotify's.

Signals per song:
  1. duration: file length vs Spotify's (data/*.spotdl). Live versions are usually much longer/shorter.
  2. AudioSet tagger (AST, MIT/ast-finetuned-audioset-10-10-0.4593) on the first 10 s, the last 10 s and
     two windows in the middle: max probability of Applause / Cheering / Crowd / Clapping / Hubbub.
Writes data/live_scan.json ({id: {...}}) and prints the suspects. Runs at idle CPU priority (party-safe).

  C:\\AI-DJ\\.venv-gpu\\Scripts\\python.exe scan_live.py [--limit N]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(r"C:\AI-DJ")
DATA = ROOT / "data"
OUT = DATA / "live_scan.json"
CROWD = ("Applause", "Cheering", "Crowd", "Clapping", "Hubbub, speech noise, speech babble", "Children shouting")


def idle_priority():
    try:
        h = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetPriorityClass(h, 0x40)   # IDLE_PRIORITY_CLASS
    except Exception:  # noqa: BLE001
        pass


def norm(s: str) -> str:
    sys.path.insert(0, str(ROOT / "scripts"))
    from djcore import norm as n
    return n(s)


def spotify_durations() -> dict[str, float]:
    out = {}
    for f in DATA.glob("*.spotdl"):
        for s in json.loads(f.read_text(encoding="utf-8")).get("songs", []):
            if s.get("duration"):
                out[norm(s.get("artist", "") + " " + s.get("name", ""))] = float(s["duration"])
                out.setdefault(norm(s.get("name", "")), float(s["duration"]))
    return out


def load(path: str, start: float, dur: float) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0, start):.2f}", "-t", f"{dur:.2f}",
                          "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"], capture_output=True,
                         timeout=120).stdout
    return np.frombuffer(raw, np.float32)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    idle_priority()
    import torch
    torch.set_num_threads(int(__import__('os').environ.get('AIDJ_THREADS', '1')))   # 1 = quiet laptop
    from transformers import ASTFeatureExtractor, ASTForAudioClassification
    name = "MIT/ast-finetuned-audioset-10-10-0.4593"
    fe = ASTFeatureExtractor.from_pretrained(name)
    model = ASTForAudioClassification.from_pretrained(name).eval()
    labels = model.config.id2label
    idx = [i for i, l in labels.items() if l in CROWD]

    lib = json.loads((DATA / "library.json").read_text(encoding="utf-8"))
    lib = lib.get("tracks", lib) if isinstance(lib, dict) else lib
    spot = spotify_durations()
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [t for t in lib if str(t["i"]) not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} songs to scan ({len(done)} done)", flush=True)
    t0 = time.time()
    for k, t in enumerate(todo, 1):
        L = float(t.get("l") or 0)
        sd = spot.get(norm(f"{t.get('a', '')} {t.get('t', '')}")) or spot.get(norm(t.get("t", "")))
        wins = {"start": 0.0, "end": max(0.0, L - 10), "mid1": L * 0.35, "mid2": L * 0.65}
        scores = {}
        try:
            for w, s0 in wins.items():
                x = load(t["f"], s0, 10.0)
                if len(x) < 16000:
                    continue
                with torch.no_grad():
                    p = torch.sigmoid(model(**fe(x, sampling_rate=16000, return_tensors="pt")).logits)[0]
                scores[w] = round(float(p[idx].max()), 3)
        except Exception as e:  # noqa: BLE001
            scores["error"] = str(e)[:80]
        crowd = max([v for k_, v in scores.items() if k_ != "error"], default=0.0)
        dd = round(L - sd, 1) if sd else None
        done[str(t["i"])] = {"crowd": crowd, "win": scores, "len": L, "spotify": sd, "diff": dd,
                             "title": f"{t.get('a', '')} - {t.get('t', '')}"}
        if k % 20 == 0 or k == len(todo):
            OUT.write_text(json.dumps(done, ensure_ascii=False, indent=0), encoding="utf-8")
            el = time.time() - t0
            print(f"{k}/{len(todo)}  {el / k:.1f}s/song  ~{(len(todo) - k) * el / k / 60:.0f} min left", flush=True)
    def hits(v):        # applause under the music is subtle (0.07-0.09 on a known concert file, 0.00 on studio)
        return sum(1 for k_, x in v["win"].items() if k_ != "error" and x >= 0.05)
    sus = sorted(((v["crowd"], abs(v["diff"] or 0), i, v) for i, v in done.items()
                  if v["crowd"] >= 0.25 or hits(v) >= 2 or abs(v["diff"] or 0) >= 20), reverse=True)
    print(f"\n{len(sus)} suspects (crowd >= 0.25, or crowd >= 0.05 in 2+ windows, or length off by >= 20 s):")
    for c, d, i, v in sus[:80]:
        print(f"  {i:>5} crowd {c:.2f} {json.dumps(v['win'])}  len {v['len']:.0f}s vs spotify {v['spotify']}  {v['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
