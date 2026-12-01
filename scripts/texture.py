"""Stem texture features for energy E2 (song_feats.finalize). From the 12-01 energy study (data/wip_energy, Opus;
REPORT in docs/HISTORY.md 12-01): loud modern ballads are drummed and mastered like club tracks, so drums + loudness
can't tell them apart; what does is ARTICULATION: sustained pads/strings and legato singing vs choppy riffs.

  other_mod   mean |frame-to-frame dB change| of the 'other' stem (46 ms frames): low = pads, high = riffs
  voc_mod     same on the vocal stem: low = legato, high = punchy singing
  gk0         kick onset strength on the beat (vs its mean)
  ac_beat     drum-onset autocorrelation at the beat lag: how steady the pulse is
  kick8_frac  share of 8th-note slots with a kick
Middle 60 % of the song (20-80 %), 22.05 kHz mono. ~2-4 s per song."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

SR, NFFT, HOP = 22050, 1024, 256
FPS = SR / HOP
KEYS = ("other_mod", "voc_mod", "gk0", "ac_beat", "kick8_frac")


def _dec(p: Path, ss: float, t: float) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{ss:.2f}", "-t", f"{t:.2f}", "-i", str(p),
                          "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"], capture_output=True, timeout=120).stdout
    return np.frombuffer(raw, np.float32)


def _pow(y: np.ndarray) -> np.ndarray:
    import librosa
    return np.abs(librosa.stft(y, n_fft=NFFT, hop_length=HOP, center=True)) ** 2


def _onset_env(e: np.ndarray) -> np.ndarray:
    db = 10 * np.log10(e + 1e-10)
    return np.maximum(np.diff(db, prepend=db[0]), 0)


def texture(stem_dir: Path, length: float) -> dict | None:
    """The five E2 inputs, or None (no stems / too short / error)."""
    try:
        if not (stem_dir / "drums.opus").exists() or not length:
            return None
        ss, t = 0.2 * length, 0.6 * length
        st = {k: _dec(stem_dir / f"{k}.opus", ss, t) for k in ("drums", "bass", "other", "vocals")}
        n = min(len(v) for v in st.values())
        if n < SR * 20:
            return None
        Sd, So, Sv = (_pow(st[k][:n]) for k in ("drums", "other", "vocals"))
        f = np.fft.rfftfreq(NFFT, 1 / SR)
        ek = _onset_env(Sd[(f >= 30) & (f < 150)].sum(axis=0))      # kick band
        ed = _onset_env(Sd.sum(axis=0))                              # all drums
        r = {}
        odb = 10 * np.log10(So.sum(axis=0) + 1e-10)
        vdb = 10 * np.log10(Sv.sum(axis=0) + 1e-10)
        r["other_mod"] = float(np.mean(np.abs(np.diff(odb))))
        r["voc_mod"] = float(np.mean(np.abs(np.diff(vdb))))
        bj = json.loads((stem_dir / "beats.json").read_text(encoding="utf-8")) if (stem_dir / "beats.json").exists() else {}
        dur = n / SR
        beats = np.array([b for b in bj.get("beats", []) if ss <= b <= ss + dur])
        if len(beats) > 16:
            ibi = float(np.median(np.diff(beats)))
            w = int(0.025 * FPS)
            on = [ek[c - w:c + w + 1].max() for a, b in zip(beats[:-1], beats[1:]) if 0.2 < b - a <= 1.5
                  for c in [int(round((a - ss) * FPS))] if w <= c < len(ek) - w]
            r["gk0"] = float(np.mean(on)) / (ek.mean() + 1e-9) if on else 0.0
            thr, w8, hits = np.percentile(ek, 90), int(0.03 * FPS), []
            for a, b in zip(beats[:-1], beats[1:]):
                for fr in (0.0, 0.5):
                    c = int(round((a + fr * (b - a) - ss) * FPS))
                    if w8 <= c < len(ek) - w8:
                        hits.append(ek[c - w8:c + w8 + 1].max() > thr)
            r["kick8_frac"] = float(np.mean(hits)) if hits else 0.0
            x = ed - ed.mean()
            ac = np.correlate(x, x, "full")[len(x) - 1:]
            ac = ac / (ac[0] + 1e-9)
            lb = int(round(ibi * FPS))
            r["ac_beat"] = float(ac[lb - 2:lb + 3].max()) if lb + 3 < len(ac) else 0.0
        return {k: round(float(v), 4) for k, v in r.items()}
    except Exception:  # noqa: BLE001
        return None
