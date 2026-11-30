"""Real popularity for every library track: YouTube Music play counts (no login, no cookies).

The `p` score in library.json was guessed by the LLM (the Spotify playlist gave no popularity), so this
fetches objective numbers: search YT Music for "<artist> <title>", take the first song/video result whose
title and artist match, then read its view count. Resumable; ~1 request/s (unauthenticated, so the
YT Premium cookie account is never involved).

  python fetch_popularity.py            -> data/popularity.json  {track id: {views, vid, title, artist}}
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library  # noqa: E402
from upgrade_lowq import norm, similar  # noqa: E402  (Cyrillic->Latin normalisation + fuzzy match)

OUT = DATA / "popularity.json"
PAUSE = 1.0


def parse_views(s) -> int | None:
    if s is None:
        return None
    if isinstance(s, int):
        return s
    s = str(s).replace(",", "").replace(" views", "").replace(" plays", "").strip().upper()
    mult = 1
    if s.endswith("B"):
        mult, s = 1_000_000_000, s[:-1]
    elif s.endswith("M"):
        mult, s = 1_000_000, s[:-1]
    elif s.endswith("K"):
        mult, s = 1_000, s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        return None


def lookup(yt, t: dict) -> dict:
    artist, title = t.get("a", ""), t.get("t", "")
    first_artist = artist.split(",")[0]
    best = None
    for flt in ("songs", "videos"):
        try:
            res = yt.search(f"{first_artist} {title}", filter=flt, limit=5)[:5]
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)[:120]}
        time.sleep(PAUSE)
        for r in res:
            names = " ".join(a.get("name", "") for a in r.get("artists") or [])
            if not similar(title, r.get("title", "")) or not (similar(first_artist, names) or norm(first_artist) in norm(r.get("title", ""))):
                continue
            views = parse_views(r.get("views"))
            if views is None and r.get("videoId"):
                try:
                    d = yt.get_song(r["videoId"])
                    views = int(d.get("videoDetails", {}).get("viewCount") or 0) or None
                except Exception:  # noqa: BLE001
                    views = None
                time.sleep(PAUSE)
            cand = {"views": views, "vid": r.get("videoId"), "title": r.get("title"), "artist": names, "via": flt}
            if views and (best is None or views > (best["views"] or 0)):
                best = cand
            break  # first matching result per filter
    return best or {"views": None}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    from ytmusicapi import YTMusic
    yt = YTMusic()
    lib = load_library()
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [t for t in lib if str(t["i"]) not in done or "error" in done[str(t["i"])]]
    print(f"{len(lib)} tracks, {len(todo)} to look up", flush=True)
    for n, t in enumerate(todo, 1):
        done[str(t["i"])] = lookup(yt, t)
        if n % 20 == 0 or n == len(todo):
            OUT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            hits = sum(1 for v in done.values() if v.get("views"))
            print(f"  {n}/{len(todo)}  with views: {hits}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
