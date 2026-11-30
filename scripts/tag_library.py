"""Acoustic analysis + DeepSeek mood tagging -> C:\\AI-DJ\\data\\library.json

  python tag_library.py                # analyze new/changed files, tag untagged ones
  python tag_library.py --retag        # re-run DeepSeek on every track
  python tag_library.py --no-llm       # analysis only
  python tag_library.py --workers 6

Per track: BPM, Camelot key, energy, first downbeat, drop_sec (hotcue 1: first
sustained high-energy section, snapped to a 4-bar phrase) and outro_sec
(hotcue 2: end of the last high-energy section, snapped to a 4-bar phrase).
Also writes a unique search token (aidjNNNNN) into each file's comment tag so
the autopilot can find the exact track through Mixxx's library search.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("NUMBA_NUM_THREADS", "1")

sys.path.insert(0, str(Path(__file__).parent))
from djcore import (POP_BUCKET, POP_SUBDIR, ANALYSIS_CACHE, AUDIO_EXT, BUCKETS, MUSIC, SPOTDL_STATE,  # noqa: E402
                    load_env_file, load_library_raw as load_library, read_json, save_library, search_token, write_json)

SR = 22050
HOP = 512

# ---------------------------------------------------------------- audio analysis

def decode(path: str, sr: int = SR):
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"]
    out = subprocess.run(cmd, capture_output=True, timeout=180).stdout
    return np.frombuffer(out, dtype=np.float32).copy()


_MAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MIN = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
# Camelot numbers indexed by pitch class (C=0 .. B=11)
_CAM_MAJ = [8, 3, 10, 5, 12, 7, 2, 9, 4, 11, 6, 1]
_CAM_MIN = [5, 12, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10]


def camelot(y) -> str:
    import librosa
    import numpy as np
    seg = y[: SR * 150]
    chroma = librosa.feature.chroma_cqt(y=librosa.effects.harmonic(seg), sr=SR, hop_length=HOP * 4)
    prof = chroma.mean(axis=1)
    best, name = -2.0, "?"
    for pc in range(12):
        for prof_ref, cam, letter in ((_MAJ, _CAM_MAJ, "B"), (_MIN, _CAM_MIN, "A")):
            r = np.corrcoef(prof, np.roll(prof_ref, pc))[0, 1]
            if r > best:
                best, name = r, f"{cam[pc]}{letter}"
    return name


def analyze(path: str) -> dict:
    import librosa
    import numpy as np

    y = decode(path)
    if y.size < SR * 20:
        raise ValueError("too short / undecodable")
    dur = y.size / SR

    oenv = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    tempo, beats = librosa.beat.beat_track(onset_envelope=oenv, sr=SR, hop_length=HOP, start_bpm=110, units="frames")
    bpm = float(np.atleast_1d(tempo)[0])
    if len(beats) > 16:  # least-squares fit over all beats: sub-frame accurate period
        bt = librosa.frames_to_time(beats, sr=SR, hop_length=HOP)
        period = float(np.polyfit(np.arange(len(bt)), bt, 1)[0])
        ibi = float(np.median(np.diff(bt)))
        bpm = 60.0 / (period if abs(period - ibi) / ibi < 0.08 else ibi)  # fit is skewed by dropped beats
    while bpm < 78:
        bpm *= 2
    while bpm > 165:
        bpm /= 2
    btimes = librosa.frames_to_time(beats, sr=SR, hop_length=HOP)

    # downbeat phase: which of the 4 beat positions carries the most onset energy
    if len(beats) >= 16:
        strength = oenv[np.minimum(beats, len(oenv) - 1)]
        phase = int(np.argmax([strength[p::4].sum() for p in range(4)]))
    else:
        phase = 0
    bars = btimes[phase::4]
    phrases = bars[::4] if len(bars) >= 8 else bars  # 4-bar (16-beat) phrase starts

    # smoothed loudness curve (~2 s)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    win = max(1, int(2.0 * SR / HOP))
    sm = np.convolve(rms, np.ones(win) / win, mode="same")
    t = librosa.frames_to_time(np.arange(len(sm)), sr=SR, hop_length=HOP)
    hi = np.percentile(sm, 75)
    loud = sm >= 0.85 * hi
    db = float(20 * np.log10(np.mean(rms) + 1e-9))

    def snap(x: float, direction: str) -> float:
        if len(phrases) == 0:
            return x
        if direction == "down":
            c = phrases[phrases <= x + 0.15]
            return float(c[-1]) if len(c) else float(phrases[0])
        if direction == "up":
            c = phrases[phrases >= x - 0.15]
            return float(c[0]) if len(c) else float(phrases[-1])
        return float(phrases[np.argmin(np.abs(phrases - x))])

    # drop: first moment the track stays loud for >= 8 s
    need = int(8.0 * SR / HOP)
    drop = None
    run = 0
    for i, v in enumerate(loud):
        run = run + 1 if v else 0
        if run >= need:
            drop = t[i - need + 1]
            break
    if drop is None or drop > min(100, dur * 0.5):
        drop = min(30.0, dur * 0.2)
    drop = snap(drop, "near")

    # outro: end of the last loud stretch, snapped down to a phrase start
    idx = np.where(loud)[0]
    last_loud = t[idx[-1]] if len(idx) else dur * 0.85
    outro = snap(min(last_loud, dur - 10), "down")
    beat_len = 60.0 / bpm
    if outro < drop + 45 or outro > dur - 8 * beat_len:
        outro = snap(max(drop + 45, dur - 32 * beat_len), "down")
    outro = float(min(outro, dur - 8 * beat_len))

    return {
        "b": round(bpm, 2),
        "k": camelot(y),
        "db": round(db, 2),
        "g": round(float(btimes[phase]) if len(btimes) else 0.0, 3),
        "d": round(float(drop), 2),
        "o": round(float(outro), 2),
        "l": round(dur, 2),
    }


def _analyze_job(path: str):
    try:
        return path, analyze(path), None
    except Exception as e:  # noqa: BLE001
        return path, None, f"{type(e).__name__}: {e}"


# ---------------------------------------------------------------- metadata

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def file_meta(path: Path) -> tuple[str, str]:
    try:
        from mutagen import File
        mf = File(path, easy=True)
        if mf and mf.tags:
            a = (mf.tags.get("artist") or [""])[0]
            t = (mf.tags.get("title") or [""])[0]
            if a or t:
                return a, t
    except Exception:  # noqa: BLE001
        pass
    stem = path.stem
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        return a.strip(), t.strip()
    return "", stem


def write_token(path: Path, token: str) -> bool:
    """Put the search token in the comment tag (keeps any existing comment)."""
    try:
        ext = path.suffix.lower()
        if ext in (".m4a", ".aac", ".mp4"):
            from mutagen.mp4 import MP4
            f = MP4(path)
            cur = (f.tags or {}).get("\xa9cmt", [""])
            cur = cur[0] if cur else ""
            if token in cur:
                return True
            f["\xa9cmt"] = [f"{token} {cur}".strip()]
            f.save()
        elif ext == ".mp3":
            from mutagen.id3 import COMM, ID3, ID3NoHeaderError
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            cur = " ".join(str(c) for c in tags.getall("COMM"))
            if token in cur:
                return True
            tags.delall("COMM")
            tags.add(COMM(encoding=3, lang="eng", desc="", text=f"{token} {cur}".strip()))
            tags.save(path)
        else:
            from mutagen import File
            f = File(path)
            if f is None:
                return False
            cur = (f.get("comment") or [""])[0]
            if token in cur:
                return True
            f["comment"] = [f"{token} {cur}".strip()]
            f.save()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  ! could not tag {path.name}: {e}")
        return False


def spotify_meta() -> dict[str, dict]:
    """popularity / year from spotdl's state file, keyed by normalized 'artist title'."""
    out = {}
    songs = []
    for f in sorted(SPOTDL_STATE.parent.glob("*.spotdl")):  # every synced playlist
        d = read_json(f, None)
        songs += (d.get("songs", []) if isinstance(d, dict) else d) or []
    for s in songs:
        try:
            key = norm(f"{s.get('artist', '')} {s.get('name', '')}")
            out[key] = {"sp": s.get("popularity"), "yr": str(s.get("year") or s.get("date") or "")[:4]}
        except AttributeError:
            continue
    return out


# ---------------------------------------------------------------- DeepSeek

SYSTEM = """You are a veteran Bulgarian chalga / Balkan club DJ (chalgoteka, Payner-era to today).
Classify each track for a club night. Reply ONLY with json like:
{"r":[{"i":12,"m":"K","p":9,"y":"2000s","v":"k"}]}
m bucket: W=Warmup_PopFolk (mid-tempo, melodic, early night), C=Modern_Club_Bangers (4/4 club pop-folk, high energy),
R=Retro_2000s_Singalongs (classic hits everyone sings), K=Heavy_Kyuchek (kyuchek/oriental, darbuka, 9/8 or 2/4 feel, peak dancing),
L=LateNight_Emotional (ballads, slow, heartbreak).
P=WhiteGirl_Pop: rows marked [pop] are international/English pop singalongs - always m=P; rate p by how big a singalong it is for a young Bulgarian party crowd.
p popularity 1-10: 10 = massive anthem every Bulgarian club plays/sings (Azis, Galena, Preslava, Andrea, Emilia hits); 1 = obscure.
y era: 2000s, 2010s or 2020s (use the release year if given, else your knowledge).
v feel: "k" for kyuchek/odd-meter/oriental groove, "4" for straight 4/4.
Use bpm/energy as hints: kyuchek ~85-105 bpm, club ~118-130, ballads slow and low energy.
Return one object per input id, same ids."""


def _claude_exe() -> str | None:
    import shutil
    p = Path.home() / ".local" / "bin" / "claude.exe"
    return str(p) if p.exists() else shutil.which("claude")


def _ask_claude(user: str, model: str) -> str:
    """One headless Claude Code call on your subscription (no API key). Runs in a temp dir so no
    CLAUDE.md / project context is loaded - keeps each batch cheap."""
    import tempfile
    exe = _claude_exe()
    if not exe:
        raise RuntimeError("claude CLI not found")
    prompt = SYSTEM + "\n\nOutput ONLY the json object, no prose, no code fences.\n\n" + user
    out = subprocess.run([exe, "-p", "--model", model, "--output-format", "text"], input=prompt,
                         capture_output=True, text=True, encoding="utf-8", timeout=300,
                         cwd=tempfile.gettempdir())
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout)[-300:])
    txt = out.stdout
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise RuntimeError("no json in reply: " + txt[:200])
    return m.group(0)


def is_pop(t: dict) -> bool:
    return POP_SUBDIR.lower() in [x.lower() for x in Path(t.get("f", "")).parts[:-1]]


def classify(tracks: list[dict], model: str, batch: int = 40) -> dict[int, dict]:
    """provider: Claude subscription via `claude -p` (default) or DeepSeek API if --llm deepseek."""
    provider = os.environ.get("AIDJ_LLM", "claude")
    client = None
    if provider == "deepseek":
        from openai import OpenAI
        key = os.environ.get("DEEPSEEK_API_KEY")
        if not key:
            print("! DEEPSEEK_API_KEY not set - skipping mood tagging")
            return {}
        client = OpenAI(api_key=key, base_url="https://api.deepseek.com")
    elif not _claude_exe():
        print("! claude CLI not found - skipping mood tagging")
        return {}
    else:
        batch = 60  # fewer, larger calls = less subscription usage
    results: dict[int, dict] = {}
    for start in range(0, len(tracks), batch):
        chunk = tracks[start:start + batch]
        lines = "\n".join(
            f"{t['i']}|{t.get('a', '')}|{t.get('t', '')}|bpm {t.get('b', 0):.0f}|energy {t.get('e', 0):.2f}"
            f"|{int(t.get('l', 0))}s|{t.get('_yr', '')}|spotify_pop {t.get('_sp', '')}"
            + ("|[pop]" if is_pop(t) else "")
            for t in chunk
        )
        for attempt in range(4):
            try:
                user = "id|artist|title|bpm|energy|length|year|spotify_pop\n" + lines
                if client is None:
                    content = _ask_claude(user, model)
                else:
                    r = client.chat.completions.create(
                        model=model,
                        messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                        response_format={"type": "json_object"},
                        max_tokens=4000,
                        temperature=0.2,
                        extra_body={"thinking": {"type": "disabled"}},
                    )
                    content = r.choices[0].message.content or ""
                data = json.loads(content)
                for row in data.get("r", []):
                    try:
                        i = int(row["i"])
                    except (KeyError, ValueError, TypeError):
                        continue
                    m = str(row.get("m", "")).upper()[:1]
                    results[i] = {
                        "m": m if m in BUCKETS else "W",
                        "p": max(1, min(10, int(row.get("p", 5)))),
                        "y": row.get("y") if row.get("y") in ("2000s", "2010s", "2020s") else "2010s",
                        "v": "k" if str(row.get("v", "4")).lower().startswith("k") else "4",
                    }
                print(f"  tagged {min(start + batch, len(tracks))}/{len(tracks)}")
                break
            except Exception as e:  # noqa: BLE001
                wait = 2 ** attempt * 3
                print(f"  ! DeepSeek batch failed ({e}); retry in {wait}s")
                time.sleep(wait)
    return results


# ---------------------------------------------------------------- main

def collect_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in AUDIO_EXT and p.is_file())


def main() -> int:
    load_env_file()
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(MUSIC))
    ap.add_argument("--workers", type=int, default=min(8, max(1, (os.cpu_count() or 8) - 2)))  # ~0.7 GB each
    ap.add_argument("--retag", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--llm", choices=["claude", "deepseek"], default=os.environ.get("AIDJ_LLM", "claude"),
                    help="claude = your Claude subscription via `claude -p` (default); deepseek = API key")
    ap.add_argument("--model", default=None, help="default: sonnet (claude) / deepseek-flash (deepseek)")
    ap.add_argument("--only", nargs="*", help="analyze just these files (used by the request pipeline)")
    args = ap.parse_args()

    os.environ["AIDJ_LLM"] = args.llm
    args.model = args.model or ("sonnet" if args.llm == "claude" else "deepseek-flash")
    files = [Path(p) for p in args.only] if args.only else collect_files(Path(args.root))
    cache: dict = read_json(ANALYSIS_CACHE, {}) or {}
    tracks = {t["f"]: t for t in load_library()}
    next_id = max([t["i"] for t in tracks.values()] + [0]) + 1

    # 1) acoustic analysis (cached by path + mtime + size)
    todo = []
    for p in files:
        st = p.stat()
        sig = f"{int(st.st_mtime)}:{st.st_size}"
        c = cache.get(str(p))
        if not c or c.get("sig") != sig:
            todo.append(str(p))
    print(f"{len(files)} files, {len(todo)} need analysis ({args.workers} workers)")
    if todo:
        t0 = time.time()
        done, total = 0, len(todo)
        # librosa occasionally hangs forever on one file (seen 2026-11-29: a worker stuck 30 min on a
        # 4-min track). Stall guard: if nothing finishes for STALL s, save, kill the pool, retry the
        # files that were in flight once; a file that stalls twice is skipped (left out of library.json).
        STALL = 300
        pending, strikes, skipped = list(todo), {}, []
        while pending:
            ex = ProcessPoolExecutor(max_workers=args.workers)
            futs = {ex.submit(_analyze_job, p): p for p in pending}
            left = set(futs)
            while left:
                fin, left = wait(left, timeout=STALL, return_when=FIRST_COMPLETED)
                if not fin:
                    break
                for fut in fin:
                    path, res, err = fut.result()
                    done += 1
                    if res:
                        st = Path(path).stat()
                        res["sig"] = f"{int(st.st_mtime)}:{st.st_size}"
                        cache[path] = res
                    else:
                        print(f"  ! {Path(path).name}: {err}")
                    if done % 25 == 0 or done == total:
                        rate = done / max(1e-6, time.time() - t0)
                        print(f"  analyzed {done}/{total}  ({rate:.1f}/s, ~{(total - done) / max(rate, 1e-6) / 60:.0f} min left)")
                        write_json(ANALYSIS_CACHE, cache, compact=True)
            if not left:
                ex.shutdown()
                break
            write_json(ANALYSIS_CACHE, cache, compact=True)
            stuck = [futs[f] for f in left if f.running()]
            for p in stuck:
                strikes[p] = strikes.get(p, 0) + 1
            bad = [p for p in stuck if strikes[p] >= 2]
            skipped += bad
            print(f"  ! analysis stalled {STALL}s on: {', '.join(Path(p).name for p in stuck)}"
                  f"{' - skipping ' + str(len(bad)) if bad else ' - retrying'}")
            for proc in list((ex._processes or {}).values()):  # no public API to kill a hung worker
                proc.kill()
            ex.shutdown(wait=False, cancel_futures=True)
            pending = [futs[f] for f in left if futs[f] not in bad]
        write_json(ANALYSIS_CACHE, cache, compact=True)
        if skipped:
            print(f"  skipped (analysis hangs): {', '.join(Path(p).name for p in skipped)}")

    # 2) merge into library entries
    spm = spotify_meta()
    alive = set()
    for p in files:
        c = cache.get(str(p))
        if not c:
            continue
        key = str(p)
        alive.add(key)
        t = tracks.get(key)
        if t is None:
            a, ti = file_meta(p)
            t = {"i": next_id, "a": a, "t": ti, "f": key}
            next_id += 1
            tracks[key] = t
        t.update({k: c[k] for k in ("b", "k", "g", "d", "o", "l")})
        t["_db"] = c["db"]
        sm = spm.get(norm(f"{t.get('a', '')} {t.get('t', '')}"), {})
        t["_sp"], t["_yr"] = sm.get("sp", ""), sm.get("yr", "")
    if not args.only:  # drop entries whose files vanished
        tracks = {k: v for k, v in tracks.items() if k in alive or Path(k).exists()}

    # energy: loudness percentile rank across the library (0..1)
    # rank against every analysed file (the cache), not only this run's files: a request analysed alone
    # (--only) always got e = 0.0 (found 2026-11-30)
    vals = (sorted(c["db"] for c in cache.values() if isinstance(c, dict) and c.get("db") is not None)
            or sorted(t["_db"] for t in tracks.values() if "_db" in t))
    for t in tracks.values():
        if "_db" in t and vals:
            import bisect
            t["e"] = round(bisect.bisect_left(vals, t["_db"]) / max(1, len(vals) - 1), 2)

    # 3) DeepSeek mood tagging
    need = [t for t in tracks.values() if args.retag or "m" not in t]
    if need and not args.no_llm:
        print(f"{args.llm} ({args.model}): tagging {len(need)} tracks")
        res = classify(need, args.model)
        for t in need:
            if t["i"] in res:
                t.update(res[t["i"]])
    for t in tracks.values():  # folder decides the block, whatever the LLM said
        if is_pop(t):
            t["m"] = POP_BUCKET
        elif t.get("m") == POP_BUCKET:
            t["m"] = "C"

    # 4) search tokens into file tags, cleanup, save
    tagged = 0
    only = {str(Path(x)) for x in args.only} if args.only else None
    for t in tracks.values():
        # --only (request pipeline): tag just the new files - rewriting every untagged file touched files
        # upgrade_lowq2 had just swapped in, possibly the one ffmpeg was streaming (review)
        if only is not None and t["f"] not in only:
            continue
        if write_token(Path(t["f"]), search_token(t["i"])):
            tagged += 1
            c = cache.get(t["f"])
            if c:  # tagging changes mtime; keep the cache valid
                st = Path(t["f"]).stat()
                c["sig"] = f"{int(st.st_mtime)}:{st.st_size}"
        for k in ("_db", "_sp", "_yr"):
            t.pop(k, None)
    save_library(list(tracks.values()))
    write_json(ANALYSIS_CACHE, cache, compact=True)
    by = {}
    for t in tracks.values():
        by[t.get("m", "?")] = by.get(t.get("m", "?"), 0) + 1
    print(f"library.json: {len(tracks)} tracks, buckets {by}, search tokens ok on {tagged}")
    return 0


if __name__ == "__main__":
    # one library edit at a time: two requests within a minute got the same new id and the later save dropped
    # the earlier song; a stale save also undid upgrade_lowq2's file swaps (review 2026-11-30)
    from djcore import LIBRARY_EDIT, file_lock
    with file_lock(LIBRARY_EDIT, timeout=900):
        sys.exit(main())
