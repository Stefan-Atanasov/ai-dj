"""YouTube "Most replayed" heatmap per song -> data/heatmap.json (the crowd's own vote on a song's best parts).

User idea (2026-11-30): "see which part is played most often". yt-dlp exposes the heatmap (100 points over the
video, value 0..1) for popular videos. Uses the video id from popularity.json (YT Music match). Only kept when
the video length is within 6 s of our file (otherwise the timeline doesn't line up with our audio).
Metadata only, one request at a time with a pause: light on the laptop and on YouTube. Resumable.

  python fetch_heatmap.py [--limit N]
Output {id: {"vid", "dur", "pts": [[t_start, value], ...]} | {"none": reason}}
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yt_dlp

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library_raw  # noqa: E402

OUT = DATA / "heatmap.json"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    pop = json.loads((DATA / "popularity.json").read_text(encoding="utf-8"))
    lib = [t for t in load_library_raw() if (pop.get(str(t["i"])) or {}).get("vid")]
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    retry = {k for k, v in done.items() if str(v.get("none", "")).startswith("error")}   # rate-limited: try again
    todo = [t for t in lib if str(t["i"]) not in done or str(t["i"]) in retry][: args.limit or None]
    print(f"{len(todo)} songs to fetch ({len(done)} done)", flush=True)
    yd = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True})
    errs = 0
    for k, t in enumerate(todo, 1):
        vid = pop[str(t["i"])]["vid"]
        try:
            info = yd.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
            hm, dur = info.get("heatmap") or [], float(info.get("duration") or 0)
            if not hm:
                rec = {"none": "no heatmap", "vid": vid}
            elif abs(dur - float(t.get("l") or 0)) > 6:
                rec = {"none": f"length differs ({dur:.0f}s video vs {float(t.get('l') or 0):.0f}s file)", "vid": vid}
            else:
                rec = {"vid": vid, "dur": dur, "pts": [[round(x["start_time"], 1), round(x["value"], 3)] for x in hm]}
            errs = 0
        except Exception as e:  # noqa: BLE001
            rec = {"none": "error " + str(e)[:80], "vid": vid}
            errs += 1
            if errs >= 8:                      # probably rate-limited: stop, resume later
                print("8 errors in a row - stopping (resume later)", flush=True)
                break
        done[str(t["i"])] = rec
        if k % 25 == 0 or k == len(todo):
            OUT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            print(f"{k}/{len(todo)}", flush=True)
        time.sleep(11.0)       # 4 s still hit the limit after ~320; 1.5 s hit YouTube's rate limit after ~330 videos
    OUT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    ok = sum(1 for v in done.values() if v.get("pts"))
    print(f"done: {ok}/{len(done)} songs with a usable heatmap", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
