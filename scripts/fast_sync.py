"""Fast playlist download: spotdl finds the YouTube Music track, yt-dlp fetches the best premium stream.

Why not plain `spotdl sync/download`:
  * it re-fetches full Spotify metadata for EVERY song before downloading anything (hours on the shared
    keys) - here the playlist is read once (~13 paged calls);
  * it saves one output format only, so mixing Opus and AAC sources means re-encoding - here each song
    keeps its original stream: Opus 256 (itag 774) > AAC 256 (141) > Opus ~160 (251) > AAC 128 (140).

YouTube rate-limits the *account* (cookies) after too many videos/hour, and the block is intermittent,
so requests are paced and YouTube's own "rate-limited" errors are counted per chunk -> pause + requeue.

Run with the global Python 3.12 that has spotdl (sync_playlist.py does this for you):
  py -3.12 fast_sync.py <playlist url> <out dir> <save file .spotdl> [--threads 2] [--cookies f]
  ... --redo-aac   replace existing AAC-256 .m4a files with Opus 256 where offered (originals backed up)
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from djcore import move_in


class _Tee:
    """Counts YouTube rate-limit messages written by yt-dlp/spotdl (they go to stderr)."""
    def __init__(self, stream):
        self.stream, self.hits = stream, 0

    def write(self, x):
        if "rate-limited" in x or "try again later" in x:
            self.hits += 1
        return self.stream.write(x)

    def __getattr__(self, name):
        return getattr(self.stream, name)


_TEE = _Tee(sys.stderr)
sys.stderr = _TEE  # before spotdl/yt-dlp import, so their loggers and consoles write through it

import yt_dlp  # noqa: E402
from mutagen import File as MFile  # noqa: E402
from spotdl import Spotdl  # noqa: E402
from spotdl.types.playlist import Playlist  # noqa: E402
from spotdl.utils.config import DEFAULT_CONFIG  # noqa: E402

FORMAT_CHAIN = "774/141/251/140/bestaudio"
CHUNK = 20
LIMIT_HITS = 3
MAX_PAUSES = 10
BACKUP = Path(r"C:\AI-DJ\data\lowq_backup")
# yt-dlp wiki: accounts are limited to ~2000 videos/h, ~4000 webpage/player requests/h (default settings).
# A song costs ~4-5 such requests, and we got blocked at ~960 songs/h. 450/h ~= 2000 requests/h, half the limit.
PER_HOUR = 450
_lock = threading.Lock()
_slot_lock = threading.Lock()
_next_slot = [0.0]


def wait_slot():
    """Global cap: at most PER_HOUR downloads start per hour, across all threads."""
    with _slot_lock:
        now = time.monotonic()
        start = max(now, _next_slot[0])
        _next_slot[0] = start + 3600 / PER_HOUR
    time.sleep(max(0.0, start - now))


def say(*a):
    with _lock:
        print(*a, flush=True)


def is_rate_limit(e: Exception | str) -> bool:
    m = str(e)
    return "rate-limited" in m or "try again later" in m


# ---------------------------------------------------------------- one song

def safe_name(song) -> str:
    name = f"{', '.join(song.artists or [song.artist])} - {song.name}"
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .")
    return name[:180]


def tag(path: Path, song):
    try:
        f = MFile(path, easy=True)
        if f.tags is None:
            f.add_tags()
        f["title"] = song.name
        f["artist"] = ", ".join(song.artists or [song.artist])
        if song.album_name:
            f["album"] = song.album_name
        if song.year:
            f["date"] = str(song.year)
        f.save()
    except Exception as e:  # noqa: BLE001
        say(f"  ! tags not written for {path.name}: {e}")


def fetch(url: str, song, out: Path, cookies: str | None, fmt: str = FORMAT_CHAIN) -> tuple[Path, str]:
    """Download the best stream in `fmt` without re-encoding; returns (final path, itag)."""
    with tempfile.TemporaryDirectory() as td:
        opts = {"quiet": True, "no_warnings": True, "noprogress": True, "format": fmt,
                "outtmpl": str(Path(td) / "dl.%(ext)s"),
                "sleep_interval_requests": 0.4}  # spacing between songs comes from wait_slot()
        if cookies:
            opts["cookiefile"] = cookies
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
        itag = str(info.get("format_id", "?"))
        got = next(Path(td).glob("dl.*"))
        if got.suffix.lower() == ".webm":  # Opus in WebM -> plain .opus, stream copied, not re-encoded
            opus = Path(td) / "dl.opus"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(got), "-vn", "-c:a", "copy", str(opus)],
                           check=True)
            got = opus
        tag(got, song)
        dest = out / f"{safe_name(song)}{got.suffix.lower()}"
        move_in(got, dest)              # not shutil.move: keeps the temp folder's ACL (djcore.move_in)
        return dest, itag


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("out_dir")
    ap.add_argument("save_file")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--cookies", default=None)
    ap.add_argument("--redo-aac", action="store_true",
                    help="swap existing AAC-256 .m4a files for Opus 256 where YouTube offers it")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cookies = args.cookies if args.cookies and Path(args.cookies).exists() else None

    sp = Spotdl(  # used only for its YouTube Music matching (downloader.search)
        client_id=DEFAULT_CONFIG["client_id"],          # spotdl's shared keys can read public playlists
        client_secret=DEFAULT_CONFIG["client_secret"],
        downloader_settings={"audio_providers": ["youtube-music", "youtube"], "lyrics_providers": [],
                             "cookie_file": cookies, "threads": args.threads, "simple_tui": True},
    )

    say(f"reading playlist {args.url}")
    meta, songs = Playlist.get_metadata(args.url)
    say(f"{meta.get('name')}: {len(songs)} songs; cookies={'yes' if cookies else 'no'}; threads={args.threads}")
    save = Path(args.save_file)
    save.parent.mkdir(parents=True, exist_ok=True)
    save.write_text(json.dumps({"type": "sync", "query": [args.url], "songs": [s.json for s in songs]},
                               ensure_ascii=False), encoding="utf-8")

    seen, uniq = set(), []
    for s in songs:  # the playlist lists some songs twice
        if s.song_id not in seen:
            seen.add(s.song_id)
            uniq.append(s)

    if args.redo_aac:
        todo = []
        for s in uniq:
            hits = [p for p in out.glob(_glob_safe(s)) if p.suffix.lower() == ".m4a"]
            if hits and (getattr(MFile(hits[0]).info, "bitrate", 0) or 0) >= 200_000:
                todo.append((s, hits[0]))
        say(f"redo: {len(todo)} AAC-256 files to try as Opus 256")
    else:
        todo = [(s, None) for s in uniq if not have(out, s)]
        say(f"{len(uniq) - len(todo)} already downloaded, {len(todo)} to go")

    stats: dict[str, int] = {}
    misses: list[str] = []

    def job(item):
        s, old = item
        t0 = time.monotonic()
        try:
            url = sp.downloader.search(s)
        except LookupError:
            misses.append(s.display_name)
            return "miss"
        except Exception as e:  # noqa: BLE001
            return "limited" if is_rate_limit(e) else "error"
        t1 = time.monotonic()
        wait_slot()
        t2 = time.monotonic()
        try:
            if old is None:
                dest, itag = fetch(url, s, out, cookies)
                say(f"  {itag:>4}  {dest.name}   (search {t1 - t0:.0f}s, wait {t2 - t1:.0f}s, "
                    f"dl {time.monotonic() - t2:.0f}s)")
                return "itag" + itag.split("-")[0]
            # redo: Opus 256 only; keep the AAC file if it isn't offered
            with tempfile.TemporaryDirectory() as td:
                dest, itag = fetch(url, s, Path(td), cookies, fmt="774")
                BACKUP.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old), str(BACKUP / old.name))
                final = out / dest.name
                move_in(dest, final)
            say(f"  opus256  {final.name}")
            return "opus256"
        except Exception as e:  # noqa: BLE001
            if is_rate_limit(e):
                return "limited"
            if old is not None and "Requested format is not available" in str(e):
                return "no774"
            say(f"  ! {s.display_name}: {str(e)[:120]}")
            return "error"

    pauses, i, retried, pause_min = 0, 0, set(), 30
    while i < len(todo):
        batch = todo[i:i + CHUNK]
        i += CHUNK
        _TEE.hits = 0
        with cf.ThreadPoolExecutor(max_workers=args.threads) as ex:
            res = list(ex.map(job, batch))
        for r in res:
            stats[r] = stats.get(r, 0) + 1
        limited = res.count("limited") + _TEE.hits
        say(f"{time.strftime('%H:%M')} progress: {min(i, len(todo))}/{len(todo)}  {stats}")
        if limited >= LIMIT_HITS:
            pauses += 1
            if pauses > MAX_PAUSES:
                say("still rate-limited after many pauses - stopping; rerun later")
                return 2
            again = [it for it, r in zip(batch, res) if r == "limited" and it[0].song_id not in retried]
            retried.update(it[0].song_id for it in again)
            todo[i:i] = again
            say(f"{time.strftime('%H:%M')} YouTube rate limit - pausing {pause_min} min, "
                f"{len(again)} songs requeued")
            time.sleep(pause_min * 60)
            pause_min = min(pause_min + 15, 60)
        else:
            pause_min = 30
    if misses:
        (Path(args.save_file).with_suffix(".missing.txt")).write_text("\n".join(misses), encoding="utf-8")
        say(f"not on YouTube ({len(misses)}): see {Path(args.save_file).with_suffix('.missing.txt')}")
    say(f"done: {stats}")
    return 0


def have(out: Path, s) -> bool:
    """Already downloaded? Our own exact filename (any audio ext) or spotdl's naming via glob."""
    base = safe_name(s)
    if any((out / f"{base}{ext}").exists() for ext in (".opus", ".m4a", ".mp3", ".ogg", ".flac")):
        return True
    return any(out.glob(_glob_safe(s)))


def _glob_safe(s) -> str:
    """'Already have it' check: filename starts with the first artist and contains the title."""
    def safe(x: str, n: int) -> str:
        return "".join(c if c.isalnum() or c in " -" else "?" for c in (x or ""))[:n]
    return f"{safe(s.artist, 40)}*{safe(s.name, 60)}*"


if __name__ == "__main__":
    sys.exit(main())
