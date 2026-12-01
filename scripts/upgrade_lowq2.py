"""Second pass for songs still below 256 kbps (2026-11-30, host: "current song sounds so low res").

upgrade_lowq.py (11-29) searched only YouTube Music *songs* and kept 28 files at ~128k. Official music
videos also carry the Premium 256k streams (774 Opus / 141 AAC) when fetched through music.youtube.com with
the Premium cookies, so this pass searches songs AND videos.

The library is analysed now (stems, beats, lyrics timing, voice map are tied to the old file's timeline), so
a new file must line up with the old one:
  * onset-envelope cross-correlation of the first 2 minutes -> offset (10 ms resolution) + match strength
  * same recording and |offset| <= 30 ms and length within 1.5 s -> drop-in: swap the file, keep the analysis
  * same recording but shifted (video intro...)                   -> swap + re-analyse locally (GPU chain)
  * weak match                                                    -> rejected (another candidate is tried)
Old files go to data\\lowq_backup (never deleted). Songs playing / next right now are skipped (run again later).

  python upgrade_lowq2.py [--dry-run] [--ids 12 34]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, r"C:\AI-DJ\app")
import quality_scan as Q  # noqa: E402
Q_MUFFLED = 14500   # Hz, as autopilot.MUFFLED_CUT
from djcore import DATA, LIBRARY, LIBRARY_EDIT, file_lock, move_in, read_json, save_library, update_json, write_json  # noqa: E402
import server as S  # noqa: E402   (yt-dlp helpers + title matching of the request server)

BACKUP = DATA / "lowq_backup"
GPU_PY = Path(r"C:\AI-DJ\.venv-gpu\Scripts\python.exe")
SR, HOP = 22050, 220                     # 10 ms envelope frames
LOG = DATA / "upgrade_lowq2.log"


def say(msg: str):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def bitrate_kbps(f: str) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=bit_rate", "-of", "csv=p=0", f],
                       capture_output=True, text=True)
    try:
        return int(r.stdout.strip()) // 1000
    except ValueError:
        return 0


def duration(f: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def envelope(f: str, secs: float = 120) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-t", str(secs), "-i", f, "-f", "f32le", "-ac", "1",
                          "-ar", str(SR), "-"], capture_output=True).stdout
    y = np.frombuffer(raw, np.float32)
    y = y[:len(y) // HOP * HOP]
    e = np.log10((y.reshape(-1, HOP) ** 2).mean(1) + 1e-9)
    d = np.maximum(0, np.diff(e, prepend=e[0]))
    return (d - d.mean()) / (d.std() + 1e-9)


def align(old: str, new: str) -> tuple[float, float]:
    """(offset seconds: new = old shifted by this, strength: peak / typical correlation)."""
    a, b = envelope(old), envelope(new)
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    c = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)
    lag_max = int(10 / (HOP / SR))                          # +-10 s
    lags = np.r_[np.arange(0, lag_max), np.arange(-lag_max, 0)]
    vals = np.r_[c[:lag_max], c[-lag_max:]]
    k = int(np.argmax(vals))
    strength = float(vals[k] / (np.percentile(np.abs(vals), 95) + 1e-9))
    return float(lags[k] * HOP / SR), strength


def candidates(t: dict, old_len: float) -> list[tuple[str, str]]:
    q = f"{t.get('a', '')} {t.get('t', '')}"
    out, seen = [], set()
    for target in ("https://music.youtube.com/search?q=" + S.urllib.parse.quote(q) + "#songs", f"ytsearch8:{q}"):
        r = S._yt(["--flat-playlist", "--playlist-items", "1:8", "--print", "%(id)s\t%(title)s\t%(duration)s", target],
                  timeout=60)
        for ln in r.stdout.splitlines():
            vid, title, dur = (ln.split("\t") + ["", "", ""])[:3]
            if not vid or vid in seen:
                continue
            seen.add(vid)
            if dur.replace(".", "").isdigit() and abs(float(dur) - old_len) > 20:
                continue
            if max(S.match_score(q, title), S.match_score(t.get("t", ""), title)) < 0.75:
                continue
            out.append((vid, title))
    return out


def busy_ids() -> set:
    """Playing, rendered next, the next AI picks and the DJ's next songs: their clips may already be rendered
    from the old file (review: checking only at the start missed songs that became next during the 1-2 min
    search + download)."""
    st = read_json(DATA / "state.json", {}) or {}
    ids = {(st.get("decks") or {}).get(k, {}).get("id") for k in ("1", "2")} | {(st.get("next") or {}).get("id")}
    ids |= {x.get("i") for x in ((read_json(DATA / "forecast.json", {}) or {}).get("items") or [])[:3]}
    ids |= {x.get("i") for x in ((read_json(DATA / "queue.json", {}) or {}).get("up_next") or [])[:3]}
    return ids


def refresh_tags(paths: list[str], shifts: dict[int, float]):
    """After a swap: length, cues, first beat, key, energy from the new file (tag_library --only, no LLM: the
    song keeps its id and tags) and the YouTube "Most replayed" curve moved onto the new file's timeline."""
    here = Path(__file__).parent
    r = subprocess.run([sys.executable, "tag_library.py", "--only", *paths, "--no-llm", "--workers", "2"], cwd=str(here),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=0x00004000,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=1800)
    say(f"    tags refreshed: {(r.stdout.strip().splitlines() or ['?'])[-1][:120]}")
    def fn(h):
        for i, off in shifts.items():
            e = h.get(str(i)) or {}
            if e.get("pts") and abs(off) > 0.05:
                e["pts"] = [[round(float(t) + off, 2), v] for t, v in e["pts"] if float(t) + off >= 0]
                e["shifted"] = round(off, 2)
    if shifts:
        update_json(DATA / "heatmap.json", {}, fn)


def analyse(i: int):
    """Same chain as player.analyser for a re-timed file."""
    here = Path(__file__).parent
    for p in (DATA / "analysis" / f"{i}.json",):
        p.unlink(missing_ok=True)
    shutil.rmtree(DATA / "stems" / str(i), ignore_errors=True)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "AIDJ_THREADS": "2"}
    py = sys.executable
    with file_lock(DATA / "gpu_analysis", timeout=1800):    # one GPU analysis at a time (player's requests too)
        for cmd in ([str(GPU_PY), "analyze_song.py", "--gpu", "--ids", str(i)], [str(GPU_PY), "beats_local.py", "--ids", str(i)],
                    [py, "vad_pass.py"], [py, "bpm_fix.py"], [py, "song_feats.py"]):
            subprocess.run(cmd, cwd=str(here), env=env, capture_output=True, creationflags=0x00004000, timeout=900)
    return (DATA / "analysis" / f"{i}.json").exists()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from djcore import set_priority
    set_priority(0x4000)                             # below normal
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ids", nargs="*", type=int)
    args = ap.parse_args()
    raw = json.loads(LIBRARY.read_text(encoding="utf-8"))
    tracks = raw["tracks"]
    # --ids: those songs whatever their bitrate (11-30: muffled uploads - a 12 kHz brick wall - can be any kbps)
    todo = [t for t in tracks if (not args.ids or t["i"] in args.ids) and Path(t["f"]).exists()
            and (args.ids or bitrate_kbps(t["f"]) <= 200)]
    say(f"{len(todo)} songs to upgrade")
    BACKUP.mkdir(exist_ok=True)
    stats = {"drop-in": 0, "re-analysed": 0, "none": 0, "busy": 0}
    for t in todo:
        if t["i"] in busy_ids():
            say(f"  busy (playing/next): {t['a']} - {t['t']}")
            stats["busy"] += 1
            continue
        old, old_len, old_kb = t["f"], duration(t["f"]), bitrate_kbps(t["f"])
        old_cut = Q.scan({"f": old, "l": old_len}).get("cut", 0)
        done = False
        for vid, title in candidates(t, old_len)[:5]:
            fm = S._probe(f"https://music.youtube.com/watch?v={vid}")
            if abs(fm.get("dur", 0) - old_len) > 20:
                continue
            if not fm.get("fmts", set()) & S.PREMIUM and old_cut >= 17000:
                continue                     # a fine-sounding old file: only a Premium 256k stream is worth it
            with tempfile.TemporaryDirectory() as td:
                r = S._yt(["-f", "774/141/251", "-x", "--no-playlist", "-o", str(Path(td) / f"{vid}.%(ext)s"),
                           "--print", "after_move:filepath", f"https://music.youtube.com/watch?v={vid}"], timeout=300)
                paths = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().lower().endswith((".opus", ".m4a"))]
                if not paths or not Path(paths[-1]).exists():
                    continue
                new = paths[-1]
                new_len = duration(new)
                nc = Q.scan({"f": new, "l": new_len}).get("cut", 0)
                better = nc >= max(old_cut + 1500, 17000) or (old_cut >= 17000 and nc >= old_cut - 500
                                                              and bitrate_kbps(new) >= 240)
                if not better:               # 11-30: a 256k copy of the same bad upload is no upgrade
                    say(f"  {t['t']}: '{title[:40]}' {bitrate_kbps(new)}k sounds no better "
                        f"({old_cut / 1000:.1f} -> {nc / 1000:.1f} kHz) - next candidate")
                    continue
                off, strength = align(old, new)
                # a far shift needs a clearer match (review: 4.0 at +5.8 s / 4.2 at -9 s were likely other edits);
                # drop-in only within 10 ms - the player's joins crossfade 20 ms, 30 ms of stem offset would flam
                same = strength >= (5.0 if abs(off) > 3 else 4.0)
                kind = ("drop-in" if same and abs(off) <= 0.01 and abs(new_len - old_len) <= 1.5 else
                        "re-analyse" if same else "different recording")
                if kind == "different recording" and old_cut < Q_MUFFLED:
                    # the old file is a botched upload (11-30 Hangover: a 3:52 edit cut at 12 kHz vs the official
                    # 4:05 track): nothing worth keeping - the same song by title/length, analysed from scratch
                    kind = "replace"
                say(f"  {t['a']} - {t['t']}: {old_kb}k -> {bitrate_kbps(new)}k '{title[:50]}' offset {off * 1000:+.0f} ms, "
                    f"len {old_len:.1f}->{new_len:.1f}s, match {strength:.1f} => {kind}")
                if kind == "different recording" or args.dry_run:
                    if args.dry_run and kind != "different recording":
                        done = True
                        break
                    continue
                dest = Path(old).with_suffix(Path(new).suffix)
                if t["i"] in busy_ids():
                    say("    became busy (playing / next) meanwhile - skipped, run again later")
                    stats["busy"] += 1
                    done = True
                    break
                bk = BACKUP / Path(old).name
                if bk.exists():                      # never overwrite an earlier backup of the same name
                    bk = bk.with_name(f"{bk.stem}.{time.strftime('%Y%m%d-%H%M%S')}{bk.suffix}")
                try:
                    shutil.move(old, bk)
                except OSError as e:
                    say(f"    can't move the old file (in use?): {e}")
                    stats["busy"] += 1
                    done = True
                    break
                move_in(new, dest)              # not shutil.move: keeps the (admin-only) temp ACL
                with file_lock(LIBRARY_EDIT, timeout=900):      # not while tag_library is mid-save
                    raw = json.loads(LIBRARY.read_text(encoding="utf-8"))
                    for x in raw["tracks"]:
                        if x["i"] == t["i"]:
                            x["f"] = str(dest)
                    save_library(raw["tracks"])
                loud = read_json(DATA / "loudness.json", {}) or {}
                loud.pop(str(t["i"]), None)
                write_json(DATA / "loudness.json", loud, compact=True)
                if kind == "drop-in":
                    stats["drop-in"] += 1
                elif kind == "replace":              # other timeline: the old most-replayed curve / chorus marks go
                    def drop(h, k=str(t["i"])):      # returns None on purpose: update_json saves what fn returns
                        h.pop(k, None)               # (11-30 21:27: a lambda returned the popped entry = file wiped)
                    for name in ("heatmap.json", "structure.json"):
                        if (DATA / name).exists():
                            update_json(DATA / name, {}, drop)
                    ok = analyse(t["i"])
                    say(f"    replaced + analysed from scratch: {'ok' if ok else 'FAILED'}")
                    stats["re-analysed"] += 1
                    refresh_tags([str(dest)], {})
                    done = True
                    break
                else:
                    ok = analyse(t["i"])
                    say(f"    re-analysed: {'ok' if ok else 'FAILED (Colab conveyor can redo it)'}")
                    stats["re-analysed"] += 1
                refresh_tags([str(dest)], {} if kind == "drop-in" else {t["i"]: off})
                done = True
                break
        if not done:
            say(f"  no 256k version found: {t['a']} - {t['t']}")
            stats["none"] += 1
    say(f"summary: {stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
