"""New audio files in a music folder -> library + full local analysis, so the live player can use them.

  python import_folder.py --dir C:\\Music\\Chalga\\WhiteGirl [--llm deepseek] [--dry-run]

1. tag_library.py --only <files not in library.json yet> (the folder decides the bucket: WhiteGirl = P;
   DeepSeek rates popularity/era; holds the library edit lock)
2. per new song, the same chain as player.analyser: GPU Demucs + lyrics (analyze_song --gpu), beat_this
   (beats_local), voice map (vad_pass), real tempo (bpm_fix), features (song_feats) - one GPU analysis at a time
   (file_lock data/gpu_analysis, shared with the player and upgrade_lowq2), below-normal priority.
Safe to re-run after an interruption (not while another import runs): it also analyses the folder's songs that
are in the library but not analysed yet, and finishes the language and quality checks.
The live player picks up each song once it is ready (refresh_lib), no restart. Log: data/import_folder.log
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, file_lock, load_library, read_json  # noqa: E402

GPU_PY = Path(r"C:\AI-DJ\.venv-gpu\Scripts\python.exe")
AUDIO = (".opus", ".m4a", ".mp3", ".webm", ".ogg", ".flac", ".wav")
LOG = DATA / "import_folder.log"


def say(msg: str):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(cmd: list[str], timeout: int = 1800) -> int:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "AIDJ_THREADS": "2"}
    with open(LOG, "a", encoding="utf-8") as log:
        r = subprocess.run(cmd, cwd=str(Path(__file__).parent), stdout=log, stderr=subprocess.STDOUT, env=env,
                           creationflags=0x00004000, timeout=timeout)
    if r.returncode != 0:
        # 2026-12-01: a killed child showed only as "FAILED in 4s" with nothing in the log. Windows codes in hex
        # too: 0xC000013A = Ctrl+C / console closed, 0xC0000005 = crash, 1 = a Python error (traceback above)
        say(f"  {Path(cmd[1]).name if len(cmd) > 1 else cmd[0]} rc={r.returncode} (0x{r.returncode & 0xFFFFFFFF:08X})")
    return r.returncode


def analysed(i: int) -> bool:
    return (DATA / "analysis" / f"{i}.json").exists() and (DATA / "stems" / str(i) / "beats.json").exists()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--llm", default="deepseek")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    known = {str(Path(t["f"])) for t in load_library()}
    files = sorted(str(p) for p in Path(args.dir).iterdir() if p.suffix.lower() in AUDIO and str(p) not in known)
    here = [t["i"] for t in load_library() if Path(t["f"]).parent == Path(args.dir)]
    pending = [i for i in here if not analysed(i)]        # an interrupted import left these unanalysed
    say(f"{len(files)} new files in {args.dir}, {len(pending)} in the library but not analysed")
    if args.dry_run:
        for f in files[:20]:
            print("  ", Path(f).name)
        return 0
    for k in range(0, len(files), 40):                 # tag in chunks: a failure costs one chunk, not all
        chunk = files[k:k + 40]
        rc = run([sys.executable, "tag_library.py", "--only", *chunk, "--llm", args.llm, "--workers", "2"])
        say(f"tagged {k + len(chunk)}/{len(files)} (rc {rc})")
    lib = {str(Path(t["f"])): t for t in load_library()}
    ids = pending + [lib[f]["i"] for f in files if f in lib]
    run([sys.executable, "lang_tag.py"])          # before any song is ready: untagged WhiteGirl songs count as English
    say(f"{len(ids)} in the library; analysing on the GPU one by one")
    py = sys.executable
    for n, i in enumerate(ids, 1):
        t0 = time.time()
        if analysed(i):
            continue
        with file_lock(DATA / "gpu_analysis", timeout=3600):
            run([str(GPU_PY), "analyze_song.py", "--gpu", "--ids", str(i)])
            run([str(GPU_PY), "beats_local.py", "--ids", str(i)])
        for cmd in ([py, "vad_pass.py"], [py, "bpm_fix.py"], [py, "song_feats.py"]):
            run(cmd)                                  # incremental; before the player can plan it with a wrong tempo
        ok = (DATA / "analysis" / f"{i}.json").exists()
        say(f"  {n}/{len(ids)} id {i} {'ok' if ok else 'FAILED'} in {time.time() - t0:.0f}s")
    scanned = read_json(DATA / "quality_scan.json", {}) or {}
    todo = sorted(set(ids) | {i for i in here if str(i) not in scanned})
    if todo:
        run([py, "quality_scan.py", "--ids", *map(str, todo)])   # muffled uploads -> no AI picks until upgraded
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
