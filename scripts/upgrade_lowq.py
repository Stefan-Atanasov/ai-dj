"""Upgrade low-bitrate downloads to YouTube Music Premium 256 kbps streams.

spotdl takes the best *m4a* stream of its first match; if that upload has no premium AAC (itag 141)
you get 128 kbps. This searches YouTube Music for other uploads of the same song (artist, title and
duration must match), takes the first one offering 141 (AAC 256) or 774 (Opus 256), and swaps the
file. Originals go to data\\lowq_backup (outside the Mixxx library), never deleted.

Run with the global Python 3.12 (has spotdl's yt-dlp, ytmusicapi, mutagen), BEFORE tag_library.py:
  py -3.12 upgrade_lowq.py [--limit N] [--dry-run] [--workers 3]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import difflib
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from pathlib import Path

import yt_dlp
from djcore import move_in
from mutagen import File as MFile
from ytmusicapi import YTMusic

MUSIC = Path(r"C:\Music\Chalga")
DATA = Path(r"C:\AI-DJ\data")
COOKIES = DATA / "ytm_cookies.txt"
BACKUP = DATA / "lowq_backup"
AUDIO = {".m4a", ".mp3", ".opus", ".ogg", ".webm", ".aac"}
LOW_BPS = 200_000
PREMIUM = ("774", "141")      # Opus 256 (webm -> remuxed to .opus), AAC 256 (m4a)
DUR_TOL = 8                   # seconds
_print_lock = threading.Lock()


def say(*a):
    with _print_lock:
        print(*a, flush=True)


_BG = dict(zip("абвгдезийклмнопрстуфхъь", "abvgdeziyklmnoprstufhay"))
_BG.update({"ж": "zh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ю": "yu", "я": "ya"})


def norm(s: str) -> str:
    """Lowercase, Bulgarian Cyrillic -> Latin, drop (feat ...)/[...] and punctuation."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = "".join(_BG.get(c, c) for c in s)
    s = re.sub(r"\(.*?\)|\[.*?\]|feat\..*|ft\..*", "", s)
    return re.sub(r"[\W_]+", "", s)


def bitrate(p: Path) -> tuple[int, float]:
    try:
        a = MFile(p)
        return int(getattr(a.info, "bitrate", 0) or 0), float(getattr(a.info, "length", 0) or 0)
    except Exception:  # noqa: BLE001
        return 0, 0.0


def load_songs() -> dict[str, dict]:
    out = {}
    for f in DATA.glob("*.spotdl"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for s in (d.get("songs", []) if isinstance(d, dict) else d):
            out[norm(", ".join(s.get("artists") or [s.get("artist", "")]) + s.get("name", ""))] = s
    return out


def similar(a: str, b: str) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= 0.75)


def premium_format(video_id: str) -> str | None:
    opts = {"cookiefile": str(COOKIES), "quiet": True, "no_warnings": True, "skip_download": True,
            "sleep_interval_requests": 1}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=False)
    ids = [f.get("format_id", "") for f in info.get("formats", [])]
    for want in PREMIUM:
        if want in ids:
            return want
        drc = [i for i in ids if i.split("-")[0] == want]
        if drc:
            return drc[0]
    return None


def download(video_id: str, fmt: str, tmp: Path) -> Path:
    opts = {"cookiefile": str(COOKIES), "quiet": True, "no_warnings": True, "noprogress": True, "format": fmt,
            "sleep_interval": 3, "max_sleep_interval": 6, "sleep_interval_requests": 1,
            "outtmpl": str(tmp / "dl.%(ext)s")}
    with yt_dlp.YoutubeDL(opts) as y:
        y.download([f"https://music.youtube.com/watch?v={video_id}"])
    got = next(tmp.glob("dl.*"))
    if got.suffix.lower() == ".webm":  # Opus in WebM -> plain .opus, no re-encode
        out = tmp / "dl.opus"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(got), "-vn", "-c:a", "copy", str(out)],
                       check=True)
        got = out
    return got


def copy_tags(src: Path, dst: Path):
    try:
        s = MFile(src, easy=True)
        d = MFile(dst, easy=True)
        if d.tags is None:
            d.add_tags()
        for k in ("title", "artist", "album", "date"):
            if s and s.tags and s.tags.get(k):
                d[k] = s.tags[k]
        d.save()
    except Exception as e:  # noqa: BLE001
        say(f"  ! tags not copied for {dst.name}: {e}")


def upgrade(f: Path, song: dict | None, yt: YTMusic, dry: bool) -> str:
    old_bps, old_len = bitrate(f)
    if song:
        artist, title, dur = song.get("artist", ""), song.get("name", ""), song.get("duration") or old_len
    else:
        artist, _, title = f.stem.partition(" - ")
        dur = old_len
    try:
        results = yt.search(f"{artist} {title}", filter="songs", limit=8)[:8]
    except Exception as e:  # noqa: BLE001
        return f"ERR search {e}"
    for r in results:
        names = " ".join(a.get("name", "") for a in r.get("artists") or [])
        if not similar(title, r.get("title", "")) or not similar(artist, names):
            continue
        if abs((r.get("duration_seconds") or 0) - dur) > DUR_TOL:
            continue
        vid = r.get("videoId")
        try:
            fmt = vid and premium_format(vid)
        except Exception as e:  # noqa: BLE001
            if "rate-limit" in str(e) or "try again later" in str(e):
                return "LIMITED"
            continue
        if not fmt:
            continue
        if dry:
            return f"WOULD {fmt} {vid}"
        with tempfile.TemporaryDirectory() as td:
            try:
                new = download(vid, fmt, Path(td))
            except Exception as e:  # noqa: BLE001
                if "rate-limit" in str(e) or "try again later" in str(e):
                    return "LIMITED"
                return f"ERR download {e}"
            nb, nl = bitrate(new)
            if nb < LOW_BPS or abs(nl - old_len) > DUR_TOL:
                continue
            copy_tags(f, new)
            BACKUP.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(BACKUP / f.name))
            move_in(new, f.with_suffix(new.suffix))   # not shutil.move: keeps the temp folder's ACL
        return f"UP {old_bps // 1000}k -> {nb // 1000}k {'aac' if fmt.startswith('141') else 'opus'}"
    return f"keep {old_bps // 1000}k (no premium upload found)"


def main() -> int:
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Cyrillic names on a cp1252 console
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    files = [p for p in MUSIC.rglob("*") if p.suffix.lower() in AUDIO and p.is_file()
             and "Requests" not in p.parts]
    low = [p for p in files if 0 < bitrate(p)[0] < LOW_BPS]
    say(f"{len(files)} files, {len(low)} below {LOW_BPS // 1000} kbps")
    if args.limit:
        low = low[:args.limit]
    songs = load_songs()
    yt = YTMusic()
    stats: dict[str, int] = {}

    def job(p: Path):
        song = songs.get(norm(p.stem.replace(" - ", "")))
        for _ in range(4):  # rate-limited -> wait it out (10 min steps), then retry this song
            res = upgrade(p, song, yt, args.dry_run)
            if res != "LIMITED":
                break
            say(f"{time.strftime('%H:%M')} YouTube rate limit - pausing 10 min")
            time.sleep(600)
        stats[res.split()[0]] = stats.get(res.split()[0], 0) + 1
        say(f"{res:45s} {p.name}")

    with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
        list(ex.map(job, low))
    say("summary:", stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
