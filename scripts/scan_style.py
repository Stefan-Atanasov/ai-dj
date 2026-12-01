"""Style fingerprint per song -> data/style_map.json + data/style_emb.npz, for style-aware song choice (plan: autopilot
STYLE switch).

Host 12-01, on test transitions: the liked pairs stayed in one style (kyuchek -> kyuchek), the meh ones jumped
style (upbeat pop-folk -> a late-night emotional song) - "songs kinda unmatching". The library only has a coarse
bucket (W/C/R/K/L/P) and a kyuchek-feel flag, so this asks the AST AudioSet model (same one as scan_live /
scan_crowd) what each song sounds like: genre (Pop, Middle Eastern, Folk, Electronic dance...), mood (Happy, Sad,
Tender, Exciting...), instruments (Accordion, Clarinet, Synthesizer, Drum machine...) and singing.

8 x 10 s windows spread over 10-90 % of the song (one batch, ~1 s/song on the GPU). Stores per song:
  style_map.json  {"labels": [...], "songs": {"<id>": [mean prob per label, 3 decimals]}}
  style_emb.npz   ids (int32) + emb (float16, 768-d mean AST embedding = what the classifier sees)

  .venv-gpu\\Scripts\\python.exe scan_style.py [--ids 130 411] [--cpu] [--limit N] [--redo]

Resumable (saves every 20 songs), below-normal priority, one song per hold of the shared GPU lock."""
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
OUT = DATA / "style_map.json"
EMB = DATA / "style_emb.npz"
WIN, SR, NWIN, BATCH = 10.0, 16000, 8, 2
SINGING = ("Singing", "Male singing", "Female singing", "Rapping", "Choir", "Speech")


def below_normal():
    """djcore.set_priority: a raw windll SetPriorityClass fails silently on 64-bit (12-01 review)."""
    sys.path.insert(0, str(Path(__file__).parent))
    from djcore import set_priority
    set_priority(0x4000)   # BELOW_NORMAL


def load(path: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, np.float32)


def windows(x: np.ndarray) -> list[np.ndarray]:
    n = len(x) / SR
    if n < WIN + 1:
        return [x] if len(x) > SR else []
    starts = np.linspace(0.1 * n, max(0.1 * n, 0.9 * n - WIN), NWIN)
    return [x[int(s * SR):int((s + WIN) * SR)] for s in starts]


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
    L = model.config.id2label
    lo = next(i for i, l in L.items() if l == "Music")
    hi = next(i for i, l in L.items() if l == "Scary music")
    idx = sorted({i for i in range(lo, hi + 1)} | {i for i, l in L.items() if l in SINGING})
    labels = [L[i] for i in idx]

    lib = json.loads((DATA / "library.json").read_text(encoding="utf-8"))
    lib = lib.get("tracks", lib) if isinstance(lib, dict) else lib
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"labels": labels, "songs": {}}
    if done.get("labels") != labels:
        done = {"labels": labels, "songs": {}}
    emb: dict[int, np.ndarray] = {}
    if EMB.exists() and done["songs"]:
        with np.load(EMB) as z:   # an open NpzFile keeps the file locked: save()'s replace failed (Windows)
            emb = {int(i): e.astype(np.float32) for i, e in zip(z["ids"], z["emb"])}
    todo = [t for t in lib if t.get("f")]
    if args.ids:
        todo = [t for t in todo if t["i"] in set(args.ids)]
    if not args.redo:
        todo = [t for t in todo if str(t["i"]) not in done["songs"] or t["i"] not in emb]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} songs to scan ({len(done['songs'])} done)", flush=True)

    def save():
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(json.dumps(done, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(OUT)
        ids = sorted(emb)
        with open(EMB.with_suffix(".tmp.npz"), "wb") as fh:
            np.savez_compressed(fh, ids=np.array(ids, np.int32),
                                emb=np.array([emb[i] for i in ids], np.float16).reshape(len(ids), -1))
        EMB.with_suffix(".tmp.npz").replace(EMB)

    t0 = time.time()
    for k, t in enumerate(todo, 1):
        try:
            x = load(t["f"])
        except Exception as e:  # noqa: BLE001
            print(f"  {t['i']} load failed: {e}", flush=True)
            continue
        ws = windows(x)
        if not ws:
            print(f"  {t['i']} no audio (unreadable file?)", flush=True)
            continue
        inp = fe(ws, sampling_rate=SR, return_tensors="pt")["input_values"]
        ps, pools = [], []
        with gpu_lock(), torch.no_grad():
            for b0 in range(0, len(inp), BATCH):   # small batches: scan_crowd may hold most of the VRAM
                pl = model.audio_spectrogram_transformer(input_values=inp[b0:b0 + BATCH].to(dev)).pooler_output
                ps.append(torch.sigmoid(model.classifier(pl)).cpu())
                pools.append(pl.cpu())
        p, pooled = torch.cat(ps), torch.cat(pools)
        done["songs"][str(t["i"])] = [round(float(v), 3) for v in p[:, idx].mean(dim=0)]
        emb[t["i"]] = pooled.mean(dim=0).numpy().astype(np.float32)
        if args.ids:
            top = sorted(zip(labels, done["songs"][str(t["i"])]), key=lambda r: -r[1])[:8]
            print(f"  {t['i']} {t.get('a', '')} - {t.get('t', '')}: " + ", ".join(f"{l} {v:.2f}" for l, v in top), flush=True)
        if k % 20 == 0 or k == len(todo):
            save()
            el = time.time() - t0
            print(f"{k}/{len(todo)}  {el / k:.1f}s/song  ~{(len(todo) - k) * el / k / 60:.0f} min left", flush=True)
    save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
