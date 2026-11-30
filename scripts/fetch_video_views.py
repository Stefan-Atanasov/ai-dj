"""YouTube *video* views per song -> data/video_views.json (used by build_tiers.py next to popularity.json).

Note (2026-11-30): a first, unmatched top-3 check suggested YT Music "song" plays undercount 3-40x (it compared
against *other* songs' videos). Title-matched results agree with popularity.json (Fiki - LAMBO, BATE: 0.66M video,
0.7M YT Music), so this file adds little; kept for spot checks.

Per song: ytsearch5 (metadata only, no download, no cookies), keep results whose title contains the song
title (transliteration-insensitive) and an artist name or the uploader, take the max views.
One request at a time with a short pause: light on the laptop and on YouTube. Resumable.

  python fetch_video_views.py [--limit N]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yt_dlp

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library_raw, norm  # noqa: E402

OUT = DATA / "video_views.json"


def toks(x: str) -> str:
    return norm(x or "").replace(" ", "")


def match(entry: dict, title: str, artists: list[str]) -> bool:
    et = toks(entry.get("title") or "")
    ch = toks(entry.get("channel") or entry.get("uploader") or "")
    t = toks(title)
    if len(t) < 3 or t not in et:
        return False
    return any(a and (a in et or a in ch) for a in artists) or "payner" in ch or "diapason" in ch


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    lib = [t for t in load_library_raw() if t.get("m") != "P"]
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = [t for t in lib if str(t["i"]) not in done][: args.limit or None]
    print(f"{len(todo)} songs to look up ({len(done)} done)", flush=True)
    yd = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True})
    for k, t in enumerate(todo, 1):
        title = (t.get("t") or "").split("(")[0].split("[")[0].strip()
        artists = [toks(a) for a in (t.get("a") or "").replace("&", ",").split(",") if len(toks(a)) >= 3]
        q = f"{(t.get('a') or '').split(',')[0]} {title}"
        rec = {"views": None, "vid": None, "title": None}
        try:
            es = yd.extract_info(f"ytsearch5:{q}", download=False).get("entries") or []
            ok = [e for e in es if match(e, title, artists) and e.get("view_count")]
            if ok:
                best = max(ok, key=lambda e: e["view_count"])
                rec = {"views": int(best["view_count"]), "vid": best.get("id"), "title": best.get("title")}
        except Exception as e:  # noqa: BLE001
            rec["error"] = str(e)[:80]
        done[str(t["i"])] = rec
        if k % 25 == 0 or k == len(todo):
            OUT.write_text(json.dumps(done, ensure_ascii=False, indent=0), encoding="utf-8")
            print(f"{k}/{len(todo)}", flush=True)
        time.sleep(0.7)
    hit = sum(1 for v in done.values() if v.get("views"))
    print(f"done: {hit}/{len(done)} songs with a matching video", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
