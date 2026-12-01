"""Download the research anchor songs that aren't in the library yet -> C:\\Music\\Chalga\\Anchors.

The anchor list (build_tiers.ANCHORS: Tier S/A anthems, 2000s retro canon, Balkan classics, from the
"Chalga autopilot DJ research" report) is what every Bulgarian party plays; the Spotify playlist lacks
most of the retro canon. This searches YouTube Music (songs first, then videos), checks title + artist +
a sane duration, and downloads the 256 kbps stream with the same cookies / helpers as upgrade_lowq.py.
Anchors/ is outside spotdl's tracking, so `spotdl sync` never deletes these.

Run with the global Python 3.12 (yt-dlp, ytmusicapi, mutagen), then tag + rescan:
  py -3.12 fetch_anchors.py [--dry-run] [--limit N]
  .venv\\Scripts\\python scripts\\tag_library.py --only <printed files>   (or plain tag_library.py)
  restart Mixxx (RescanOnStartup) ; python scripts\\build_tiers.py
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_tiers import ANCHORS, PARSED, anchor_matches  # noqa: E402
from djcore import DATA, MUSIC, load_library_raw, move_in  # noqa: E402
from upgrade_lowq import download, norm, premium_format, similar  # noqa: E402

OUT_DIR = MUSIC / "Anchors"
LOG = DATA / "anchors.json"
FALLBACK_FMT = "bestaudio[ext=m4a]/bestaudio"
# no usable single on YT Music: "Za priyateli na masa" only as a 30-min medley; Florin Salam hit = other song
SKIP = {norm("Za priyateli na masa"), norm("Fata mea")}


def find(yt, tier: str, arts: list[str], titles: list[str]) -> dict | None:
    for flt in ("songs", "videos"):
        for q in dict.fromkeys([f"{arts[0]} {titles[0]}", f"{arts[-1]} {titles[-1]}"]):
            try:
                res = yt.search(q, filter=flt, limit=8)[:8]
            except Exception as e:  # noqa: BLE001
                print(f"    search failed: {e}")
                res = []
            time.sleep(1.0)
            for r in res:
                names = " ".join(a.get("name", "") for a in r.get("artists") or [])
                rt = r.get("title", "")
                dur = r.get("duration_seconds") or 0
                if not any(similar(t, rt) for t in titles):
                    continue
                if not any(similar(a, names) or norm(a) in norm(rt) for a in arts):
                    continue
                if dur and not 100 <= dur <= 480:
                    continue
                low = rt.lower()
                if any(w in low for w in ("karaoke", "cover", "remix", "live", "на живо", "кавър", "реми")):
                    continue
                return {"vid": r["videoId"], "title": rt, "artist": names or arts[-1], "dur": dur, "via": flt}
    return None


def set_tags(f: Path, artist: str, title: str):
    from mutagen import File as MFile
    m = MFile(f, easy=True)
    if m is None:
        return
    if m.tags is None:
        m.add_tags()
    m["artist"], m["title"] = [artist], [title]
    m.save()


def safe(s: str) -> str:
    return "".join(c for c in s if c not in '<>:"/\\|?*').strip()[:90]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    from ytmusicapi import YTMusic
    yt = YTMusic()
    lib = load_library_raw()
    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else {}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    todo = [(a, p) for a, p in zip(ANCHORS, PARSED)
            if not any(anchor_matches(t, p) for t in lib) and not (log.get(a[2]) or {}).get("file")
            and not (p[2] & SKIP)]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} anchors to fetch -> {OUT_DIR}", flush=True)
    got = []
    for (tier, arts, titles), _ in todo:
        al, tl = arts.split("/"), titles.split("|")
        hit = find(yt, tier, al, tl)
        if not hit:
            print(f"  ✗ {tier} {al[0]} - {tl[0]}: no confident match", flush=True)
            log[titles] = {"miss": True}
            continue
        if hit["via"] == "videos":  # uploader names ("fgod", "BaladAFEN95") -> the anchor's own names
            hit["artist"], hit["title"] = al[0], tl[0]
        name = f"{safe(hit['artist'].split(',')[0])} - {safe(hit['title'])}"
        print(f"  {tier} {al[0]} - {tl[0]}  ->  {name} [{hit['vid']}, {hit['dur']}s, {hit['via']}]", flush=True)
        if args.dry_run:
            continue
        try:
            fmt = premium_format(hit["vid"]) or FALLBACK_FMT
            with tempfile.TemporaryDirectory() as tmp:
                src = download(hit["vid"], fmt, Path(tmp))
                dst = OUT_DIR / f"{name}{src.suffix}"
                move_in(src, dst)               # not shutil.move: keeps the temp folder's ACL
            set_tags(dst, hit["artist"], hit["title"])
            log[titles] = {**hit, "tier": tier, "file": str(dst), "fmt": fmt}
            got.append(str(dst))
        except Exception as e:  # noqa: BLE001
            print(f"    ! download failed: {str(e)[:160]}", flush=True)
            log[titles] = {**hit, "error": str(e)[:160]}
        LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"downloaded {len(got)}")
    for f in got:
        print("  " + f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
