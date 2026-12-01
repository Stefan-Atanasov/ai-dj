"""Applause / crowd segments inside songs -> data/crowd_map.json, so transitions don't leave or enter a song on them.

Host 12-01 ('03 had applause a bit and kinda meh'): Tea Tairovic - Hajde has a staged applause break at 2:36-2:42,
right before its outro; the planner saw 'no singing' there and left the song on the applause. scan_live.py only
samples 4 x 10 s per song (live-recording check), so it missed it. This scans every analysed song in 3 s windows
with the same AST AudioSet model (crowd labels as scan_live) and stores the merged segments above THRESH.

  .venv-gpu\\Scripts\\python.exe scan_crowd.py [--ids 960 534] [--cpu] [--limit N]

{"<id>": {"segs": [[start, end, peak], ...], "len": s}}; resumable; below-normal priority; saves every 10 songs.
AST pads every input to 10.24 s, so windows are 10 s (hop 5 s): a 3 s window cost the same as a 10 s one (CPU: > 4
min per song). Default device: the GPU via DirectML, one song per hold of the shared GPU lock (data/gpu_analysis)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "crowd_map.json"
CROWD = ("Applause", "Cheering", "Crowd", "Clapping", "Hubbub, speech noise, speech babble", "Children shouting")
WIN, HOP, SR = 10.0, 5.0, 16000
THRESH = 0.15          # Hajde's break (3 s windows): 0.25-0.48; studio music: 0.00-0.06. Checked on 10 s below


def below_normal():
    """djcore.set_priority: a raw windll SetPriorityClass fails silently on 64-bit (12-01 review)."""
    sys.path.insert(0, str(Path(__file__).parent))
    from djcore import set_priority
    set_priority(0x4000)   # BELOW_NORMAL


def load(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, np.float32)


def segments(scores: list[tuple[float, float]], win: float = WIN) -> list[list[float]]:
    """Windows (start, score) of length `win` above THRESH -> merged [start, end, peak]."""
    segs: list[list[float]] = []
    for s, p in scores:
        if p < THRESH:
            continue
        if segs and s <= segs[-1][1]:
            segs[-1][1] = round(s + win, 1)
            segs[-1][2] = max(segs[-1][2], round(p, 2))
        else:
            segs.append([round(s, 1), round(s + win, 1), round(p, 2)])
    return segs


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", type=int, nargs="*")
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--redo", action="store_true")
    args = ap.parse_args()
    below_normal()
    import contextlib

    import torch
    sys.path.insert(0, str(Path(__file__).parent))
    from djcore import file_lock
    torch.set_num_threads(2)
    from transformers import ASTFeatureExtractor, ASTForAudioClassification
    name = "MIT/ast-finetuned-audioset-10-10-0.4593"
    fe = ASTFeatureExtractor.from_pretrained(name)
    model = ASTForAudioClassification.from_pretrained(name).eval()
    dev = "cpu"
    if not args.cpu:
        import torch_directml
        dev = torch_directml.device()
        model = model.to(dev)

    def gpu_lock():
        return contextlib.nullcontext() if args.cpu else file_lock(DATA / "gpu_analysis", timeout=3600)
    idx = [i for i, l in model.config.id2label.items() if l in CROWD]

    lib = json.loads((DATA / "library.json").read_text(encoding="utf-8"))
    lib = lib.get("tracks", lib) if isinstance(lib, dict) else lib
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [t for t in lib if (DATA / "analysis" / f"{t['i']}.json").exists()]
    if args.ids:
        todo = [t for t in todo if t["i"] in set(args.ids)]
    if not args.redo:
        todo = [t for t in todo if str(t["i"]) not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} songs to scan ({len(done)} done)", flush=True)
    t0 = time.time()

    def save():
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(json.dumps(done, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(OUT)

    for k, t in enumerate(todo, 1):
        try:
            x = load(t["f"])
        except Exception as e:  # noqa: BLE001
            print(f"  {t['i']} load failed: {e}", flush=True)
            continue
        if len(x) < WIN * SR:
            continue
        starts = np.arange(0, max(HOP, len(x) / SR - WIN + HOP), HOP)
        scores = []
        feats = [fe([x[int(s * SR):int((s + WIN) * SR)] for s in starts[b0:b0 + 8]], sampling_rate=SR,
                    return_tensors="pt")["input_values"] for b0 in range(0, len(starts), 8)]
        with gpu_lock():
            for b0, inp in zip(range(0, len(starts), 8), feats):
                with torch.no_grad():
                    p = torch.sigmoid(model(input_values=inp.to(dev)).logits).cpu()[:, idx].max(dim=1).values
                scores += [(float(s), float(v)) for s, v in zip(starts[b0:b0 + 8], p)]
        segs = segments(scores)
        if segs:   # refine: 3 s windows (hop 1.5 s) inside each 10 s hit, so the segment doesn't cover 20 s of music
            fine = []
            for s0, e0, _ in segs:
                # the last coarse window can end past the file: a fine window starting there was empty and
                # crashed the feature extractor (12-01, song 421 of 1295)
                st = [s for s in np.arange(s0, min(e0, len(x) / SR) - 3.0 + 0.01, 1.5)]
                if not st:
                    continue
                inp = fe([x[int(s * SR):int((s + 3.0) * SR)] for s in st], sampling_rate=SR, return_tensors="pt")["input_values"]
                with gpu_lock(), torch.no_grad():
                    p = torch.sigmoid(model(input_values=inp.to(dev)).logits).cpu()[:, idx].max(dim=1).values
                fine += [(float(s), float(v)) for s, v in zip(st, p)]
            segs = segments(fine, 3.0) or segs
        done[str(t["i"])] = {"segs": segs, "len": round(len(x) / SR, 2)}
        if segs or args.ids:
            print(f"  {t['i']} {t.get('a', '')} - {t.get('t', '')}: {segs}", flush=True)
        if k % 10 == 0 or k == len(todo):
            save()
            el = time.time() - t0
            print(f"{k}/{len(todo)}  {el / k:.1f}s/song  ~{(len(todo) - k) * el / k / 60:.0f} min left", flush=True)
    save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
