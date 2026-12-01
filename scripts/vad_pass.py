"""Singing map v2: Silero voice-activity detection on the cached Demucs vocal stem, + lyric lines.

Why: Demucs puts chalga lead instruments (clarinet, zurna, synth solos) into the "vocals" stem, so stem
energy says "singing" through instrumental breaks (measured 2026-11-29: lyric gaps only 2-8 dB below sung
lines). Silero VAD separates voice from instrument: sung lines 91-100% voice, instrumental breaks 18-31%
(and those 18-31% turned out to be real pickups/ad-libs next to the lines).
Adds to data/analysis/<id>.json:  "voice": [[s, e], ...] singing,  "voice_g": [[s, e], ...] gaps >= 2 s.

  python vad_pass.py            # every analysed song that has no "voice" yet (fast: ~1-2 s per song)
  python vad_pass.py --redo
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, write_json  # noqa: E402

AN, STEMS = DATA / "analysis", DATA / "stems"


def vad(stem: Path) -> list[list[float]]:
    """Silero VAD on the vocal stem -> singing segments (pauses < 0.35 s bridged)."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(stem), "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, timeout=120).stdout
    v = np.frombuffer(raw, np.float32)
    ts = get_speech_timestamps(v, VadOptions(threshold=0.5, min_silence_duration_ms=300, speech_pad_ms=60,
                                             min_speech_duration_ms=250))
    return merge([[x["start"] / 16000, x["end"] / 16000] for x in ts])


def merge(segs: list[list[float]], bridge: float = 0.35) -> list[list[float]]:
    out = []
    for s, e in sorted(segs):
        if out and s <= out[-1][1] + bridge:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def est_len(text: str) -> float:
    """Rough sung length of a lyric line (~12 chars/s), for lines the VAD can't place."""
    return min(4.5, max(1.2, 0.085 * len(text or "")))


def realign(lyrics: dict, segs: list[list[float]], length: float) -> dict:
    """LRCLIB has start times only. analyze_song aligned them on the old stem-energy map, which is one
    block for many songs (instrument leakage) -> flat score -> offset -10 s, and line ends = next line's
    start, spanning instrumental breaks. Redo both on the VAD: the offset whose line starts land on
    singing (ties -> the smallest shift), and each line ends where its singing stops."""
    lines = lyrics.get("lines") or []
    if lyrics.get("src") != "lrclib" or not lines or not segs:
        return lyrics
    off0 = float(lyrics.get("offset") or 0.0)
    orig = [l["t"] - off0 for l in lines]
    hop = 0.1
    act = np.zeros(int(length / hop) + 10)
    for a, b in segs:
        act[int(a / hop):int(b / hop) + 1] = 1

    def score(off):
        idx = [int((t + off) / hop) for t in orig]
        vals = [act[i:i + 8].mean() for i in idx if 0 <= i < len(act) - 8]
        return sum(vals) / max(1, len(orig)) - 0.002 * abs(off)
    best = float(max(np.arange(-12, 12.01, 0.1), key=score))
    out = []
    for k, l in enumerate(lines):
        s_ = orig[k] + best
        nxt = orig[k + 1] + best if k + 1 < len(lines) else s_ + 8
        # the line ends where its singing stops: the VAD segment holding its start (or starting just after)
        e = next((b for a, b in segs if a - 0.5 <= s_ + 0.3 <= b or s_ <= a <= s_ + 1.5), None)
        e = min(nxt, e) if e is not None else min(nxt, s_ + est_len(l.get("text", "")))
        out.append(dict(l, t=round(s_, 2), e=round(max(e, s_ + 0.5), 2)))
    return dict(lyrics, lines=out, offset=round(best, 2), offset_old=off0, aligned="vad")


def voice(stem: Path, lyrics: dict, length: float) -> tuple[list[list[float]], dict]:
    """-> (singing segments, realigned lyrics). Lyric lines add singing only for the part the VAD can't
    contradict: a line whose start isn't on detected singing counts for its estimated length, not up to
    the next line (that used to paper over instrumental breaks)."""
    segs = vad(stem)
    lyrics = realign(lyrics or {}, segs, length)
    extra = []
    for l in (lyrics.get("lines") or []):
        on = any(a - 0.3 <= l["t"] + 0.3 <= b for a, b in segs)
        if not on:
            extra.append([l["t"], min(l["e"], l["t"] + est_len(l.get("text", "")))])
    out = merge(segs + extra)
    return [[round(s_, 2), round(min(e, length), 2)] for s_, e in out], lyrics


def gaps(segs: list[list[float]], length: float) -> list[list[float]]:
    g, prev = [], 0.0
    for s, e in segs:
        if s - prev >= 2.0:
            g.append([round(prev, 2), round(s, 2)])
        prev = max(prev, e)
    if length - prev >= 2.0:
        g.append([round(prev, 2), round(length, 2)])
    return g


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--redo", action="store_true")
    args = ap.parse_args()
    n = 0
    for p in sorted(AN.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        if "voice" in d and not args.redo and ((d.get("lyrics") or {}).get("src") != "lrclib"
                                               or (d.get("lyrics") or {}).get("aligned") == "vad"):
            continue
        stem = STEMS / str(d["id"]) / "vocals.opus"
        if not stem.exists():
            continue
        d["voice"], ly = voice(stem, d.get("lyrics") or {}, d["len"])
        if ly:
            d["lyrics"] = ly
        d["voice_g"] = gaps(d["voice"], d["len"])
        write_json(p, d, compact=True)   # atomic: the player may be loading it (12-01 review)
        n += 1
    print(f"voice maps added: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
