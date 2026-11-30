"""Conveyor from the Colab GPU: moves finished song parts from the Drive folder into data/stems/<id>/,
then runs the fast rest of the analysis (analyze_song.py reuses existing stems), and the voice map.

  python colab_pull.py            # loops until the notebook reports everything done
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA  # noqa: E402

SRC = Path(r"H:\My Drive\AI-DJ-colab\stems")
DST = DATA / "stems"
PY = sys.executable
DRIVE = SRC.parent
QUIET = {**os.environ, "AIDJ_THREADS": "2", "OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2",
         "AIDJ_PRIORITY": "idle", "PYTHONIOENCODING": "utf-8"}     # overnight: laptop must stay silent
IDLE = 0x00000040 if os.name == "nt" else 0                        # IDLE_PRIORITY_CLASS


def run_quiet(args: list[str], capture: bool = False):
    return subprocess.run([PY, *args], cwd=Path(__file__).parent, env=QUIET, creationflags=IDLE,
                          capture_output=capture)


def orphans(limit: int = 20) -> list[str]:
    """Songs whose 4 stems are here but the analysis never finished (a killed run, a stale lock)."""
    out = []
    for d in DST.iterdir():
        if d.name.startswith(".") or not d.is_dir() or (DATA / "analysis" / f"{d.name}.json").exists():
            continue
        lock = DATA / "analysis" / f"{d.name}.lock"
        if lock.exists() and time.time() - lock.stat().st_mtime < 900:
            continue
        if all((d / f"{k}.opus").exists() for k in PARTS):
            lock.unlink(missing_ok=True)
            out.append(d.name)
        if len(out) >= limit:
            break
    return out


def upload_new() -> int:
    """Library songs that Colab has never seen (guest requests downloaded tonight): copy the file into the
    Drive music folder as <id><ext>; the running notebook picks it up. Only a file copy on the laptop."""
    try:
        lib = json.loads((DATA / "library.json").read_text(encoding="utf-8"))
        lib = lib.get("tracks", lib) if isinstance(lib, dict) else lib
        music, done = DRIVE / "music", DRIVE / "done"
        have = {p.stem for p in music.iterdir()} | {p.name for p in done.iterdir()}
        n, new_meta = 0, {}
        for t in lib:
            i = str(t["i"])
            if i in have or (DST / i / "vocals.opus").exists() or (DATA / "analysis" / f"{i}.json").exists():
                continue
            f = Path(t["f"])
            if f.exists():
                new_meta[i] = {"a": t.get("a", ""), "t": t.get("t", ""), "foreign": False}
                shutil.copy2(f, music / f"{i}{f.suffix}")
                print(f"  uploaded {i} {f.name[:60]} for Colab", flush=True)
                n += 1
        if new_meta:   # artist/title for the notebook's LRCLIB lookup (synced lyrics; else only Whisper)
            mf = DRIVE / "meta.json"
            meta = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {}
            meta.update(new_meta)
            tmp = mf.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, mf)
        return n
    except OSError as e:
        print(f"  upload: {e}", flush=True)
        return 0
PARTS = ("vocals", "drums", "bass", "other")


def ready() -> list[str]:
    out = []
    for d in SRC.iterdir() if SRC.exists() else []:
        if d.is_dir() and not d.name.startswith(".") and all((d / f"{k}.opus").exists() for k in PARTS):
            out.append(d.name)
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    total, idle, last_up = 0, 0, 0.0
    while True:
        if time.time() - last_up > 300:
            upload_new()
            last_up = time.time()
        ids = ready()
        moved = orphans()
        for i in ids:
            src, dst = SRC / i, DST / i
            try:
                if (DATA / "analysis" / f"{i}.json").exists() and (DST / i).exists():
                    for extra in src.glob("*.json"):              # backfill: only add beats/lyrics data
                        if not (DST / i / extra.name).exists():
                            shutil.copy2(extra, DST / i / extra.name)
                    print(f"  {i}: added {', '.join(x.stem for x in src.glob('*.json'))}", flush=True)
                elif not (DATA / "analysis" / f"{i}.json").exists():
                    tmp = DST / f".{i}.part"
                    shutil.rmtree(tmp, ignore_errors=True)
                    shutil.copytree(src, tmp)                    # downloads from Drive
                    shutil.rmtree(dst, ignore_errors=True)
                    tmp.rename(dst)
                    moved.append(i)
                shutil.rmtree(src)                               # frees the Drive space
            except OSError as e:
                print(f"  {i}: {e}", flush=True)
        if moved:
            idle = 0
            run_quiet(["analyze_song.py", "--ids", *moved])     # one process, 2 threads, idle priority (silent)
            run_quiet(["vad_pass.py"], capture=True)
            run_quiet(["bpm_fix.py"], capture=True)              # real tempos (beat_this)
            run_quiet(["song_feats.py"], capture=True)           # energy/flow
            total += len(moved)
            print(f"{time.strftime('%H:%M')} pulled {len(moved)} (total {total})", flush=True)
        else:
            idle += 1
            if idle > 120 and (SRC.parent / "ALL_UPLOADED").exists() and not any(SRC.iterdir()):
                break
            time.sleep(30)
    print("conveyor finished", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
