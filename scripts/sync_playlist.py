"""Offline Spotify playlist sync -> C:\\Music\\Chalga (wraps `spotdl sync`).

Usage:
  python sync_playlist.py                     # first run creates data\\chalga.spotdl, later runs update
  python sync_playlist.py --cookies C:\\AI-DJ\\data\\ytm_cookies.txt   # 256 kbps m4a (YT Music Premium)
  python sync_playlist.py --url <other playlist> --threads 2

Credentials: --client-id/--client-secret, or SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET
(env or C:\\AI-DJ\\.env). Your own app avoids spotdl's shared, rate-limited default keys.

spotdl lives in the global Python 3.12 (it pins an old FastAPI), so we call its exe.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, MUSIC, load_env_file  # noqa: E402

# name -> (playlist URL, output subfolder of MUSIC; "" = MUSIC itself). State file: data\<name>.spotdl
PLAYLISTS = {
    "chalga": ("https://open.spotify.com/playlist/2U8HZBZaRvqnP56ISE49uA", ""),
    "whitegirl": ("https://open.spotify.com/playlist/2RTKP5hIHkLuxAxBR5sfNj", "WhiteGirl"),
}
GLOBAL_PY = Path(r"C:\Users\stefa\AppData\Local\Programs\Python\Python312\python.exe")
GLOBAL_SPOTDL = Path(r"C:\Users\stefa\AppData\Local\Programs\Python\Python312\Scripts\spotdl.exe")


def find_spotdl() -> str:
    if GLOBAL_SPOTDL.exists():
        return str(GLOBAL_SPOTDL)
    exe = shutil.which("spotdl")
    if not exe:
        sys.exit("spotdl not found. Install: py -3.12 -m pip install spotdl==4.6.0")
    return exe


def main() -> int:
    load_env_file()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="chalga", help="playlist preset: " + ", ".join(PLAYLISTS))
    ap.add_argument("--url", default=None, help="override the preset's URL (first run only)")
    ap.add_argument("--cookies", default=os.environ.get("YT_COOKIES") or None,
                    help="YouTube Music Premium cookies.txt -> 256 kbps m4a")
    ap.add_argument("--client-id", default=os.environ.get("SPOTIFY_CLIENT_ID"))
    ap.add_argument("--client-secret", default=os.environ.get("SPOTIFY_CLIENT_SECRET"))
    ap.add_argument("--threads", type=int, default=3, help="parallel downloads (6 got the account "
                    "rate-limited by YouTube after ~400 songs)")
    ap.add_argument("--user-auth", action="store_true",
                    help="log in as you (needed if Spotify blocks reading a playlist you don't own; "
                         "add http://127.0.0.1:9900/ as a Redirect URI in your Spotify app)")
    ap.add_argument("--redo-aac", action="store_true", help="swap AAC-256 files for Opus 256 where offered")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.name not in PLAYLISTS and not args.url:
        sys.exit(f"unknown --name {args.name}; known: {', '.join(PLAYLISTS)} (or pass --url)")
    preset_url, sub = PLAYLISTS.get(args.name, (None, args.name))
    url = args.url or preset_url
    out_dir = MUSIC / sub if sub else MUSIC
    SPOTDL_STATE = DATA / f"{args.name}.spotdl"
    out_dir.mkdir(parents=True, exist_ok=True)
    SPOTDL_STATE.parent.mkdir(parents=True, exist_ok=True)

    # First run: sync from the URL and create the state file. Later runs: sync the state file
    # (spotdl re-reads the playlist, downloads new songs, removes ones taken off the playlist).
    target = str(SPOTDL_STATE) if SPOTDL_STATE.exists() else url
    cmd = [find_spotdl(), "sync", target]
    if not SPOTDL_STATE.exists():
        cmd += ["--save-file", str(SPOTDL_STATE)]

    cmd += [
        "--output", str(out_dir / "{artists} - {title}.{output-ext}"),
        "--audio", "youtube-music", "youtube",
        "--threads", str(args.threads),
        "--sync-without-deleting",          # never delete files mid-season; Requests\\ stays untouched
        "--overwrite", "skip",
        "--max-retries", "3",
    ]
    cookies = args.cookies if args.cookies and Path(args.cookies).exists() else None
    if cookies:
        # Premium cookies + no re-encode = original 256 kbps AAC stream when YT Music offers it.
        cmd += ["--cookie-file", cookies, "--format", "m4a", "--bitrate", "disable"]
    else:
        if args.cookies:
            print(f"! cookies file not found ({args.cookies}) - continuing at standard quality")
        cmd += ["--format", "m4a", "--bitrate", "disable"]
    # Since Feb 2026 a Development-Mode app can only list items of playlists the logged-in user
    # owns/collaborates on (client-credentials -> 401). So: own keys only together with --user-auth
    # (on a playlist copy you own); otherwise spotdl's shared keys, which can still read public playlists.
    if args.user_auth:
        if not (args.client_id and args.client_secret):
            sys.exit("--user-auth needs SPOTIFY_CLIENT_ID/SECRET in C:\\AI-DJ\\.env")
        cmd += ["--client-id", args.client_id, "--client-secret", args.client_secret, "--user-auth"]
    else:
        # Fast path (default): `spotdl sync` re-fetches every song from Spotify before downloading
        # anything (hours on the shared keys). fast_sync.py reads the playlist once and starts at once.
        print("i fast path: spotdl's shared Spotify keys, playlist read once (fast_sync.py)")
        cmd = [str(GLOBAL_PY), "-u", str(Path(__file__).with_name("fast_sync.py")), url, str(out_dir),
               str(SPOTDL_STATE), "--threads", str(args.threads)]
        if cookies:
            cmd += ["--cookies", cookies]
        if args.redo_aac:
            cmd += ["--redo-aac"]

    shown = [("***" if i > 0 and cmd[i - 1] == "--client-secret" else c) for i, c in enumerate(cmd)]
    print(">", subprocess.list2cmdline(shown))
    if args.dry_run:
        return 0
    rc = subprocess.call(cmd, cwd=str(out_dir))
    if rc == 0:
        n = sum(1 for p in out_dir.glob("*") if p.suffix.lower() in {".m4a", ".mp3", ".opus"})
        print(f"done: {n} audio files in {out_dir}. Next: python scripts\\tag_library.py")
    return rc


if __name__ == "__main__":
    sys.exit(main())
