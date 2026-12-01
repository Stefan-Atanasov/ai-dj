"""Per-song features for set ordering (data/song_feats.json), from the analysis + cached song parts.

  energy   0..1 percentile across the library: drums drive (drums vs full mix level), kick/beat density,
           loudness of the body. What a DJ hears as "how hard does this push the floor".
  bpm_real median beat interval from beat_this downbeats/beats (falls back to the Mixxx BPM)
  exits    how many voice-safe exit points (instrumental >= 1 bar after a line, after the first chorus)
  intro    seconds of instrumental before the first sung line (room to mix in under the previous song)
  voice    share of the song with singing

  python song_feats.py          # incremental: songs whose analysis/beats changed since last run
  python song_feats.py --all
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, write_json  # noqa: E402
from texture import KEYS as TEX_KEYS, texture  # noqa: E402

OUT = DATA / "song_feats.json"


def _db_curve(path: Path, sr: int = 11025, hop_s: float = 0.5) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
                         capture_output=True, timeout=120).stdout
    y = np.frombuffer(raw, np.float32)
    h = int(sr * hop_s)
    n = len(y) // h
    if n == 0:
        return np.array([-80.0])
    return 20 * np.log10(np.sqrt((y[:n * h].reshape(n, h) ** 2).mean(axis=1)) + 1e-6)


def raw_feats(t: dict) -> dict | None:
    from plan import exits, lines_of, load_analysis
    an = load_analysis(t["i"])
    sd = DATA / "stems" / str(t["i"])
    if not an or not (sd / "drums.opus").exists():
        return None
    mix = np.array(an["loud"], dtype=float)
    drums = _db_curve(sd / "drums.opus")
    n = min(len(mix), len(drums))
    body = mix[:n] > np.percentile(mix[:n], 40)            # ignore intro/outro/breaks
    drums_rel = float(np.median(drums[:n][body] - mix[:n][body])) if body.any() else -20.0
    beats_p = sd / "beats.json"
    bpm_real = None
    if beats_p.exists():
        b = json.loads(beats_p.read_text(encoding="utf-8")).get("beats", [])
        if len(b) > 16:
            bpm_real = round(60.0 / float(np.median(np.diff(b))), 2)
    ls = lines_of(an)
    first_line = ls[0]["t"] if ls else an["len"]
    voice = an.get("voice") or an["vocals"]["v"]
    sung = sum(e - s for s, e in voice) / max(1.0, an["len"])
    try:
        n_exits = len(exits(t, an, 0.0, 170))
    except Exception:  # noqa: BLE001
        n_exits = 0
    return {"drums_rel": round(drums_rel, 2), "body_db": round(float(np.median(mix[body])) if body.any() else -20.0, 2),
            "lufs": an.get("lufs"), "bpm_real": bpm_real, "exits": n_exits, "intro": round(float(first_line), 1),
            "voice": round(sung, 2), "len": an["len"], "tex": texture(sd, an["len"])}


def finalize(feats: dict, lib: dict) -> None:
    """energy = percentile rank of a combined drive score (library-relative, robust to mastering).
    E2 (data/energy2_on or AIDJ_ENERGY2=1; 12-01 energy study, host: "more accurate"): drums 0.3, body 0.3, 'other'
    stem articulation 0.2, vocal articulation 0.1, groove 0.1, no tempo term (alone it was chance: 86 BPM ballads
    read as 172). Ballads-below-the-rest AUC 0.695 -> 0.796; both are kept (energy_v1, energy_e2)."""
    ids = [i for i in feats if "drums_rel" in feats[i]]
    if not ids:
        return
    def tempo_drive(i):
        b = feats[i].get("bpm_real") or float(lib.get(int(i), {}).get("b") or 120)
        while b < 90:
            b *= 2
        while b > 180:
            b /= 2
        return b
    cols = {"drums": [feats[i]["drums_rel"] for i in ids], "body": [feats[i]["body_db"] for i in ids],
            "tempo": [tempo_drive(i) for i in ids]}
    def pct(v, arr):
        arr = np.sort(np.asarray(arr))
        return float(np.searchsorted(arr, v, side="right")) / len(arr)
    for k, i in enumerate(ids):
        drive = 0.5 * pct(cols["drums"][k], cols["drums"]) + 0.3 * pct(cols["body"][k], cols["body"]) + \
            0.2 * pct(cols["tempo"][k], cols["tempo"])
        feats[i]["drive"] = round(drive, 4)
    drives = [feats[i]["drive"] for i in ids]
    for i in ids:
        feats[i]["energy_v1"] = round(pct(feats[i]["drive"], drives), 3)
    # E2: songs without texture (no stems yet) get the median (0.5) for the texture terms
    tex = [i for i in ids if (feats[i].get("tex") or {}).keys() >= set(TEX_KEYS)]
    if len(tex) >= 50:
        tcol = {k: [feats[i]["tex"][k] for i in tex] for k in TEX_KEYS}
        def tp(i, k):
            return pct(feats[i]["tex"][k], tcol[k]) if i in tset else 0.5
        tset = set(tex)
        gro = {i: (tp(i, "gk0") + tp(i, "ac_beat") + tp(i, "kick8_frac")) / 3 for i in ids}
        gcol = [gro[i] for i in tex]
        d2 = {}
        for k, i in enumerate(ids):
            g = pct(gro[i], gcol) if i in tset else 0.5
            d2[i] = 0.3 * pct(cols["drums"][k], cols["drums"]) + 0.3 * pct(cols["body"][k], cols["body"]) +                 0.2 * tp(i, "other_mod") + 0.1 * tp(i, "voc_mod") + 0.1 * g
        dv = list(d2.values())
        for i in ids:
            feats[i]["energy_e2"] = round(pct(d2[i], dv), 3)
    on = os.environ.get("AIDJ_ENERGY2", "1" if (DATA / "energy2_on").exists() else "0") == "1"
    for i in ids:
        feats[i]["energy"] = feats[i].get("energy_e2", feats[i]["energy_v1"]) if on else feats[i]["energy_v1"]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    feats = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() and not args.all else {}
    lib = {t["i"]: t for t in load_library()}
    n = 0
    for i, t in lib.items():
        an_p, b_p = DATA / "analysis" / f"{i}.json", DATA / "stems" / str(i) / "beats.json"
        if not an_p.exists():
            continue
        stamp = max(an_p.stat().st_mtime, b_p.stat().st_mtime if b_p.exists() else 0)
        if str(i) in feats and feats[str(i)].get("stamp", 0) >= stamp:
            if "tex" not in feats[str(i)]:            # analysed before E2: texture only (~3 s)
                feats[str(i)]["tex"] = texture(DATA / "stems" / str(i), feats[str(i)].get("len") or 0)
                n += 1
            continue
        f = raw_feats(t)
        if f:
            f["stamp"] = stamp
            feats[str(i)] = f
            n += 1
    finalize(feats, lib)
    write_json(OUT, feats, compact=True)   # atomic: the live player reads this file (12-01 review)
    print(f"song features: {n} updated, {len(feats)} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
