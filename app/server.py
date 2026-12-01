"""Guest requests + tablet DJ booth.   C:\\AI-DJ\\.venv\\Scripts\\python.exe C:\\AI-DJ\\app\\server.py

  /        guest request form (phones on the party Wi-Fi)
  /qr      big QR code pointing at this laptop
  /booth   your Xiaomi Pad control panel (needs ?k=<booth key>, printed at start-up)
"""
from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
from starlette.concurrency import run_in_threadpool
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse  # noqa: E402

from djcore import load_library as _load_library_disk  # noqa: E402
from djcore import (BUCKETS, CONTROL, DATA, DEFAULT_CONTROL, DEFAULT_QUEUE, HIGH_ENERGY, LOW_ENERGY,  # noqa: E402
                    QUEUE, REQUESTS, REQUESTS_DIR, STATE, feed, load_env_file, read_json,
                    tail_feed, update_json)
from dj import find  # noqa: E402
from tag_library import norm  # noqa: E402
import dj_brief  # noqa: E402

FORECAST = DATA / "forecast.json"   # written by player.py: the AI's planned songs after NEXT + up_next
load_env_file()
PORT = 8000
PY = sys.executable


def booth_key() -> str:
    k = os.environ.get("BOOTH_KEY")
    if k:
        return k
    f = DATA / "booth_key.txt"
    if f.exists():
        return f.read_text().strip()
    k = secrets.token_urlsafe(5)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(k)
    return k


KEY = booth_key()


def lan_ip() -> str:
    forced = os.environ.get("DJ_LAN_IP", "").strip()
    if forced:
        return forced
    ips = []
    try:
        ips = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    def rank(ip: str) -> int:
        if ip.startswith("192.168.137."):   # Windows hotspot adapter
            return 5
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10.5.0.") or ip.startswith("100."):  # NordLynx / Tailscale
            return 9
        if ip.startswith("10.") or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip):
            return 3
        return 8
    ips = sorted((ip for ip in ips if not ip.startswith("127.")), key=rank)
    return ips[0] if ips else "127.0.0.1"


app = FastAPI(title="AI DJ")
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1000)   # /api/state 9.3 KB -> 3.2 KB per 1.5 s poll


def require_key(request: Request):
    if (request.query_params.get("k") != KEY and request.headers.get("x-booth-key") != KEY
            and request.cookies.get("dj_key") != KEY):          # /dj remembers the phone (cookie)
        raise HTTPException(403, "booth key required")


# ------------------------------------------------------------------ request pipeline

def _set_req(rid: str, **kw):
    def fn(rs):
        for r in rs.get("items", []):
            if r["id"] == rid:
                r.update(kw)
    update_json(REQUESTS, {"items": []}, fn)


def spotify_track(url: str) -> str | None:
    m = re.search(r"track/([A-Za-z0-9]+)", url)
    if not m:
        return None
    cid, sec = os.environ.get("SPOTIFY_CLIENT_ID"), os.environ.get("SPOTIFY_CLIENT_SECRET")
    try:
        if cid and sec:
            tok_req = urllib.request.Request(
                "https://accounts.spotify.com/api/token", data=b"grant_type=client_credentials",
                headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(),
                         "Content-Type": "application/x-www-form-urlencoded"})
            tok = json.load(urllib.request.urlopen(tok_req, timeout=10))["access_token"]
            r = urllib.request.Request(f"https://api.spotify.com/v1/tracks/{m.group(1)}",
                                       headers={"Authorization": f"Bearer {tok}"})
            d = json.load(urllib.request.urlopen(r, timeout=10))
            return f"{', '.join(a['name'] for a in d['artists'])} - {d['name']}"
        o = json.load(urllib.request.urlopen(
            "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe=""), timeout=10))
        return o.get("title")
    except Exception:  # noqa: BLE001
        return None


def deno_args() -> list[str]:
    exe = shutil.which("deno") or next((str(p) for p in [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Links/deno.exe",
        Path.home() / ".deno/bin/deno.exe"] if p.exists()), None)
    return ["--js-runtimes", f"deno:{exe}"] if exe else []


_TITLE_NOISE = {"official", "video", "audio", "music", "lyric", "lyrics", "hd", "4k", "8k", "clip", "tv",
                "visualizer", "version", "full", "x", "i", "v", "ft", "feat", "prod", "new"}


def _title_toks(s: str) -> list[str]:
    return [_loose(t) for t in _toks(s) if t not in _TITLE_NOISE and not re.fullmatch(r"(19|20)\d\d", t)]


_ARTIST_VOCAB: set[str] = set()


def artist_vocab() -> set[str]:
    """Loose tokens of every artist name in the library (>= 3 letters): words that name a singer, not a song."""
    if not _ARTIST_VOCAB:
        for t in load_library():
            _ARTIST_VOCAB.update(w for w in _title_toks(t.get("a", "")) if len(w) >= 3)
    return _ARTIST_VOCAB


def match_score(query: str, title: str) -> float:
    """Is this search result the requested song? 0..1, both sides transliterated + loose spelling, so
    'Preslava Pozdravi ya' matches 'Преслава - Поздрави я'. Only the SONG words count: artist names (library
    vocabulary) and bracketed extras '(Official Video)', '(Skibidi Dop Dop)' are ignored, so another song by the
    same artist scores 0. Score = share of the result's song words the guest typed; a partial title
    ('havana' for 'Havana Tropicana') counts when all of the guest's song words are in the title."""
    arts = artist_vocab()
    def hit(w, ws):
        return any(w.startswith(x) or x.startswith(w) for x in ws)
    q_song = [w for w in _title_toks(query) if w not in arts]
    if not q_song:
        return 0.0                          # guest typed only an artist name
    main = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", title)
    # Bulgarian videos: "PRESLAVA - PISMO / Преслава - Писмо" - Latin and Cyrillic halves transliterate
    # differently, so each half is scored on its own (and the whole title as a fallback)
    best = 0.0
    for part in [main, *re.split(r"\s+[/|⧸]\s+", main)]:
        t_song = [w for w in _title_toks(part) if w not in arts]
        if not t_song:
            continue                        # this part is only an artist name
        t_cov = sum(hit(w, q_song) for w in t_song) / len(t_song)    # result's song words the guest typed
        q_hit = sum(hit(w, t_song) for w in q_song) / len(q_song)    # guest's song words in the result
        best = max(best, t_cov if q_hit >= 0.5 else 0.0, q_hit if t_cov >= 0.5 else 0.0)
    return best


def _yt(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    """yt-dlp as a child process; its output is UTF-8 (Cyrillic titles crashed cp1252 decoding, 2026-11-30)."""
    cookies = os.environ.get("YT_COOKIES") or str(DATA / "ytm_cookies.txt")
    extra = ["--cookies", cookies] if Path(cookies).exists() else []
    return subprocess.run([PY, "-m", "yt_dlp", "--no-warnings", *deno_args(), *extra, *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})


def find_on_youtube(query: str) -> tuple[str, str, float] | None:
    """Best matching song for a free-text request: YouTube Music 'songs' results first, then plain YouTube
    videos. Only titles are compared (flat search, nothing downloaded). -> (video id, title, score) or None."""
    import urllib.parse
    best = None
    for target in ("https://music.youtube.com/search?q=" + urllib.parse.quote(query) + "#songs",
                   f"ytsearch6:{query}"):
        out = _yt(["--flat-playlist", "--playlist-items", "1:6", "--print", "%(id)s\t%(title)s\t%(duration)s", target],
                  timeout=60)
        for ln in out.stdout.splitlines():
            vid, title, dur = (ln.split("\t") + ["", "", ""])[:3]
            if not vid or not title:
                continue
            if dur.replace(".", "").isdigit() and not 90 <= float(dur) <= 480:   # mixes, shorts, intros
                continue
            s = match_score(query, title)
            if best is None or s > best[2]:
                best = (vid, title, s)
        if best and best[2] >= 0.75:
            return best
    return best if best and best[2] >= 0.75 else None


PREMIUM = {"774", "141"}          # Opus 256 / AAC 256: YouTube Music Premium only


def _probe(target: str) -> dict:
    """Formats + tags of one video without downloading: {fmts, title, artist, track, dur}."""
    out = _yt(["-J", "--no-playlist", target], timeout=120)
    try:
        j = json.loads(out.stdout)
    except ValueError:
        return {"fmts": set()}
    if not isinstance(j, dict):              # yt-dlp printed "null" (video unavailable / rate-limited)
        return {"fmts": set()}
    return {"fmts": {str(f.get("format_id")) for f in j.get("formats") or []}, "title": j.get("title") or "",
            "artist": j.get("artist") or j.get("creator") or "", "track": j.get("track") or "",
            "dur": float(j.get("duration") or 0)}


def premium_version(vid: str) -> str | None:
    """A pasted link without a 256 kbps stream (music video, re-upload, phone link): the same recording as a
    YouTube Music song that has one - same title words (match_score >= 0.75) and length within 5 s."""
    p = _probe(f"https://music.youtube.com/watch?v={vid}")
    if not p["fmts"] or p["fmts"] & PREMIUM:
        return None
    query = f"{p['artist']} {p['track']}".strip() if p.get("track") else p["title"]
    out = _yt(["--flat-playlist", "--playlist-items", "1:6", "--print", "%(id)s\t%(title)s\t%(duration)s",
               "https://music.youtube.com/search?q=" + urllib.parse.quote(query) + "#songs"], timeout=60)
    src = {_loose(w) for w in _toks(f"{p['title']} {p.get('artist', '')} {p.get('track', '')}")}
    probed = 0
    for ln in out.stdout.splitlines():
        cid, title, _ = (ln.split("\t") + ["", "", ""])[:3]
        if not cid or cid == vid:
            continue
        # every word of the YT Music song title is in the uploaded title (re-uploads add junk: year, uploader)
        words = _title_toks(re.sub(r"[\(\[\{].*?[\)\]\}]", " ", title))
        if not words or not all(any(s.startswith(w) or w.startswith(s) for s in src) for w in words):
            continue
        probed += 1
        c = _probe(f"https://music.youtube.com/watch?v={cid}")   # flat search has no length: probe it
        if c["fmts"] & PREMIUM and abs(c.get("dur", 0) - p["dur"]) <= 5:   # same recording, not a remix/live
            print(f"  link {vid} has no 256k stream -> same song on YT Music {cid} '{title}'", flush=True)
            return cid
        if probed >= 3:
            break
    return None


def download(query_or_url: str) -> Path:
    """Guest request -> audio file. Same quality as the library upgrade (2026-11-29): YouTube Music with the
    Premium cookies, Opus 256 (774) / AAC 256 (141) preferred, no re-encode. Free text is matched against the
    search results first (find_on_youtube); a request with no matching song fails instead of downloading a
    different song by the same artist (live test 2026-11-30 got 'Дишай' for 'Preslava - Pozdravi ya')."""
    REQUESTS_DIR.mkdir(parents=True, exist_ok=True)
    if query_or_url.startswith("http"):
        target = query_or_url
        m = re.search(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/|embed/)|youtu\.be/)([\w-]{11})", query_or_url)
        if m:   # m.youtube / youtu.be / shorts -> the YT Music page: Premium formats (774 Opus 256) only there
            vid = m.group(1)
            try:
                vid = premium_version(vid) or vid      # always the highest quality that exists
            except Exception as e:  # noqa: BLE001
                print(f"  premium lookup failed: {e}", flush=True)
            target = f"https://music.youtube.com/watch?v={vid}"
    else:
        hit = find_on_youtube(query_or_url)
        if hit is None:
            raise RuntimeError(f"no matching song on YouTube Music for '{query_or_url[:60]}' - send a link")
        target = f"https://music.youtube.com/watch?v={hit[0]}"
    # 251 (Opus ~150k) before 140 (AAC 128k) for plain videos that YT Music has no Premium 256k stream for
    out = _yt(["-f", "774/141/251/bestaudio[ext=m4a]/bestaudio", "--no-progress", "-x", "--embed-metadata",
               "--no-playlist", "-o", str(REQUESTS_DIR / "%(artist,uploader)s - %(track,title)s [%(id)s].%(ext)s"),
               "--print", "after_move:filepath", target])
    paths = [ln.strip() for ln in out.stdout.splitlines()
             if ln.strip().lower().endswith((".m4a", ".mp3", ".opus", ".webm", ".ogg"))]
    if out.returncode == 0 and paths and Path(paths[-1]).exists():
        return Path(paths[-1])
    msg = (out.stderr or out.stdout).strip().splitlines()
    raise RuntimeError(msg[-1][:200] if msg else "yt-dlp failed")


def _toks(x: str) -> list[str]:
    """Latin tokens of a title/query: Bulgarian Cyrillic transliterated, Serbian diacritics stripped,
    ъ/u/a variants unified (guests type 'krasta', 'krusta', 'кръста')."""
    import unicodedata
    from djcore import _BG, _LAT
    x = unicodedata.normalize("NFKC", x or "").lower().translate(_LAT)
    x = "".join(_BG.get(c, c) for c in x)
    x = re.sub(r"\(feat.*?\)|feat\..*|ft\..*", " ", x)
    return [t for t in re.split(r"[^a-z0-9]+", x) if t]


def _loose(t: str) -> str:
    """Phone Bulgarian (shlyokavitsa: q=я, 4=ч, 6=щ, w=в) and ъ/u/a, y/i, j/i spelling variants."""
    t = t.replace("4", "ch").replace("6", "sht").replace("w", "v").replace("ya", "q").replace("ia", "q")
    t = t.replace("zh", "j")                       # ж: 'razkazhi' = 'razkaji' (Latin video titles use j)
    t = t.replace("u", "a").replace("y", "i").replace("j", "i")
    # ц is typed ts / tz / c (library Cyrillic gives 'ts'): 'sartze' = 'sarce' = 'sartse' = сърце,
    # 'cvetelina' = 'tsvetelina'; any other c is k: 'Tropicana' = 'Tropikana' (ч stays 'ch')
    t = t.replace("tz", "ts")
    t = re.sub(r"c(?=[eiv])", "ts", t)
    t = re.sub(r"c(?!h)", "k", t)
    return re.sub(r"(.)\1+", r"\1", t)             # 'Dessita' = 'Desita', 'Hoppa' = 'Hopa'


_LIBC: dict = {"key": None, "lib": [], "ts": 0.0}
_HT: dict = {}


def load_library() -> list[dict]:     # noqa: F811  (djcore's, cached by the files' mtimes; callers only read it)
    from djcore import LIBRARY
    key = []
    for f in (LIBRARY, DATA / "tiers.json", DATA / "bpm_fix.json"):
        try:
            key.append(f.stat().st_mtime)
        except OSError:
            key.append(0)
    if key != _LIBC["key"] or time.time() - _LIBC["ts"] > 60:
        _LIBC.update(key=key, lib=_load_library_disk(), ts=time.time())
    return _LIBC["lib"]


def search_lib(lib: list[dict], q: str, n: int = 8) -> list[dict]:
    """Phone search: every query word must start a word of artist/title (prefix, loose on ъ/u/a, y/i),
    then fuzzy fallback; popular songs first among equals."""
    from difflib import SequenceMatcher
    qt = [_loose(t) for t in _toks(q)]
    if not qt:
        return []
    qj = "".join(qt)
    scored = []
    for t in lib:
        hk = f"{t.get('a', '')} {t.get('t', '')}"
        ht = _HT.get(hk)
        if ht is None:
            ht = _HT[hk] = [_loose(x) for x in _toks(hk)]
        if not ht:
            continue
        hj = "".join(ht)
        hits = sum(1 for w in qt if any(h.startswith(w) for h in ht))
        s_ = 2.0 * hits / len(qt)
        if qj in hj:
            s_ += 1.0
        if hits < len(qt):
            s_ += max((SequenceMatcher(None, w, h).ratio() for w in qt for h in ht), default=0) * 0.8
        s_ += 0.03 * float(t.get("p") or 5)
        scored.append((s_, t))
    scored.sort(key=lambda x: -x[0])
    return [t for s_, t in scored[:n] if s_ >= 1.2]


def place_in_queue(tid: int, mode: str, who: str, rid: str = "") -> str:
    """mode "next" = right after the current song; "soon" = within 2-6 songs where it fits the flow
    (slow songs during a peak wait in "cooldown" for the next calm block). Same song again = +1 vote."""
    lib = {t["i"]: t for t in load_library()}
    t = lib.get(tid, {})
    st = read_json(STATE, {}) or {}
    lane = "up_next" if mode == "next" else "soon"
    if lane == "soon" and st.get("bucket", "W") in HIGH_ENERGY and t.get("m") == "L":
        lane = "cooldown"
    res = {}

    hist = st.get("history") or []
    if tid == (st.get("next") or {}).get("id"):
        return "is_next"          # already rendered as the next song
    if st.get("mode") == "render-ahead" and hist and tid == hist[-1]:
        return "is_playing"       # playing / mixing in right now

    def fn(q):
        for k in ("up_next", "soon", "cooldown"):
            q.setdefault(k, [])
        old = next((x for k in ("up_next", "soon", "cooldown") for x in q[k] if x["i"] == tid), None)
        if old and lane != "up_next":
            old["votes"] = old.get("votes", 1) + 1
            old.setdefault("rids", []).append(rid)
            res["lane"] = "vote"
            return
        votes, rids = 1, [rid]
        if old:   # promoted to "next": keep the votes and requesters it already had
            votes, rids = old.get("votes", 1) + 1, (old.get("rids") or []) + [rid]
        for k in ("up_next", "soon", "cooldown"):
            q[k] = [x for x in q[k] if x["i"] != tid]
        at = (old or {}).get("at", st.get("n_played", 0))
        ip = next((r.get("ip") for r in (read_json(REQUESTS, {"items": []}) or {}).get("items", [])
                   if r.get("id") == rid), None)
        if ip and not old and lane != "up_next":   # same phone's songs >= REQ_EVERY apart, never back to back
            mates = [x.get("at", 0) for k in ("soon", "cooldown") for x in q[k] if x.get("who") == ip]
            if mates:
                at = max(at, max(mates) + REQ_EVERY)
        item = {"i": tid, "force": mode == "next", "by": (old or {}).get("by") or who,
                "at": at, "votes": votes, "rids": rids, "who": (old or {}).get("who") or ip}
        if lane == "up_next":
            q["up_next"].insert(0, item)
        else:
            q[lane].append(item)
        res["lane"] = lane

    update_json(QUEUE, DEFAULT_QUEUE, fn)
    return res.get("lane", lane)


def find_in_library(query: str) -> dict | None:
    lib = load_library()
    cands = search_lib(lib, query, 3)
    if cands:
        best = cands[0]
        ht = [_loose(x) for x in _toks(f"{best.get('a', '')} {best.get('t', '')}")]
        words = [_loose(w) for w in _toks(query) if len(w) > 1]
        if words and sum(any(h.startswith(w) for h in ht) for w in words) / len(words) >= 0.75:
            return best
    return None


def pipeline(rid: str, mode: str = "soon", tid: int | None = None, guest: bool = False):
    """guest=True: a guest's auto-accepted request (api_request). The booth's own downloads and the host's
    approve / ▶ Next on a guest request call it with guest=False: the host is never limited."""
    rs = read_json(REQUESTS, {"items": []}) or {"items": []}
    r = next((x for x in rs["items"] if x["id"] == rid), None)
    if not r:
        return
    q = r["q"].strip()
    who = r.get("name") or "guest"
    try:
        lib = {t["i"]: t for t in load_library()}
        hit = lib.get(tid if tid is not None else r.get("track") if r.get("track") is not None else -1)
        query = q
        if hit is None and "open.spotify.com" in q:
            query = spotify_track(q) or q
        if hit is None and not query.startswith("http"):
            hit = find_in_library(query)
        if hit is None:
            _set_req(rid, status="downloading", msg=query[:80])
            path = download(query)
            _set_req(rid, status="analyzing", msg=path.name[:80])
            # DeepSeek first (12-01 review, verified: the default was `claude -p`, which fails on a party laptop
            # where Claude isn't logged in, so the download ended as "analysis failed"); the CLI as the fallback
            for llm in ("deepseek", "claude"):
                subprocess.run([PY, str(ROOT / "scripts" / "tag_library.py"), "--only", str(path), "--llm", llm],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                hit = next((t for t in load_library() if t["f"] == str(path)), None)
                if hit is not None:
                    break
            if hit is None:
                raise RuntimeError("analysis failed")
            if (read_json(STATE, {}) or {}).get("mode") != "render-ahead":   # player mode: no Mixxx to rescan
                update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(rescan=True))  # make Mixxx see the file
        ago = recently_played(hit["i"]) if guest and tid is None else None
        if ago is not None:
            # 2026-12-01: free text that resolves to a library song skipped the replay rule that api_request
            # applies to a picked library song (a guest could re-request the song that just played)
            left = REPLAY_SONGS - ago
            _set_req(rid, status="too_soon", track=hit["i"], title=f"{hit.get('a', '')} – {hit.get('t', '')}",
                     msg=f"Тази мина току-що 🙂 Пробвай пак след {left} песни / just played - try again in {left} songs")
            feed(f"request too soon (played {ago} songs ago): {q[:60]}", "req")
            return
        lane = place_in_queue(hit["i"], mode, who, rid)
        title = f"{hit.get('a', '')} – {hit.get('t', '')}"
        status = {"up_next": "next", "soon": "queued", "cooldown": "cooldown", "vote": "queued",
                  "is_next": "next", "is_playing": "playing"}[lane]
        _set_req(rid, status=status, track=hit["i"], title=title,
                 msg=f"{BUCKETS.get(hit.get('m', ''), '?')}, {hit.get('b', 0):.0f} bpm")
        feed(f"request → {'+1 vote' if lane == 'vote' else lane.replace('is_', 'already ')}: {title} (for {who})", "req")
    except Exception as e:  # noqa: BLE001
        _set_req(rid, status="failed", msg=str(e)[:160])
        feed(f"request failed: {q[:60]} ({e})", "warn")


# ------------------------------------------------------------------ API

def json_body(fn):
    """POST handlers: parse the JSON on the event loop, run the handler in the threadpool. The handlers wait on
    file locks (queue.json, requests.json); as async handlers that froze every phone and the booth, and the
    watchdog could then kill the server mid-download (review 2026-11-30)."""
    async def handler(request: Request):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "bad request body")
        return await run_in_threadpool(fn, request, body if isinstance(body, dict) else {})
    handler.__name__, handler.__doc__ = fn.__name__, fn.__doc__
    return handler


REQ_MAX_WAITING = 2  # per phone (host 11-30: "a single person can request only a few, not back to back")
REQ_EVERY = 3        # songs between two requests from one phone; their songs also play >= 3 apart (queue "at")
REPLAY_SONGS = 12   # a guest may request a song again once 12 others played (~40 min; host 11-30, was 60)
REQ_STALE_S = 12 * 3600   # 2026-12-01: older requests are from another night (the "t" stamp, new since 12-01)
REQ_STALE_SONGS = 25      # ... or made > 25 songs ago and in no queue lane (the player's _reconcile_requests window)


def _req_tonight(r: dict, c: dict) -> bool:
    """2026-12-01: does this request still count for the phone limits? requests.json keeps 300 items across
    nights, but the player's play counter (n_played, stored as n0) restarts at 0 on a new night, so last
    night's n0 made "songs since" negative (blocked a phone for up to 12 songs) and last night's never-played
    'queued' requests counted as "2 songs waiting" all night. Old items have only "ts" = HH:MM, no date."""
    t = r.get("t")
    if t is not None and time.time() - float(t) > REQ_STALE_S:
        return False
    n0 = r.get("n0")
    if n0 is None:
        return True
    ago = c["n"] - int(n0)
    if ago < 0:                                   # the counter restarted since: another night
        return False
    return ago <= REQ_STALE_SONGS or r.get("track") in c["inq"] or r.get("track") in (c["next"], c["now"])


def songs_since(tid: int, hist: list[int], lib: dict) -> int | None:
    """How many songs played after this one (0 = it's the current one), within the last REPLAY_SONGS; else None."""
    from djcore import song_key
    if tid not in lib:
        return None
    k = song_key(lib[tid])
    for ago, i in enumerate(reversed(hist[-REPLAY_SONGS:])):
        if i in lib and song_key(lib[i]) == k:
            return ago
    return None


def recently_played(tid: int) -> int | None:
    st = read_json(STATE, {}) or {}
    return songs_since(tid, st.get("history") or [], {t["i"]: t for t in load_library()})


@app.post("/api/request")
@json_body
def api_request(request: Request, body: dict):
    tid = body.get("i")
    tid = int(tid) if isinstance(tid, (int, str)) and str(tid).isdigit() else None
    q = str(body.get("q", "")).strip()[:200]
    name = str(body.get("name", "")).strip()[:40]
    lib = {t["i"]: t for t in load_library()}
    if tid is not None:
        if tid not in lib:
            raise HTTPException(404, "Няма я в библиотеката / not in the library")
        q = f"{lib[tid].get('a', '')} – {lib[tid].get('t', '')}"
        ago = recently_played(tid)
        if ago is not None:
            left = REPLAY_SONGS - ago
            raise HTTPException(409, f"Тази мина току-що 🙂 Пробвай пак след {left} песни / "
                                     f"just played - try again in {left} songs")
    if len(q) < 2:
        raise HTTPException(400, "Напиши песен / write a song")
    ip = request.client.host if request.client else "?"
    rid = secrets.token_hex(4)
    auto = (read_json(CONTROL, DEFAULT_CONTROL) or {}).get("auto_requests", True)

    def fn(rs):
        items = rs.setdefault("items", [])
        c = _play_ctx(read_json(STATE, {}) or {}, read_json(QUEUE, DEFAULT_QUEUE) or {})
        # 2026-12-01: only tonight's requests count (_req_tonight); a free-text request refused as "too_soon"
        # (just played) doesn't use up the phone's turn, like the library path's 409 that stores nothing
        mine = [r for r in items if r.get("ip") == ip and r.get("status") not in ("failed", "vetoed", "too_soon")
                and _req_tonight(r, c)]
        if sum(1 for r in mine if derive_status(r, c) in LIVE_REQ) >= REQ_MAX_WAITING:
            raise HTTPException(429, f"Макс. {REQ_MAX_WAITING} чакащи песни / you already have "
                                     f"{REQ_MAX_WAITING} songs waiting - wait until one plays")
        since = [c["n"] - int(r.get("n0") or 0) for r in mine if r.get("n0") is not None]
        if since and min(since) < REQ_EVERY:
            left = REQ_EVERY - min(since)
            raise HTTPException(429, f"Следваща заявка след {left} песни / next request in {left} "
                                     f"song{'s' if left > 1 else ''} 🙂")
        items.append({"id": rid, "q": q, "name": name, "ip": ip, "ts": time.strftime("%H:%M"),
                      "t": round(time.time()),        # 2026-12-01: tells last night's requests apart
                      "status": "approved" if auto else "pending", "track": tid,
                      "n0": (read_json(STATE, {}) or {}).get("n_played", 0)})
        rs["items"] = items[-300:]

    update_json(REQUESTS, {"items": []}, fn)
    feed(f"new request: {q[:70]}{' – ' + name if name else ''}{' (auto)' if auto else ''}", "req")
    if auto:
        threading.Thread(target=pipeline, args=(rid, "soon", tid), kwargs={"guest": True}, daemon=True).start()
    return {"ok": True, "id": rid, "auto": auto}


def _search(q: str, n: int = 8) -> dict:
    q = q.strip()[:80]
    if len(q) < 2:
        return {"items": []}
    lib = load_library()
    qd = read_json(QUEUE, DEFAULT_QUEUE) or {}
    queued = {x["i"] for k in ("up_next", "soon", "cooldown") for x in qd.get(k, [])}
    from djcore import song_key
    st = read_json(STATE, {}) or {}
    nxt = (st.get("next") or {}).get("id")
    byid = {t["i"]: t for t in lib}
    hist = st.get("history") or []
    out = []
    for t in search_lib(lib, q, n):
        ago = songs_since(t["i"], hist, byid)
        out.append({"i": t["i"], "a": t.get("a", ""), "t": t.get("t", ""), "bpm": round(float(t.get("b") or 0)),
                    "style": BUCKETS.get(t.get("m", ""), ""), "queued": t["i"] in queued,
                    "next": t["i"] == nxt, "played": ago is not None,
                    "left": REPLAY_SONGS - ago if ago is not None else 0})
    return {"items": out}


@app.get("/api/search")
def api_search(q: str = ""):
    return _search(q, 8)


@app.get("/api/booth/search")
def api_booth_search(q: str, request: Request):
    require_key(request)
    return _search(q, 10)


LIVE_REQ = ("pending", "approved", "downloading", "analyzing", "queued", "next", "cooldown")


def _play_ctx(st: dict, qd: dict) -> dict:
    """What the player is doing, for deriving request statuses on read (nobody rewrites requests.json)."""
    decks = st.get("decks") or {}
    d = decks.get(str(st.get("active"))) or {}
    hist = st.get("history") or []
    return {"now": d.get("id"), "next": (st.get("next") or {}).get("id"), "hist": hist,
            "last": hist[-1] if hist else None, "n": st.get("n_played", 0),
            "inq": {x["i"] for k in ("up_next", "soon", "cooldown") for x in qd.get(k, [])}}


def derive_status(r: dict, c: dict) -> str:
    """queued -> next -> playing -> played, from state.json (+queue.json); other statuses pass through."""
    status = r.get("status", "")
    tr = r.get("track")
    if tr is None or status not in ("queued", "next", "cooldown", "playing", "approved"):
        return status
    if status == "approved" and tr not in c["inq"] and tr != c["next"] and tr != c["now"]:
        return status                      # pipeline still working on it
    if tr == c["now"] or (tr == c["last"] and tr not in c["inq"]):
        return "playing"                   # (last announced = mixing in right now)
    if tr == c["next"]:
        return "next"
    if tr in c["inq"]:
        return status if status in ("queued", "next", "cooldown") else "queued"
    n0 = r.get("n0")
    recent = c["hist"] if n0 is None else c["hist"][-max(0, c["n"] - n0):] if c["n"] > n0 else []
    if tr in recent:
        return "played"
    return status


def _names(item: dict, by_rid: dict) -> list[str]:
    seen = []
    for rid in item.get("rids") or []:
        n = (by_rid.get(rid) or {}).get("name") or ""
        if n and n not in seen:
            seen.append(n)
    if not seen and item.get("by") and item["by"] != "guest":
        seen.append(item["by"])
    return seen


def _line(st: dict, qd: dict, lib: dict, reqs: list[dict]) -> list[dict]:
    """The request line, in play order: rendered-next (if it came from a request), up_next, soon, cooldown."""
    by_rid = {r["id"]: r for r in reqs}
    nxt = st.get("next") or {}
    n_now = st.get("n_played", 0)
    line = []
    if nxt.get("id") is not None:
        rs = [r for r in reqs if r.get("track") == nxt["id"] and r.get("status") in ("queued", "next", "cooldown", "approved")
              and (r.get("n0") is None or r["n0"] <= n_now)]
        if rs:
            names = []
            for r in rs:
                if r.get("name") and r["name"] not in names:
                    names.append(r["name"])
            line.append({"i": nxt["id"], "title": nxt.get("title", "?"), "state": "next", "by": names,
                         "votes": len(rs), "kind": nxt.get("kind"), "rendered": True})
    for k in ("up_next", "soon", "cooldown"):
        for x in qd.get(k, []):
            t = lib.get(x["i"], {})
            age = n_now - x.get("at", n_now)
            e = {"i": x["i"], "title": f"{t.get('a', '?')} – {t.get('t', '?')}", "by": _names(x, by_rid),
                 "votes": x.get("votes", 1), "rendered": False}
            if k == "up_next":
                e["state"] = "after" if nxt.get("id") is not None else "next"
            elif k == "cooldown":
                e["state"] = "cooldown"
            else:
                e.update(state="soon", lo=max(1, 2 - age), hi=max(2, 6 - age))
            line.append(e)
    return line


def _forecast(lib: dict, st: dict, qd: dict) -> dict:
    """forecast.json (written by the player) minus anything already queued/skipped/rendered; titles filled in."""
    f = read_json(FORECAST, {}) or {}
    if not isinstance(f, dict):
        f = {}
    taken = {x["i"] for k in ("up_next", "soon", "cooldown") for x in qd.get(k, [])}
    taken |= set(qd.get("skip") or [])
    taken.add((st.get("next") or {}).get("id"))
    items = []
    for x in f.get("items") or []:
        if not isinstance(x, dict) or x.get("i") is None or x["i"] in taken:
            continue
        t = lib.get(x["i"], {})
        o = dict(x)
        o["title"] = x.get("title") or (f"{t.get('a', '?')} \u2013 {t.get('t', '?')}" if t else "?")
        items.append(o)
    return {"ts": f.get("ts"), "items": items}


@app.get("/api/now")
def api_now(ids: str = ""):
    """Public: what's playing, what's next, the request line, and the status of this phone's requests."""
    st = read_json(STATE, {}) or {}
    lib = {t["i"]: t for t in load_library()}
    decks = st.get("decks") or {}
    d = decks.get(str(st.get("active"))) or {}
    qd = read_json(QUEUE, DEFAULT_QUEUE) or {}
    reqs = (read_json(REQUESTS, {"items": []}) or {}).get("items", [])
    line = _line(st, qd, lib, reqs)
    mine = []
    want = [x for x in ids.split(",") if x][:10]
    if want:
        c = _play_ctx(st, qd)
        for r in reqs:
            if r["id"] in want:
                mine.append({"id": r["id"], "title": r.get("title") or r["q"], "status": derive_status(r, c),
                             "msg": r.get("msg", "")})
        mine.sort(key=lambda m: want.index(m["id"]))
    nxt = st.get("next") or {}
    age = time.time() - float(st.get("epoch") or 0)
    return {"now": d.get("title"), "next": nxt.get("title"), "block": st.get("block"), "mode": st.get("mode"),
            "pos": d.get("pos"), "dur": d.get("dur"),
            "offline": age > 15, "line": line[:12], "mine": mine,
            "forecast": [x["title"] for x in _forecast(lib, st, qd)["items"][:3]]}


_VOL_LOCK = threading.Lock()
_VOL_CACHE: dict = {"ts": 0.0, "v": None}


_EP = threading.local()


def _endpoint():
    """(device, IAudioEndpointVolume), cached per thread for 30 s (GetSpeakers ~60-110 ms; a read 0.05 ms)."""
    hit = getattr(_EP, "v", None)
    if hit and time.time() - hit[2] < 30:
        return hit[0], hit[1]
    dev, ev = _endpoint_new()
    _EP.v = (dev, ev, time.time())
    return dev, ev


def _endpoint_new():
    """Windows master volume of the default output device (pycaw). COM is per thread: the threadpool needs it."""
    import comtypes
    comtypes.CoInitialize()
    from pycaw.pycaw import AudioUtilities
    dev = None
    try:   # the device the player plays on (player.usb_device: "USB-C" first), else the Windows default (12-01 review:
        # the slider moved the default device while the music played on the USB-C adapter)
        dev = next((d for d in AudioUtilities.GetAllDevices(data_flow=0, device_state=1)
                    if "USB-C" in (d.FriendlyName or "") and getattr(d, "EndpointVolume", None) is not None), None)
    except Exception:  # noqa: BLE001
        dev = None
    dev = dev or AudioUtilities.GetSpeakers()
    ev = getattr(dev, "EndpointVolume", None)
    if ev is None:                      # older pycaw API
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume
        ev = cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
    return dev, ev


def volume(level=None, delta=None, mute=None) -> dict:
    """Read (cached 1 s) or set the PC's output volume; {level 0-100, muted, device} or {error}."""
    with _VOL_LOCK:
        if level is None and delta is None and mute is None and time.time() - _VOL_CACHE["ts"] < 5.0:
            return _VOL_CACHE["v"]
        try:
            dev, ev = _endpoint()
            if level is not None or delta is not None:
                cur = ev.GetMasterVolumeLevelScalar() * 100
                new = float(level) if level is not None else cur + float(delta)
                ev.SetMasterVolumeLevelScalar(max(0.0, min(100.0, new)) / 100, None)
                if new > 0 and ev.GetMute():
                    ev.SetMute(0, None)          # turning it up un-mutes, like the volume keys
            if mute is not None:
                ev.SetMute(1 if mute else 0, None)
            v = {"level": round(ev.GetMasterVolumeLevelScalar() * 100), "muted": bool(ev.GetMute()),
                 "device": str(getattr(dev, "FriendlyName", "") or "")}
        except Exception as e:  # noqa: BLE001
            _EP.v = None                              # device changed / COM error: fresh endpoint next time
            v = {"error": type(e).__name__}
        _VOL_CACHE.update(ts=time.time(), v=v)
        return v


@app.post("/api/booth/volume")
@json_body
def api_volume(request: Request, body: dict):
    require_key(request)
    v = volume(body.get("level"), body.get("delta"), body.get("mute"))
    if "error" in v:
        raise HTTPException(500, f"volume: {v['error']}")
    return JSONResponse(v)


@app.get("/api/state")
def api_state(request: Request):
    require_key(request)
    reqs = (read_json(REQUESTS, {"items": []}) or {}).get("items", [])
    lib = {t["i"]: t for t in load_library()}
    q = read_json(QUEUE, DEFAULT_QUEUE) or {}
    st = read_json(STATE, {}) or {}
    c = _play_ctx(st, q)
    by_rid = {r["id"]: r for r in reqs}

    def show(lst):
        return [{"i": x["i"], "title": f"{lib.get(x['i'], {}).get('a', '?')} – {lib.get(x['i'], {}).get('t', '?')}",
                 "force": x.get("force"), "by": ", ".join(_names(x, by_rid)) or x.get("by"),
                 "votes": x.get("votes", 1),
                 "src": "dj" if (x.get("by") == "DJ" and not x.get("rids")) else "req"} for x in lst]

    out_reqs = []
    for r in reqs[-40:][::-1]:
        o = {k: v for k, v in r.items() if k != "ip"}
        o["status"] = derive_status(r, c)
        out_reqs.append(o)
    nxt = st.get("next") or {}
    nxt_by = sorted({r.get("name") for r in reqs if nxt and r.get("track") == nxt.get("id")
                     and r.get("status") in ("queued", "next", "cooldown") and r.get("name")})
    return JSONResponse({
        "state": st,
        "age": round(time.time() - float(st.get("epoch") or 0), 1),   # player heartbeat (it writes every 1 s)
        "control": read_json(CONTROL, DEFAULT_CONTROL) or DEFAULT_CONTROL,
        "queue": {"up_next": show(q.get("up_next", [])), "soon": show(q.get("soon", [])),
                  "cooldown": show(q.get("cooldown", []))},
        "next_by": nxt_by,
        "forecast": _forecast(lib, st, q),
        "requests": out_reqs,
        "feed": tail_feed(30)[::-1],
        "lib": len(lib),
        "brief": _brief_view(),
        "volume": volume(),
    })


@app.post("/api/requests/{rid}/{action}")
def api_req_action(rid: str, action: str, request: Request):
    require_key(request)
    if action == "veto":
        rs = read_json(REQUESTS, {"items": []}) or {}
        r = next((x for x in rs.get("items", []) if x["id"] == rid), None)
        _set_req(rid, status="vetoed")
        if r and r.get("track") is not None:   # also take its vote back out of the queue
            def fn(q):
                for k in ("up_next", "soon", "cooldown"):
                    keep = []
                    for x in q.get(k, []):
                        if x["i"] == r["track"] and rid in (x.get("rids") or []):
                            x["rids"] = [y for y in x["rids"] if y != rid]
                            x["votes"] = max(0, x.get("votes", 1) - 1)
                            if not x["rids"] or x["votes"] < 1:
                                continue
                        keep.append(x)
                    q[k] = keep
            update_json(QUEUE, DEFAULT_QUEUE, fn)
        feed("request vetoed", "dj")
        return {"ok": True}
    if action not in ("approve", "force", "soon", "next"):
        raise HTTPException(400)
    _set_req(rid, status="approved")
    mode = "next" if action in ("force", "next") else "soon"
    threading.Thread(target=pipeline, args=(rid, mode), daemon=True).start()
    return {"ok": True}


@app.post("/api/control")
@json_body
def api_control(request: Request, body: dict):
    require_key(request)
    upd = {}
    if "mood" in body:
        m = str(body["mood"])
        upd["mood"] = m if m in BUCKETS else "auto"
        feed(f"mood → {BUCKETS.get(upd['mood'], 'Auto Wave').replace('_', ' ')}", "dj")
        dj_brief.drop_mood_rules()          # picked by hand: a timed chat mood no longer switches back
        dj_brief.drop_style_rules_for(upd["mood"])   # and "less kyuchek" doesn't fight a kyuchek mood
    for k in ("paused", "skip", "skip_next", "rescan", "auto_requests"):
        if k in body:
            upd[k] = bool(body[k])
    if "block" in body:          # night plan: the player jumps to this block, then the wave goes on by itself
        import autopilot as ap
        b = str(body["block"])
        if b not in [x[0] for x in ap.BLOCKS]:
            raise HTTPException(400, "unknown block")
        upd["block"] = b
        dj_brief.drop_mood_rules()
        feed(f"night plan: {b} requested", "dj")
    update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(upd))
    return {"ok": True}


_BLOCKS_CACHE: dict = {"ts": 0.0, "key": None, "v": None}


@app.get("/api/booth/blocks")
def api_booth_blocks(request: Request):
    """The night plan for the booth: every auto block in order with its size, energy range and a preview of the
    songs it would play (most popular fresh songs that fit, as Planner.pick filters them). Cached 30 s."""
    require_key(request)
    import autopilot as ap
    st = read_json(STATE, {}) or {}
    key = (st.get("wave_i"), len(st.get("history") or []))
    c = _BLOCKS_CACHE
    if c["v"] is not None and c["key"] == key and time.time() - c["ts"] < 30:
        return c["v"]
    played = set(st.get("history") or [])
    no = {int(x) for x in (read_json(DATA / "blocklist.json", {}) or {}).get("ids", [])}
    no |= set((read_json(QUEUE, DEFAULT_QUEUE) or {}).get("skip") or [])
    try:
        no |= ap.muffled_ids()
    except Exception:  # noqa: BLE001
        pass
    lib = [t for t in load_library() if t["i"] not in played and t["i"] not in no and t.get("m") != "P"
           and not t.get("foreign") and not dj_brief.banned(t)]
    cur = (st.get("wave_i") or 0) % len(ap.BLOCKS)
    out = []
    for k, (name, size, _b, _every, flt) in enumerate(ap.BLOCKS):
        e0, e1 = ap.BLOCK_ENERGY.get(name, (0.5, 0.7))
        lo, hi = min(e0, e1), max(e0, e1)

        def off(t, lo=lo, hi=hi):   # distance from the block's energy range (0 inside), in 0.1 steps
            e = ap.feats(t).get("energy")
            return 9 if e is None else round(max(lo - e, e - hi, 0.0) * 10)
        fit = sorted((t for t in lib if flt(t)), key=lambda t: (off(t), -t.get("p", 0)))
        out.append({"name": name, "size": size, "energy": [round(min(e0, e1), 2), round(max(e0, e1), 2)],
                    "fresh": len(fit), "now": k == cur, "left": st.get("wave_left") if k == cur else None,
                    "preview": [{"i": t["i"], "title": ap.label(t)} for t in fit[:4]]})
    v = {"blocks": out, "loop_from": ap.BLOCKS[ap.LOOP_FROM][0]}
    c.update(ts=time.time(), key=key, v=v)
    return v


@app.post("/api/queue/remove/{tid}")
def api_queue_remove(tid: int, request: Request):
    require_key(request)
    def fn(q):
        for k in ("up_next", "soon", "cooldown"):
            q[k] = [x for x in q.get(k, []) if x["i"] != tid]
    update_json(QUEUE, DEFAULT_QUEUE, fn)

    def mark(rs):
        for r in rs.get("items", []):
            if r.get("track") == tid and r.get("status") in ("queued", "next", "cooldown"):
                r["status"] = "vetoed"
    update_json(REQUESTS, {"items": []}, mark)
    return {"ok": True}


def _pop_queued(q: dict, tid: int):
    for k in ("up_next", "soon", "cooldown"):
        for n, x in enumerate(q.get(k, [])):
            if x["i"] == tid:
                return k, q[k].pop(n)
    return None, None


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _opt_int(v):
    return int(v) if isinstance(v, (int, str)) and str(v).lstrip("-").isdigit() else None


def _insert_up(tid: int, pos, forecast_pin: bool = False) -> list[int]:
    """Put library song `tid` into up_next at pos (None = end), by DJ. An existing queued copy keeps its votes/rids."""
    lib = {t["i"]: t for t in load_library()}
    if tid not in lib:
        raise HTTPException(404, "not in the library")
    st = read_json(STATE, {}) or {}
    if tid == (st.get("next") or {}).get("id"):
        raise HTTPException(409, "already rendered as NEXT")
    hist = st.get("history") or []
    if st.get("mode") == "render-ahead" and hist and tid == hist[-1]:
        raise HTTPException(409, "playing right now")
    out = {}

    def fn(q):
        for k in ("up_next", "soon", "cooldown"):
            q.setdefault(k, [])
        q["skip"] = [x for x in q.get("skip", []) if x != tid]     # explicitly wanted -> no longer skipped
        _, it = _pop_queued(q, tid)
        if it is None:
            it = {"i": tid, "force": False, "by": "DJ", "at": st.get("n_played", 0), "votes": 1, "rids": []}
        p = len(q["up_next"]) if pos is None else _clamp(pos, 0, len(q["up_next"]))
        q["up_next"].insert(p, it)
        out["up_next"] = [x["i"] for x in q["up_next"]]

    update_json(QUEUE, DEFAULT_QUEUE, fn)
    feed(f"DJ queued: {lib[tid].get('a', '')} \u2013 {lib[tid].get('t', '')}" + (" (pinned AI pick)" if forecast_pin else ""), "dj")
    return out["up_next"]


@app.post("/api/queue/add")
@json_body
def api_queue_add(request: Request, body: dict):
    """{i, pos?} -> insert a library song into up_next (default end), by "DJ"."""
    require_key(request)
    tid = _opt_int(body.get("i"))
    if tid is None:
        raise HTTPException(400, "i required")
    return {"ok": True, "up_next": _insert_up(tid, _opt_int(body.get("pos")))}


@app.post("/api/booth/request")
@json_body
def api_booth_request(request: Request, body: dict):
    """{q, mode: "next"|"soon"} -> a song NOT in the library (YouTube/Spotify link or "artist - title"):
    download + tag, then queue it like a guest request, by "DJ"."""
    require_key(request)
    q = str(body.get("q", "")).strip()[:300]
    mode = "next" if body.get("mode") == "next" else "soon"
    if len(q) < 2:
        raise HTTPException(400, "write a song or paste a link")
    rid = secrets.token_hex(4)

    def fn(rs):
        rs.setdefault("items", []).append({"id": rid, "q": q, "name": "DJ", "ip": "booth", "ts": time.strftime("%H:%M"),
                                           "t": round(time.time()), "status": "approved", "track": None,
                                           "n0": (read_json(STATE, {}) or {}).get("n_played", 0)})
        rs["items"] = rs["items"][-300:]
    update_json(REQUESTS, {"items": []}, fn)
    feed(f"DJ download: {q[:70]} ({mode})", "req")
    threading.Thread(target=pipeline, args=(rid, mode, None), daemon=True).start()
    return {"ok": True, "id": rid}


@app.post("/api/forecast/pin")
@json_body
def api_forecast_pin(request: Request, body: dict):
    """{i, pos?} -> move an AI pick into up_next (default end)."""
    require_key(request)
    tid = _opt_int(body.get("i"))
    if tid is None:
        raise HTTPException(400, "i required")
    return {"ok": True, "up_next": _insert_up(tid, _opt_int(body.get("pos")), True)}


@app.post("/api/forecast/skip")
@json_body
def api_forecast_skip(request: Request, body: dict):
    """{i} -> add to queue.json "skip": the AI drops it from the plan and refills."""
    require_key(request)
    tid = _opt_int(body.get("i"))
    if tid is None:
        raise HTTPException(400, "i required")

    def fn(q):
        sk = [x for x in q.get("skip", []) if x != tid] + [tid]
        q["skip"] = sk[-300:]
    update_json(QUEUE, DEFAULT_QUEUE, fn)
    feed(f"DJ skipped an AI pick (id {tid})", "dj")
    return {"ok": True}


@app.post("/api/queue/move")
@json_body
def api_queue_move(request: Request, body: dict):
    """{i, to} -> `to` is an index in the booth list order (up_next + soon + cooldown). Inside up_next it reorders;
    a soon/cooldown request moved to an index inside up_next is promoted into up_next; otherwise it reorders in its lane."""
    require_key(request)
    tid, to = _opt_int(body.get("i")), _opt_int(body.get("to"))
    if tid is None or to is None:
        raise HTTPException(400, "i and to required")
    res = {}

    def fn(q):
        for k in ("up_next", "soon", "cooldown"):
            q.setdefault(k, [])
        n = len(q["up_next"])
        lane, it = _pop_queued(q, tid)
        if it is None:
            res["miss"] = True
            return
        if lane == "up_next":
            q["up_next"].insert(_clamp(to, 0, len(q["up_next"])), it)
        elif to < n:
            q["up_next"].insert(max(0, to), it)
        else:
            off = n + (len(q["soon"]) if lane == "cooldown" else 0)
            q[lane].insert(_clamp(to - off, 0, len(q[lane])), it)

    update_json(QUEUE, DEFAULT_QUEUE, fn)
    if res.get("miss"):
        raise HTTPException(404, "not in the queue")
    return {"ok": True}


# ------------------------------------------------------------------ pages

BASE_CSS = """
:root{--bg:#0d0b14;--card:#191526;--ink:#f3eefc;--mut:#a59cbf;--acc:#ff3d8b;--acc2:#ffb020;--ok:#28d07c;--bad:#ff5a5a;--line:#2c2540}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#3a0f3a 0,transparent 60%),var(--bg);
color:var(--ink);font:16px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:16px}
h1{font-size:1.5rem;margin:.2em 0}.mut{color:var(--mut)}.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin:12px 0}
input,button{font:inherit;border-radius:12px;border:1px solid var(--line);padding:14px;width:100%}
input{background:#0f0c18;color:var(--ink)}button{background:var(--acc);color:#fff;border:0;font-weight:700;cursor:pointer}
button:active{transform:scale(.98)}
"""

GUEST = r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b0a10"><title>Request a song 🎶</title><style>
:root{--bg:#0b0a10;--card:#16131f;--card2:#1e1a2b;--ink:#f5f2fb;--mut:#9a93b3;--acc:#ff3d8b;--acc2:#ffb020;--ok:#28d07c;--ai:#8b7bff;--line:#2a2540}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.35 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:12px 12px 60px}
main{max-width:640px;margin:0 auto}button,input{font:inherit;color:inherit}
button{border:0;border-radius:12px;background:var(--card2);cursor:pointer;min-height:44px;padding:0 14px;font-weight:600}
button:active{transform:scale(.96)}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:14px;margin:10px 0}
h2{font-size:.75rem;color:var(--mut);margin:0 0 6px;text-transform:uppercase;letter-spacing:.1em;font-weight:700}
.mut{color:var(--mut)}
.hd{display:flex;align-items:center;gap:10px}
.eq{width:22px;height:22px;display:flex;gap:3px;align-items:flex-end;flex:none}.eq i{flex:1;background:var(--acc);border-radius:2px;animation:b 1s infinite ease-in-out}
.eq i:nth-child(2){animation-delay:.2s}.eq i:nth-child(3){animation-delay:.4s}@keyframes b{0%,100%{height:30%}50%{height:100%}}
.now .tt{font-size:1.3rem;font-weight:800;line-height:1.2;margin-top:6px}.now .ar{color:var(--mut);margin-top:2px}
.bar{height:6px;background:#0d0b14;border-radius:4px;overflow:hidden;margin:12px 0 6px}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--acc),var(--acc2));transition:width 1s linear}
.meta{display:flex;justify-content:space-between;font-size:.85rem;color:var(--mut)}
.nx{margin-top:12px;padding-top:10px;border-top:1px solid var(--line)}.nx .tt{font-weight:700}
.nx .why{font-size:.85rem;color:var(--acc2);margin-top:2px}
.row{display:flex;align-items:center;gap:8px;padding:9px 0;border-bottom:1px solid var(--line)}.row:last-child{border:0}
.row .t{flex:1;min-width:0}.row .t b{display:block;font-weight:600;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.row .n{width:22px;color:var(--mut);font-size:.85rem;text-align:center;flex:none}
.bd{font-size:.68rem;padding:2px 8px;border-radius:99px;font-weight:700;white-space:nowrap}
.bd.req{background:#4a1d38;color:#ff9cc6}.bd.ai{background:#2b2460;color:#bdb3ff}.bd.ok{background:var(--ok);color:#06210f}
.bd.hot{background:var(--acc2);color:#17110a}.bd.go{background:var(--acc);color:#fff}.bd.gr{background:#2a2340;color:var(--mut)}
#q{width:100%;min-height:52px;font-size:1.08rem;border-radius:14px;border:1px solid var(--line);background:#0e0c15;padding:0 14px}
.it{display:flex;gap:10px;align-items:center;padding:12px;border-radius:12px;background:#120f1c;margin:6px 0;cursor:pointer;border:1px solid var(--line);min-height:56px}
.it:active{background:#241d38}.it .t{flex:1;min-width:0}.it b{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.it small{color:var(--mut)}
.plus{width:40px;height:40px;border-radius:12px;background:var(--acc);color:#fff;display:flex;align-items:center;justify-content:center;font-size:1.4rem;flex:none}
button.send{width:100%;min-height:48px;background:var(--acc);color:#fff;font-weight:700;margin-top:8px}
.hint{font-size:.85rem;margin:.7em 0 0}a{color:var(--acc2)}
#toast{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);background:#2a1530;border:1px solid var(--acc);padding:12px 18px;border-radius:14px;display:none;max-width:90vw;text-align:center;z-index:9}
</style>
<main>
 <div class="card now"><div class="hd"><div class="eq"><i></i><i></i><i></i></div><h2 style="margin:0">Now playing</h2></div>
  <div class="tt" id="nt">…</div><div class="ar" id="na"></div>
  <div class="bar"><i id="np"></i></div><div class="meta"><span id="ntime"></span><span id="nblk"></span></div>
  <div class="nx" id="nxc" style="display:none"><h2>Next</h2><div class="tt" id="nxt"></div><div class="why" id="nxw"></div></div>
 </div>
 <div class="card"><h2>🎶 Request a song</h2>
  <input id="q" maxlength="200" enterkeyhint="search" placeholder="Search: Azis, Gore-dolu… or paste a link" autocomplete="off" autocapitalize="off" spellcheck="false">
  <div id="res"></div>
  <p class="mut hint">Not there? Type artist + song or paste a YouTube / Spotify link and hit Enter – we'll download it 🔎</p>
  <p class="mut hint">Your name: <a href="#" id="who">add</a> · requests play within 2–6 songs, when they fit the vibe · up to 2 waiting, one every 3 songs</p>
 </div>
 <div class="card" id="minec" style="display:none"><h2>Your requests</h2><div id="mine"></div></div>
 <div class="card" id="soonc" style="display:none"><h2>Coming up</h2><div id="soon"></div></div>
</main><div id="toast"></div>
<script>
const $=id=>document.getElementById(id);const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
let name='',mine=[];try{name=localStorage.getItem('dj_name')||'';mine=JSON.parse(localStorage.getItem('dj_mine')||'[]')}catch(e){}
const store=(k,v)=>{try{localStorage.setItem(k,v)}catch(e){}};
const showName=()=>$('who').textContent=name?name+' ✎':'add';showName();
$('who').onclick=e=>{e.preventDefault();const n=prompt('Your name? (shown with your request)',name);if(n!==null){name=n.trim().slice(0,40);store('dj_name',name);showName()}};
const toast=m=>{const t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',3200)};
const en=d=>String(d||'').split(' / ').pop();
const split=s=>{s=String(s||'');const k=s.indexOf(' – ');return k<0?[s,'']:[s.slice(k+3),s.slice(0,k)]};
const mmss=s=>{s=Math.max(0,Math.round(s||0));return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')};
const ST={pending:['waiting for the DJ','gr'],approved:['looking for it…','gr'],downloading:['downloading…','gr'],analyzing:['getting it ready…','gr'],
 queued:['in the queue · soon','ok'],cooldown:['for the chill part','gr'],next:['NEXT! 🔥','hot'],
 playing:['PLAYING NOW 🎉','go'],played:['played ✅','gr'],failed:["couldn't find it 😕",'gr'],vetoed:['the DJ skipped it','gr'],
 too_soon:['just played – try later 🙂','gr']};
let sending=false;
async function send(body){if(sending)return false;sending=true;const ac=new AbortController(),tm=setTimeout(()=>ac.abort(),10000);
 try{const r=await fetch('/api/request',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({...body,name}),signal:ac.signal});
  const j=await r.json().catch(()=>({}));
  if(r.ok){mine=[j.id,...mine].slice(0,10);store('dj_mine',JSON.stringify(mine));toast('✅ Got it! See you on the dance floor 💃');refresh();return true}
  toast('⚠ '+(en(j.detail)||'Try again'));return false}
 catch(e){toast('📶 No connection – tap again');return false}finally{clearTimeout(tm);sending=false}}
const clearQ=()=>{$('q').value='';$('res').innerHTML='';hits=0};
let tmr,seq=0,hits=0;$('q').oninput=()=>{clearTimeout(tmr);tmr=setTimeout(search,200)};
const fetchIt=async()=>{const v=$('q').value.trim();if(v.length<2)return;if(await send({q:v}))clearQ()};
$('q').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();if(!hits)fetchIt();else toast('Pick a song from the list, or tap "Not this one?" below')}};
async function search(){const v=$('q').value.trim();const my=++seq;if(v.length<2){$('res').innerHTML='';hits=0;return}
 let j={items:[]};if(!/^https?:/i.test(v)){try{j=await (await fetch('/api/search?q='+encodeURIComponent(v))).json()}catch(e){return}}
 if(my!==seq)return;hits=j.items.length;
 const dl=hits?`<p style="margin:10px 0 0"><a href="#" id="dl">Not this one? Find "${esc(v)}" ⬇</a></p>`
  :`<p class="mut" style="margin:8px 0">${/^https?:/i.test(v)?"A link – we'll download it for you:":"Not in the library – we'll find and download it:"}</p>
    <button class="send" id="dl">🔎 Find &amp; play: "${esc(v.length>40?v.slice(0,40)+'…':v)}"</button>`;
 $('res').innerHTML=j.items.map(x=>`<div class="it" data-i="${x.i}" data-p="${x.played?1:0}" data-l="${x.left||0}" data-n="${x.next?1:0}">
  <div class="t"><b>${esc(x.t)}</b><small>${esc(x.a)}</small></div>
  ${x.played?'<span class="bd gr">just played</span>':x.next?'<span class="bd go">next!</span>':x.queued?'<span class="bd hot">+1 vote</span>':'<span class="plus">＋</span>'}</div>`).join('')+dl;
 $('dl').onclick=e=>{e.preventDefault();fetchIt()};
 document.querySelectorAll('.it').forEach(el=>el.onclick=()=>{if(el.dataset.p==='1'){toast('Just played 🙂 Try again in '+el.dataset.l+' songs');return}
  if(el.dataset.n==='1'){toast("It's up next! 🔥");return}
  send({i:+el.dataset.i}).then(ok=>{if(ok)clearQ()})});}
let gbusy=false;
async function refresh(){if(gbusy)return;gbusy=true;const ac=new AbortController(),tm=setTimeout(()=>ac.abort(),5000);
 try{const j=await (await fetch('/api/now?ids='+mine.join(','),{signal:ac.signal,cache:'no-store'})).json();
 const [t,a]=split(j.now);
 $('nt').textContent=j.offline?'⚠ The DJ is offline for a moment…':(t||'AI DJ warming up…');$('na').textContent=j.offline?'':a;
 const dur=+j.dur||0,pos=+j.pos||0;$('np').style.width=dur?Math.min(100,pos/dur*100)+'%':'0';
 $('ntime').textContent=dur?mmss(pos)+' / '+mmss(dur):'';$('nblk').textContent=(j.block||'').replace(/_/g,' ');
 const nl=(j.line||[]).find(x=>x.rendered);
 $('nxc').style.display=j.next?'':'none';$('nxt').textContent=j.next||'';
 $('nxw').textContent=nl?'🔥 requested'+(nl.by.length?' by '+nl.by.join(', '):''):'';
 const reqs=(j.line||[]).filter(x=>!x.rendered);
 const items=[...reqs.map(x=>({t:x.title,r:1})),...(j.forecast||[]).map(t=>({t,r:0}))];
 $('soonc').style.display=items.length?'':'none';
 $('soon').innerHTML=items.map((x,k)=>`<div class="row"><span class="n">${k+1}</span><div class="t"><b>${esc(x.t)}</b></div>${x.r?'<span class="bd req">🔥 request</span>':'<span class="bd ai">✨ AI</span>'}</div>`).join('');
 $('minec').style.display=(j.mine||[]).length?'':'none';
 $('mine').innerHTML=(j.mine||[]).map(r=>{const s=r.status==='too_soon'&&r.msg?[esc(en(r.msg)),'gr']:ST[r.status]||[r.status,'gr'];return `<div class="row"><div class="t"><b>${esc(r.title)}</b></div><span class="bd ${s[1]}">${s[0]}</span></div>`}).join('');
gfail=0}catch(e){if(++gfail>=3)$('nt').textContent="⚠ Can't reach the DJ – retrying…"}finally{clearTimeout(tm);gbusy=false}}
let gfail=0;refresh();setInterval(refresh,3000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh()});
</script></html>"""


@app.get("/", response_class=HTMLResponse)
def guest():
    return GUEST


@app.get("/qr", response_class=HTMLResponse)
def qr():
    import qrcode
    url = f"http://{lan_ip()}:{PORT}"
    img = qrcode.make(url, box_size=14, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scan to request</title><style>{BASE_CSS} body{{text-align:center}} img{{width:min(80vw,70vh);background:#fff;border-radius:20px;padding:12px}}</style>
<h1 style="font-size:2.4rem">📲 Поръчай песен</h1><p class="mut">Сканирай · Scan to request a song</p>
<img src="data:image/png;base64,{b64}" alt="QR code for {html.escape(url)}"><p style="font-size:1.6rem">{html.escape(url)}</p>
<p class="mut">Same Wi-Fi as the DJ laptop</p>"""


# ------------------------------------------------------------------ "Tell the DJ" (booth chat -> dj_brief.py)

def _brief_view() -> dict:
    rules = dj_brief.active()
    return {"rules": [{"id": r["id"], "text": dj_brief.describe(r), "kind": r.get("kind"), "src": r.get("src"),
                       "left": dj_brief.left_min(r)} for r in rules],
            "chat": dj_brief.load()["chat"][-4:]}


# first match wins (substring): the specific words come before "pop". 12-01 review (verified): "foreign" mapped to
# P (English WhiteGirl Pop) instead of F (Serbian / Balkan / Greek), and serbian/balkan/greek made no rule at all.
_STYLE_WORDS = {"foreign": "F", "serbian": "F", "srpsk": "F", "balkan": "F", "greek": "F", "turkish": "F",
                "english": "P", "whitegirl": "P", "white girl": "P", "pop-folk": "W", "popfolk": "W", "pop folk": "W",
                "slow": "L", "emotional": "L", "ballad": "L", "retro": "R", "old": "R", "kyuchek": "K", "kuchek": "K",
                "club": "C", "banger": "C", "party": "C", "warm": "W", "pop": "P"}


def _ready(i: int) -> bool:
    sd = DATA / "stems" / str(i)
    return (DATA / "analysis" / f"{i}.json").exists() and sd.exists() and any(sd.glob("vocals.*"))


def _chat_queue(a: dict, lib: dict, st: dict, q: dict) -> str:
    """'play some Preslava soon' -> her best-fitting songs that haven't played tonight into soon / up_next."""
    import math
    artist, title = str(a.get("artist") or "").strip(), str(a.get("title") or "").strip()
    n = max(1, min(3, int(a.get("count") or 1)))
    when = "next" if a.get("when") == "next" else "soon"
    if not artist and not title:
        return ""
    d = st.get("decks") or {}
    busy = {(d.get("1") or {}).get("id"), (st.get("next") or {}).get("id")}
    busy |= set((st.get("history") or [])[-400:]) | set(q.get("skip", []))
    busy |= {x["i"] for k in ("up_next", "soon", "cooldown") for x in q.get(k, [])}
    blocked = {int(x) for x in (read_json(DATA / "blocklist.json", {}) or {}).get("ids", [])}
    if title:
        hits = [t for t in search_lib(list(lib.values()), f"{artist} {title}".strip(), 5)
                if not artist or dj_brief.artist_match(t, artist)] or search_lib(list(lib.values()), title, 3)
        picks = [t for t in hits if t["i"] not in busy][:1]
        if not picks and hits:
            return f"{hits[0].get('a')} – {hits[0].get('t')} already played / queued"
    else:
        cb = float((lib.get((d.get("1") or {}).get("id")) or {}).get("b") or 0)

        def fit(t):                       # ready (smart transitions) > popular > close tempo (x2 / /2 too)
            b = float(t.get("b") or 0)
            gap = min(abs(math.log(b * k / cb)) for k in (1, 2, 0.5)) if b and cb else 0.3
            return (_ready(t["i"]), float(t.get("p") or 0) - 8 * gap)
        rules = dj_brief.active()           # 'some Galena' must not pick her duet with a banned Azis
        cands = [t for t in lib.values() if dj_brief.artist_match(t, artist) and t["i"] not in busy
                 and t["i"] not in blocked and not dj_brief.banned(t, rules)]
        picks = sorted(cands, key=fit, reverse=True)[:n]
        if not picks:
            have = any(dj_brief.artist_match(t, artist) for t in lib.values())
            return f"no {artist} song left" + (" that hasn't played tonight" if have else " in the library")
    done = []
    for t in picks:
        try:
            if when == "next":
                _insert_up(t["i"], 0)
            else:
                place_in_queue(t["i"], "soon", "DJ chat", "chat")
            done.append(f"{t.get('a')} – {t.get('t')}")
        except HTTPException as e:
            done.append(f"{t.get('t')}: {e.detail}")
    return ("plays next: " if when == "next" else "queued soon: ") + "; ".join(done)


def _chat_rule(a: dict, lib: dict) -> str:
    kind, field = a.get("do"), a.get("field")
    v = str(a.get("value") or "").strip()
    minutes = float(a.get("minutes") or 60)
    minutes = max(5.0, min(dj_brief.TONIGHT_MIN, minutes))
    if field not in ("artist", "song", "style", "era") or not v:
        return ""
    if field == "style":
        v = v.upper()[:1] if v.upper()[:1] in dj_brief.STYLES and len(v) <= 2 else \
            next((c for w, c in _STYLE_WORDS.items() if w in v.lower()), "")
        if not v:
            return ""
    if field == "era":
        m = re.search(r"(19|20)?(\d0)", v)
        if not m:
            return ""
        v = (m.group(1) or ("19" if m.group(2) in ("80", "90") else "20")) + m.group(2) + "s"
    note = ""
    if field == "artist":
        hit = next((t for t in lib.values() if dj_brief.artist_match(t, v)), None)
        if hit:   # the library's spelling, only if it is exactly that name ('Fiki' must not become
                  # 'Fiki Storaro': the rule would then miss songs credited just 'Fiki')
            v = dj_brief.library_spelling(hit, v)
        else:
            note = " (not in the library)"
    r = dj_brief.add_rule(kind, field, v, minutes, "", "chat")
    return dj_brief.describe(r) + note


def _chat_mood(a: dict) -> str:
    v = str(a.get("value") or "auto")
    v = v if v in dj_brief.MOODS else "auto"
    minutes = max(0.0, min(dj_brief.TONIGHT_MIN, float(a.get("minutes") or 0)))
    prev = (read_json(CONTROL, DEFAULT_CONTROL) or {}).get("mood") or "auto"
    for r in dj_brief.active():                      # replaces any earlier timed mood
        if r.get("kind") == "mood":
            prev = r.get("prev") or prev
    dj_brief.drop_mood_rules()
    update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(mood=v))
    if v != "auto":   # as the booth's mood menu (12-01 review): "kyuchek now" must not fight a "less kyuchek" rule
        dj_brief.drop_style_rules_for(v)
    if minutes >= 1 and v != prev:
        dj_brief.add_rule("mood", None, v, minutes, "", "chat", prev=prev)
        return f"mood {dj_brief.MOODS[v]} for {int(minutes)} min, then {dj_brief.MOODS.get(prev, prev)}"
    return f"mood {dj_brief.MOODS[v]}"


@app.post("/api/booth/chat")
@json_body
def api_booth_chat(request: Request, body: dict):
    """{text} -> DeepSeek turns the DJ's sentence into actions (queue / ban / avoid / prefer / mood / clear /
    note), executed here. -> {reply, done: [what was actually done]}."""
    require_key(request)
    text = str(body.get("text", "")).strip()[:300]
    if len(text) < 2:
        raise HTTPException(400, "write something")
    lib = {t["i"]: t for t in load_library()}
    st = read_json(STATE, {}) or {}
    c = read_json(CONTROL, DEFAULT_CONTROL) or {}
    ctx = dj_brief.chat_context(st, c, lib)
    d = dj_brief.ask_json(dj_brief.CHAT_SYSTEM, json.dumps({"host_says": text, "night": ctx}, ensure_ascii=False),
                          timeout=25.0)
    if d is None:
        return {"reply": "⚠ DeepSeek didn't answer - try again", "done": []}
    done = []
    for a in (d.get("actions") or [])[:6]:
        if not isinstance(a, dict):
            continue
        try:
            k = a.get("do")
            if k == "queue":
                r = _chat_queue(a, lib, st, read_json(QUEUE, DEFAULT_QUEUE) or {})
            elif k in ("ban", "avoid", "prefer"):
                r = _chat_rule(a, lib)
            elif k == "mood":
                r = _chat_mood(a)
            elif k == "clear":
                gone = dj_brief.clear(str(a.get("id") or "all"))
                r = ("cleared: " + "; ".join(dj_brief.describe(x) for x in gone)) if gone else ""
            elif k == "note":
                note = str(a.get("text") or "").strip()[:120]
                r = dj_brief.describe(dj_brief.add_rule("note", None, note, float(a.get("minutes") or 60), note,
                                                        "chat")) if note else ""
            else:
                r = ""
        except Exception as e:  # noqa: BLE001
            r = f"⚠ {k}: {type(e).__name__}"
        if r:
            done.append(r)
    reply = str(d.get("reply") or "").strip()[:200] or ("done" if done else "nothing to do")
    cyr = lambda x: any("Ѐ" <= ch <= "ӿ" for ch in x)  # noqa: E731
    if not cyr(text) and cyr(reply):
        # DeepSeek sometimes answers a Latin-letter message in Cyrillic despite the prompt: show what was done
        reply = ("✓ " + " · ".join(done))[:200] if done else "ok - nothing to change"
    def log(b):
        b["chat"] = (list(b.get("chat") or []) + [{"ts": time.strftime("%H:%M"), "q": text, "a": reply,
                                                   "done": done}])[-8:]
    update_json(dj_brief.BRIEF, dj_brief.DEFAULT, log)
    feed(f"💬 DJ: {text[:80]}" + (f" → {' · '.join(done)[:160]}" if done else ""), "dj")
    return {"reply": reply, "done": done}


@app.post("/api/booth/brief/clear")
@json_body
def api_brief_clear(request: Request, body: dict):
    """{id | "all"} -> remove a chat / ✕-learned rule (a timed mood switches back)."""
    require_key(request)
    gone = dj_brief.clear(str(body.get("id") or "all"))
    if gone:
        feed("DJ cleared: " + "; ".join(dj_brief.describe(x) for x in gone)[:160], "dj")
    return {"ok": True, "cleared": len(gone)}


BOOTH = r"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b0a10"><title>DJ Booth</title><style>
:root{--bg:#0b0a10;--card:#16131f;--card2:#1e1a2b;--ink:#f5f2fb;--mut:#9a93b3;--acc:#ff3d8b;--acc2:#ffb020;--ok:#28d07c;--bad:#ff5a5a;--ai:#8b7bff;--line:#2a2540}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.35 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:12px 12px 60px}
main{max-width:640px;margin:0 auto}
button,input,select{font:inherit;color:inherit}
button{border:0;border-radius:12px;background:var(--card2);cursor:pointer;min-height:44px;padding:0 14px;font-weight:600}
button:active{transform:scale(.96)}button:disabled{opacity:.3}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:14px;margin:10px 0}
h2{font-size:.75rem;color:var(--mut);margin:0 0 6px;text-transform:uppercase;letter-spacing:.1em;font-weight:700}
.mut{color:var(--mut)}.ell{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#banner .b{border-radius:12px;padding:10px 12px;margin-bottom:8px;font-weight:700;font-size:.92rem}
.b.bad{background:#4a1520;color:#ffb3c0}.b.amb{background:#43310a;color:#ffd277}
.now .tt{font-size:1.3rem;font-weight:800;line-height:1.2}.now .ar{color:var(--mut);margin-top:2px}
.bar{height:6px;background:#0d0b14;border-radius:4px;overflow:hidden;margin:12px 0 6px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2));transition:width 1s linear}
.meta{display:flex;justify-content:space-between;font-size:.85rem;color:var(--mut)}
.ctl{display:flex;gap:8px;margin-top:12px;align-items:center}.ctl button{flex:1}.ctl select{flex:1;min-height:44px;border-radius:12px;border:0;background:var(--card2);padding:0 10px;font-weight:600;min-width:0}
#sk{background:var(--acc2);color:#17110a}#pz.on{background:var(--ok);color:#06210f}
.nx .tt{font-weight:700}.nx .why{font-size:.85rem;color:var(--ok);margin-top:2px}
.row{display:flex;align-items:center;gap:6px;padding:8px 0;border-bottom:1px solid var(--line)}.row:last-child{border:0}
.row .t{flex:1;min-width:0;cursor:pointer}.row .t b{display:block;font-weight:600;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.row .t small{display:flex;gap:6px;align-items:center;color:var(--mut);font-size:.78rem;margin-top:2px;flex-wrap:wrap}
.row .x{font-size:.82rem;color:var(--mut);margin-top:4px;display:none}.row.open .x{display:block}
.row button.i{width:40px;min-width:40px;padding:0;font-size:1.05rem;min-height:44px;background:var(--card2)}
.row button.i.pn{color:var(--acc2)}.row button.i.rm{color:var(--bad)}
.bd{font-size:.68rem;padding:2px 7px;border-radius:99px;font-weight:700;white-space:nowrap}
.bd.dj{background:#1d3b63;color:#a8d1ff}.bd.req{background:#4a1d38;color:#ff9cc6}.bd.ai{background:#2b2460;color:#bdb3ff}
.row.ai .t b{color:#d7d1ff}
.pl .row.cur .t b{color:var(--acc2)}.pl .row .x{line-height:1.45}.pl .row button.go{min-width:64px}
.empty{color:var(--mut);padding:10px 0;font-size:.92rem}
#q{width:100%;min-height:48px;border-radius:14px;border:1px solid var(--line);background:#0e0c15;padding:0 14px;font-size:1.05rem}
.res .row .t small .bd{background:#2a2340;color:var(--mut)}
.res button.i{width:auto;padding:0 12px;font-size:.9rem}.res button.add{background:var(--acc);color:#fff}
.req{padding:8px 0;border-bottom:1px solid var(--line)}.req:last-child{border:0}.req .bt{display:flex;gap:8px;margin-top:6px}.req .bt button{flex:1;min-height:44px}
.ap{background:var(--ok);color:#06210f}.fn{background:var(--acc2);color:#17110a}.vt{background:#4a1f2a;color:#ff9aa8}
details summary{cursor:pointer;font-weight:700;color:var(--mut);min-height:36px;display:flex;align-items:center}
.sw{width:100%;margin:8px 0}.feed{max-height:40vh;overflow:auto;font-size:.85rem}.feed div{padding:4px 0;border-bottom:1px dashed var(--line)}
.pill{font-size:.72rem;padding:2px 8px;border-radius:99px;background:#2a2340;color:var(--mut)}
#cq{flex:1;min-width:0;min-height:48px;border-radius:14px;border:1px solid var(--line);background:#0e0c15;padding:0 14px;font-size:1rem}
#cs{flex:0 0 auto;background:var(--ai);color:#0b0a10}
.rules{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}.rules:empty{display:none}
.rl{display:inline-flex;align-items:center;gap:4px;font-size:.8rem;padding:3px 4px 3px 10px;border-radius:99px;background:#2b2460;color:#d7d1ff}
.rl.veto{background:#4a1f2a;color:#ffb3c0}.rl button{min-height:28px;width:28px;padding:0;border-radius:99px;background:transparent;color:inherit;font-size:.85rem}
.chat{margin-top:8px;font-size:.88rem}.chat .ex{padding:6px 0;border-bottom:1px dashed var(--line)}.chat .ex:last-child{border:0}
.chat .q{font-weight:600}.chat .a{color:var(--ok);margin-top:2px}.chat .d{color:var(--mut);font-size:.8rem;margin-top:2px}
.vol{flex-wrap:wrap}.vol input{flex:1 1 100%;order:9;min-width:0;accent-color:var(--acc);height:40px}.vol span{flex:1 1 auto}.vol button{flex:0 0 48px;font-size:1.3rem;padding:0}
.vol span{flex:0 0 64px;text-align:center;font-variant-numeric:tabular-nums;font-size:.9rem}.vol button.on{background:var(--acc);color:#fff}
#toast{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);background:#2a1530;border:1px solid var(--acc);padding:10px 16px;border-radius:12px;display:none;z-index:9}
</style>
<main>
 <div id="banner"></div>
 <div class="card now"><h2>Now playing</h2>
  <div class="tt" id="nt">…</div><div class="ar" id="na"></div>
  <div class="bar"><i id="np" style="width:0"></i></div>
  <div class="meta"><span id="ntime"></span><span id="nmeta"></span></div>
  <div class="ctl"><button id="sk">⏭ Mix out soon</button><button id="pz">⏸ Pause</button></div>
  <div class="ctl"><select id="mood" aria-label="Mood"></select></div>
  <div class="ctl vol"><button id="vd" aria-label="Volume down">−</button><input id="vs" type="range" min="0" max="100" step="1" aria-label="Volume"><span id="vv">🔊 –</span><button id="vu" aria-label="Volume up">+</button><button id="vm" aria-label="Mute">🔇</button></div>
 </div>
 <div class="card nx"><h2>Next · locked</h2><div id="nxt" class="mut">…</div>
  <div class="ctl" style="margin-top:8px"><button id="sn">✕ Not this one</button></div>
  <div class="mut" style="font-size:.8rem;margin-top:4px">Picks another song for this slot: your Up next first, else the AI queue. Want a specific one? Tap ⤒ Next on it below, then ✕.</div></div>
 <div class="card"><h2>Up next</h2><div id="list"></div></div>
 <div class="card"><h2>Add a song</h2>
  <input id="q" placeholder="Search the library, or paste a YouTube / Spotify link…" autocomplete="off" autocapitalize="off" spellcheck="false">
  <div class="res" id="res"></div>
  <div class="mut" id="dlb" style="display:none;margin-top:10px"><div id="dlt" style="margin-bottom:6px"></div>
   <div class="ctl"><button id="dlnext">⬇ Download · play next</button><button id="dlsoon">⬇ Download · soon</button></div></div></div>
 <div class="card"><h2>💬 Tell the DJ</h2>
  <div class="ctl" style="margin-top:0"><input id="cq" placeholder="more retro for 20 min · no Azis tonight · play some Preslava soon" autocomplete="off" enterkeyhint="send"><button id="cs">Send</button></div>
  <div class="rules" id="rules"></div><div class="chat" id="chat"></div></div>
 <div class="card pl"><h2>🌙 Night plan</h2><div id="plan" class="mut">…</div>
  <div class="mut" style="font-size:.8rem;margin-top:6px">Auto Wave plays these blocks in order and moves on by itself. ▶ jumps to a block (it starts after the locked next song) and the night carries on from there. Tap a block to see songs it would play.</div></div>
 <div class="card" id="apc" style="display:none"><h2>Requests to approve</h2><div id="aps"></div></div>
 <div class="card"><details><summary>⚙ Settings &amp; log</summary>
  <button class="sw" id="au"></button>
  <h2 style="margin-top:12px">Recent requests</h2><div id="reqs" class="mut"></div>
  <h2 style="margin-top:12px">AI DJ feed</h2><div class="feed" id="feed"></div>
 </details></div>
</main><div id="toast"></div>
<script>
const K=new URLSearchParams(location.search).get('k')||'';   /* '' on /dj: the cookie carries the key */
let S={control:{},queue:{up_next:[],soon:[],cooldown:[]},forecast:{items:[]},state:{},age:0};
let lastAct=0,inflight=0,openKey=null;
const $=id=>document.getElementById(id);
const MOODS=[['auto','Mood: Auto Wave'],['W','Warmup'],['C','Modern Club'],['R','Retro 2000s'],['K','Heavy Kyuchek'],['L','Late Night'],['P','WhiteGirl Pop']];
const KIND={intro_under_line:'new intro slides in under the last line',outro_intro:'outro blends into the intro',drum_handover:'drum handover',phrase_cut:'clean phrase cut',crossfade:'smooth crossfade'};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=s=>{s=Math.max(0,Math.round(s||0));return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')};
const toast=m=>{const t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',2800)};
async function api(p,b,ms){/* 12-01 review: chat waits on DeepSeek up to ~50 s and POSTs on the file lock: an 8 s abort showed an error for an action that went through */const ac=new AbortController(),tm=setTimeout(()=>ac.abort(),ms||(b!==undefined?20000:8000));
 try{const r=await fetch(p+(p.includes('?')?'&':'?')+'k='+encodeURIComponent(K),b!==undefined?{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b),signal:ac.signal}:{signal:ac.signal});
  if(r.status===403&&!K){location.href='/dj';throw new Error('log in again')}
  if(!r.ok){let d='';try{d=(await r.json()).detail}catch(e){}throw new Error(d||r.status)}return r.json()}
 catch(e){if(e.name==='AbortError')throw new Error('no connection - tap again');throw e}finally{clearTimeout(tm)}}
/* ---------- optimistic helpers ---------- */
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
function lanes(){const q=S.queue;return{up:q.up_next,soon:q.soon,cool:q.cooldown}}
function popQ(i){const L=lanes();for(const l of Object.keys(L)){const k=L[l].findIndex(x=>x.i==i);if(k>=0)return[l,L[l].splice(k,1)[0]]}return[null,null]}
function oMove(i,to){const L=lanes();const n=L.up.length;const[l,it]=popQ(i);if(!it)return;
 if(l==='up')L.up.splice(clamp(to,0,L.up.length),0,it);else if(to<n)L.up.splice(Math.max(0,to),0,it);
 else{const off=n+(l==='cool'?L.soon.length:0);L[l].splice(clamp(to-off,0,L[l].length),0,it)}}
function oPin(i,pos){const f=S.forecast.items;const k=f.findIndex(x=>x.i==i);let title='?';if(k>=0)title=f.splice(k,1)[0].title;
 const[,it0]=popQ(i);const it=it0||{i:+i,title,by:'DJ',votes:1,src:'dj'};const u=S.queue.up_next;u.splice(pos==null?u.length:clamp(pos,0,u.length),0,it)}
function oAdd(i,title,pos){S.forecast.items=S.forecast.items.filter(x=>x.i!=i);oPin(i,pos);const it=S.queue.up_next.find(x=>x.i==i);if(it&&!it.title)it.title=title}
function oRemove(i){popQ(i);S.forecast.items=S.forecast.items.filter(x=>x.i!=i)}
async function act(optimistic,call){inflight++;lastAct=Date.now();optimistic();render();
 try{await call()}catch(e){toast('⚠ '+(e.message||'failed'))}inflight--;await load(true)}
const ctl=(b,opt)=>act(()=>{opt&&opt()},()=>api('/api/control',b));
/* ---------- list ---------- */
function rows(){const q=S.queue,o=[];
 q.up_next.forEach(x=>o.push({...x,lane:'up'}));q.soon.forEach(x=>o.push({...x,lane:'soon'}));q.cooldown.forEach(x=>o.push({...x,lane:'cool'}));
 (S.forecast.items||[]).forEach(x=>o.push({...x,lane:'ai'}));return o}
function badge(r){if(r.lane==='ai')return'<span class="bd ai">✨ AI</span>';
 if(r.lane==='up'&&r.src==='dj')return'<span class="bd dj">👤 DJ</span>';
 return'<span class="bd req">🔥 request'+(r.by&&r.by!=='DJ'?' · '+esc(r.by):'')+'</span>'}
function sub(r){let s=badge(r);
 if(r.lane==='soon')s+='<span>within a few songs</span>';else if(r.lane==='cool')s+='<span>waits for a calm block</span>';
 if(r.votes>1)s+='<span>🔥 '+r.votes+' votes</span>';
 if(r.lane==='ai'&&r.bpm)s+='<span>'+Math.round(r.bpm)+' bpm</span>';return s}
function listHtml(){const R=rows();const n=S.queue.up_next.length;
 if(!R.length)return'<div class="empty">✨ AI is planning…</div>';
 let h='';R.forEach((r,u)=>{const key=r.lane+r.i;const lastOwn=!R[u+1]||R[u+1].lane!==r.lane;const firstUp=r.lane==='up'&&u===0;
  const why=r.lane==='ai'?esc(r.why||'AI pick')+(r.block?' · '+esc(r.block):'')+(r.era?' · '+esc(r.era):'')+(r.tier?' · tier '+esc(r.tier):''):'';
  h+=`<div class="row ${r.lane==='ai'?'ai':''} ${openKey===key?'open':''}" data-i="${r.i}" data-l="${r.lane}" data-u="${u}" data-k="${key}">
   <div class="t" data-a="open"><b>${esc(r.title)}</b><small>${sub(r)}</small>${why?'<div class="x">'+why+'</div>':''}</div>
   ${firstUp?'':'<button class="i pn" data-a="top" aria-label="Play next" title="Play next">⤒</button>'}
   <button class="i" data-a="up" aria-label="Up" ${u===0&&r.lane!=='ai'?'disabled':''}>↑</button>
   <button class="i" data-a="down" aria-label="Down" ${r.lane==='ai'||lastOwn?'disabled':''}>↓</button>
   <button class="i rm" data-a="rm" aria-label="Remove">✕</button></div>`});
 return h}
$('list').onclick=e=>{if(Date.now()-lastAct<400)return;const b=e.target.closest('[data-a]');const row=e.target.closest('.row');if(!b||!row)return;
 const a=b.dataset.a,i=+row.dataset.i,l=row.dataset.l,u=+row.dataset.u;
 if(a==='open'){openKey=openKey===row.dataset.k?null:row.dataset.k;render();return}
 if(l==='ai'){
  if(a==='up')return act(()=>oPin(i),()=>api('/api/forecast/pin',{i}));
  if(a==='top')return act(()=>oPin(i,0),()=>api('/api/forecast/pin',{i,pos:0}));
  if(a==='rm')return act(()=>oRemove(i),()=>api('/api/forecast/skip',{i}));return}
 if(a==='up'||a==='down'||a==='top'){const to=a==='top'?0:a==='up'?u-1:u+1;return act(()=>oMove(i,to),()=>api('/api/queue/move',{i,to}))}
 if(a==='rm')return act(()=>oRemove(i),()=>api('/api/queue/remove/'+i,{}))};
/* ---------- render ---------- */
const KEYS={};let LASTL='';
function render(){const st=S.state||{},d=st.decks||{},c=S.control||{};
 const x=d[st.active]||d[1]||{};const off=S.age>8;
 let w='';
 if(NET)w+=`<div class="b bad">📶 Can't reach the laptop – last update ${fmt((Date.now()-lastOk)/1000)} ago. Check the Wi-Fi; retrying…</div>`;
 else if(off)w+=`<div class="b bad">⚠ AUTOPILOT OFFLINE for ${fmt(S.age)} – shown info is stale and buttons won't act until it's back</div>`;
 else if(st.mixxx==='frozen')w+=`<div class="b amb">⚠ Mixxx froze – the song keeps playing; the AI restarts it at the mix point</div>`;
 if(!off&&(st.underruns||0)>0)w+=`<div class="b amb">⚠ Audio dropouts: ${st.underruns} underrun${st.underruns>1?'s':''} – close other apps / check USB</div>`;
 /* 12-01 review: PortAudio's late callbacks (state.late) are stutters too, and were never shown */
 if(!off&&(st.late||0)>0)w+=`<div class="b amb">⚠ Audio stutter: ${st.late} late callback${st.late>1?'s':''} – close other apps / check USB</div>`;
 $('banner').innerHTML=w;
 const parts=String(x.title||'').split(' – ');
 $('nt').textContent=x.title?(parts.length>1?parts.slice(1).join(' – '):x.title):'—';$('na').textContent=parts.length>1?parts[0]:'';
 $('np').style.width=(x.dur?Math.min(100,100*x.pos/x.dur):0)+'%';
 $('ntime').textContent=fmt(x.pos)+' / '+fmt(x.dur);
 $('nmeta').textContent=[x.bpm?Math.round(x.bpm)+' bpm':'',String(st.block||st.bucket||'').replace(/_/g,' ')].filter(Boolean).join(' · ');
 const ps=c.paused;$('pz').textContent=ps?'▶ Resume':'⏸ Pause';$('pz').className=ps?'on':'';
 $('sk').title='Mixes out at the next clean exit (~15–30 s)';
 const m=c.mood||'auto';if($('mood').dataset.v!==m||!$('mood').options.length){$('mood').innerHTML=MOODS.map(([k,l])=>`<option value="${k}" ${k==m?'selected':''}>${l}</option>`).join('');$('mood').dataset.v=m}
 const nx=st.next;
 {const ak=st.mood_ack;/* 12-01: the player says when a mood switch has landed (state.mood_ack), no 15 s guess */
  if(NXP&&NXP.mood&&ak&&ak.mood===NXP.mood&&ak.t!==NXP.ak){toast('mood: '+ak.msg);NXP=null}}
 if(NXP&&(Date.now()>NXP.until||(nx&&nx.id!==NXP.id)))NXP=null;
 $('sn').disabled=!nx||!!NXP;
 $('nxt').innerHTML=nx?`<div class="tt">${esc(nx.title)}</div>${(S.next_by||[]).length?'<span class="bd req">🔥 request · '+esc(S.next_by.join(', '))+'</span> ':''}<div class="why">rendered ✓ ${esc(KIND[nx.kind]||nx.kind||'')}${nx.why?' · <span class="mut">'+esc(nx.why)+'</span>':''}</div>`:'picking…';
 if(NXP)$('nxt').innerHTML=`<div class="tt">${nx?esc(nx.title):'…'}</div><div class="why" style="color:var(--acc2)">⏳ ${esc(NXP.msg)}</div>`;
 if(ps)$('nxt').innerHTML+='<div class="mut" style="margin-top:4px">AI paused: no new songs get planned</div>';
 const fc=S.forecast||{};
 {const lh=listHtml();if(lh!==LASTL){$('list').innerHTML=lh;LASTL=lh}}
 const pend=(S.requests||[]).filter(r=>r.status==='pending');
 $('apc').style.display=pend.length?'':'none';
 $('aps').innerHTML=pend.map(r=>`<div class="req"><b>${esc(r.title||r.q)}</b><div class="mut" style="font-size:.8rem">${esc(r.name||'guest')} · ${esc(r.ts)}</div>
  <div class="bt"><button class="fn" onclick="rq('${r.id}','next')">▶ Next</button><button class="ap" onclick="rq('${r.id}','soon')">⏱ Soon</button><button class="vt" onclick="rq('${r.id}','veto')">✕</button></div></div>`).join('');
 $('au').textContent=c.auto_requests===false?'Auto-accept requests: OFF (approve each) – tap to turn on':'Auto-accept requests: ON – tap to turn off';
 const rl=(S.requests||[]).filter(r=>r.status!=='vetoed').slice(0,12);
 $('reqs').innerHTML=rl.length?rl.map(r=>`<div class="req"><b>${esc(r.title||r.q)}</b> <span class="pill">${esc(r.status)}</span><div class="mut" style="font-size:.8rem">${esc(r.name||'guest')} · ${esc(r.ts)} ${esc(r.msg||'')}</div></div>`).join(''):'none yet';
 $('feed').innerHTML=(S.feed||[]).map(f=>`<div><span class="mut">${esc(f.ts)}</span> ${esc(f.m)}</div>`).join('');
 renderBrief()}
/* ---------- Tell the DJ ---------- */
let PEND=null;
function renderBrief(){const b=S.brief||{rules:[],chat:[]};
 $('rules').innerHTML=(b.rules||[]).map(r=>`<span class="rl ${r.src==='veto'?'veto':''}" title="${r.src==='veto'?'learned from ✕':'from the chat'}">${r.src==='veto'?'✕ ':''}${esc(r.text)}<button data-id="${esc(r.id)}" aria-label="Remove">✕</button></span>`).join('');
 const ex=(PEND?[PEND]:[]).concat((b.chat||[]).slice().reverse()).slice(0,3);
 $('chat').innerHTML=ex.map(x=>`<div class="ex"><div class="q">${esc(x.q)}</div><div class="a">${esc(x.a)}</div>${(x.done||[]).length?'<div class="d">'+x.done.map(esc).join(' · ')+'</div>':''}</div>`).join('')}
async function sendChat(){const v=$('cq').value.trim();if(v.length<2||PEND)return;
 PEND={q:v,a:'… thinking',done:[]};$('cq').value='';$('cs').disabled=true;renderBrief();
 try{const j=await api('/api/booth/chat',{text:v},60000);PEND=null;S.brief=S.brief||{rules:[],chat:[]};(S.brief.chat=S.brief.chat||[]).push({q:v,a:j.reply,done:j.done||[]})}
 catch(e){PEND=null;toast('⚠ '+(e.message||'chat failed'))}
 $('cs').disabled=false;renderBrief();load(true)}
$('cs').onclick=sendChat;$('cq').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();sendChat()}};
$('rules').onclick=e=>{const b=e.target.closest('[data-id]');if(!b)return;const id=b.dataset.id;
 act(()=>{if(S.brief)S.brief.rules=(S.brief.rules||[]).filter(r=>r.id!==id)},()=>api('/api/booth/brief/clear',{id}))};
const rq=(id,a)=>act(()=>{if(a==='veto')(S.requests||[]).forEach(r=>{if(r.id===id)r.status='vetoed'});else(S.requests||[]).forEach(r=>{if(r.id===id)r.status='approved'})},()=>api('/api/requests/'+id+'/'+a,{}));
$('sk').onclick=()=>{ctl({skip:true});toast('Mixing out at the next clean exit…')};
let NXP=null;   /* {id: the next song being replaced, until, msg} - shown until state.next changes */
const pend=(msg,ms,mood)=>{const st=S.state||{},nx=st.next,ak=st.mood_ack;NXP={id:nx?nx.id:null,until:Date.now()+ms,msg,mood,ak:ak?ak.t:null};render()};
$('sn').onclick=()=>{if(NXP)return;pend('picking another song for this slot…',25000);ctl({skip_next:true})};
$('pz').onclick=()=>ctl({paused:!S.control.paused},()=>{S.control.paused=!S.control.paused});
$('mood').onchange=e=>{const v=e.target.value,l=(MOODS.find(m=>m[0]===v)||[v,v])[1];
 if(v!=='auto')pend('re-planning for '+l+' – the AI queue refreshes in a few s; next song changes if it doesn\'t fit',60000,v);
 ctl({mood:v},()=>{S.control.mood=v})};
$('au').onclick=()=>ctl({auto_requests:S.control.auto_requests===false},()=>{S.control.auto_requests=S.control.auto_requests===false});
/* 12-01 night plan: every Auto Wave block, the current one marked, a preview of its songs, ▶ jumps there */
let PLAN=null,PLOPEN=null;
function renderPlan(){const el=$('plan');if(!PLAN){el.textContent='…';return}
 const manual=S.control&&S.control.mood&&S.control.mood!=='auto';
 el.classList.remove('mut');
 el.innerHTML=PLAN.blocks.map((b,k)=>{const cur=b.now&&!manual;
  const sub=`${b.size} songs · energy ${b.energy[0]}–${b.energy[1]}`+(cur?` · ▶ now${b.left!=null?', '+b.left+' left':''}`:'')+(b.fresh<b.size?` · only ${b.fresh} fresh`:'');
  const pv=b.preview.length?b.preview.map(p=>esc(p.title)).join(' · '):'no fresh songs left for this block';
  return `<div class="row${cur?' cur':''}${PLOPEN===b.name?' open':''}" data-b="${esc(b.name)}"><div class="t"><b>${k+1}. ${esc(b.name)}</b><small>${esc(sub)}</small><div class="x">e.g. ${pv}</div></div><button class="go"${cur||NXP?' disabled':''} aria-label="Play ${esc(b.name)} now">▶</button></div>`}).join('')
  +`<div class="mut" style="font-size:.8rem;margin-top:6px">After ${esc(PLAN.blocks[PLAN.blocks.length-1].name)} the night loops back to ${esc(PLAN.loop_from)}.${manual?' A manual mood is on: ▶ switches back to Auto Wave.':''}</div>`;
 el.querySelectorAll('.row').forEach(r=>{const n=r.dataset.b;
  r.querySelector('.t').onclick=()=>{PLOPEN=PLOPEN===n?null:n;renderPlan()};
  r.querySelector('.go').onclick=()=>{if(NXP)return;pend('switching to '+n+' – the AI queue refreshes in a few s',60000,'block:'+n);
   act(()=>{},()=>api('/api/control',{block:n})).then(()=>setTimeout(loadPlan,4000))}})}
async function loadPlan(){try{PLAN=await api('/api/booth/blocks');renderPlan()}catch(e){}}
loadPlan();setInterval(loadPlan,30000);
/* ---------- search ---------- */
let tmr,seq=0,RES=[];
$('q').oninput=()=>{clearTimeout(tmr);tmr=setTimeout(search,150)};
function dlBox(v,found){const link=/^https?:/i.test(v);$('dlb').style.display=v.length>=2?'block':'none';
 $('dlt').textContent=link?'Link – download it:':found?'Not this one? Find it on YouTube Music:':'Not in the library – find it on YouTube Music:'}
async function dlReq(mode){const v=$('q').value.trim();if(v.length<2)return;
 try{await api('/api/booth/request',{q:v,mode});toast((mode==='next'?'Downloading – plays next: ':'Downloading – soon: ')+v.slice(0,40)+' (~1 min, see Recent requests)')}catch(e){toast('Download failed to start')}
 $('q').value='';$('res').innerHTML='';$('dlb').style.display='none'}
$('dlnext').onclick=()=>dlReq('next');$('dlsoon').onclick=()=>dlReq('soon');
async function search(){const v=$('q').value.trim();const my=++seq;if(v.length<2){$('res').innerHTML='';dlBox('',0);return}
 if(/^https?:/i.test(v)){$('res').innerHTML='';dlBox(v,0);return}
 try{const j=await api('/api/booth/search?q='+encodeURIComponent(v));if(my!==seq)return;RES=j.items;dlBox(v,RES.length);
  $('res').innerHTML=RES.length?RES.map((r,k)=>`<div class="row" data-k="${k}"><div class="t"><b>${esc(r.t)}</b><small>${esc(r.a)} · ${esc(r.style)} · ${r.bpm} bpm${r.played?' <span class="bd">played</span>':''}${r.queued?' <span class="bd">queued</span>':''}${r.next?' <span class="bd">NEXT</span>':''}</small></div>
   <button class="i" data-a="top" ${r.next?'disabled':''}>⤒ Next</button><button class="i add" data-a="end" ${r.next?'disabled':''}>＋</button></div>`).join(''):'<div class="empty">Not in the library</div>'}catch(e){}}
function addRes(r,pos){act(()=>oAdd(r.i,r.a+' – '+r.t,pos),()=>api('/api/queue/add',pos==null?{i:r.i}:{i:r.i,pos}));toast((pos===0?'Plays next: ':'Added: ')+r.t);$('q').value='';$('res').innerHTML=''}
$('res').onclick=e=>{const b=e.target.closest('[data-a]');const row=e.target.closest('.row');if(!b||!row)return;addRes(RES[+row.dataset.k],b.dataset.a==='top'?0:null)};
let lp;$('res').addEventListener('touchstart',e=>{const row=e.target.closest('.row');if(!row)return;lp=setTimeout(()=>{lp=null;addRes(RES[+row.dataset.k],0)},600)},{passive:true});
['touchend','touchmove','touchcancel'].forEach(ev=>$('res').addEventListener(ev,()=>{clearTimeout(lp)}));
/* ---------- poll ---------- */
/* one failed poll = a phone Wi-Fi blip / the tab was asleep (11-30: toast while the server answered in 20 ms);
   'unreachable' only after ~5 s of failures, a page bug says so instead of blaming the server */
let fails=0,polling=false,NET=false,lastOk=Date.now();
const busy=()=>inflight>0&&Date.now()-lastAct<3000;
async function load(force){if(!force&&(polling||busy()||Date.now()-lastAct<1200))return;polling=true;const t0=Date.now();
 let j=null;try{const ac=new AbortController(),tm=setTimeout(()=>ac.abort(),6000);
  try{const r=await fetch('/api/state?k='+encodeURIComponent(K),{signal:ac.signal,cache:'no-store'});
   if(r.status===403){if(!K){location.href='/dj';return}toast('⚠ booth code wrong - open /dj again')}else if(r.ok)j=await r.json()}finally{clearTimeout(tm)}}catch(e){}
 polling=false;
 if(!j){if(++fails>=4&&!NET){NET=true;try{render()}catch(e){}}return}
 if(NET)toast('✓ back online');NET=false;fails=0;lastOk=Date.now();
 if(!force&&(busy()||t0<lastAct))return;        /* a poll that started before a tap: its data is older than the tap */
 j.queue=j.queue||{};['up_next','soon','cooldown'].forEach(k=>j.queue[k]=j.queue[k]||[]);j.forecast=j.forecast||{items:[]};j.forecast.items=j.forecast.items||[];
 S=j;try{render()}catch(e){console.error(e);toast('⚠ page error: '+(e.message||e))}
 try{showVol(j.volume)}catch(e){}}
load(true);setInterval(()=>{load(false);if(NET)try{render()}catch(e){}},1500);
document.addEventListener('visibilitychange',()=>{if(!document.hidden){fails=0;load(true)}});
/* ---------- volume (the PC's Windows volume) ---------- */
let volHold=0,VOL=null,volTm=null;
function showVol(v,force){if(!v)return;if(v.error){$('vv').textContent='🔊 ?';return}
 if(!force&&Date.now()<volHold)return;VOL=v;$('vs').value=v.level;$('vv').textContent=v.muted?'🔇 off':'🔊 '+v.level+'%';
 $('vm').classList.toggle('on',!!v.muted)}
async function setVol(b){volHold=Date.now()+2500;try{const v=await api('/api/booth/volume',b);volHold=Date.now()+1500;showVol(v,true)}
 catch(e){toast('⚠ volume: '+(e.message||'failed'))}}
$('vd').onclick=()=>setVol({delta:-5});$('vu').onclick=()=>setVol({delta:5});
$('vm').onclick=()=>setVol({mute:!(VOL&&VOL.muted)});
$('vs').oninput=e=>{volHold=Date.now()+2500;$('vv').textContent='🔊 '+e.target.value+'%';clearTimeout(volTm);
 volTm=setTimeout(()=>setVol({level:+e.target.value}),120)};
</script></html>"""


DJ_LOGIN = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DJ Booth</title><body style="margin:0;background:#0b0a10;color:#f5f2fb;font:17px system-ui;display:flex;
min-height:100vh;align-items:center;justify-content:center"><form action="/dj" method="get" style="width:min(340px,90vw);
background:#16131f;border:1px solid #2a2540;border-radius:18px;padding:20px"><div style="font-weight:800;font-size:1.2rem">
🎧 DJ Booth</div><p style="color:#9a93b3;margin:6px 0 14px">Enter the booth code once - this phone remembers it.</p>
<input name="k" autofocus autocomplete="off" autocapitalize="off" placeholder="code" style="width:100%;min-height:50px;
font:inherit;color:inherit;border-radius:12px;border:1px solid #2a2540;background:#0e0c15;padding:0 14px">
<button style="width:100%;min-height:50px;margin-top:10px;border:0;border-radius:12px;background:#ff3d8b;color:#fff;
font:inherit;font-weight:700">Open the booth</button>{MSG}</form></body>"""


def _booth_page(request: Request, clean_url: str | None):
    """The booth for a valid key (query or remembered cookie) + remember this phone for 30 days."""
    q = request.query_params.get("k")
    if q == KEY and clean_url:                     # /dj?k=CODE -> plain /dj from now on
        r = RedirectResponse(clean_url, status_code=303)
    elif q == KEY or request.cookies.get("dj_key") == KEY:
        r = HTMLResponse(BOOTH)
    elif clean_url:
        msg = '<p style="color:#ff9aa8;margin:10px 0 0">Wrong code</p>' if q else ""
        return HTMLResponse(DJ_LOGIN.replace("{MSG}", msg), status_code=401 if q else 200)
    else:
        raise HTTPException(403, "booth key required")
    r.set_cookie("dj_key", KEY, max_age=30 * 86400, httponly=True, samesite="lax")
    return r


@app.get("/dj", response_class=HTMLResponse)
def dj(request: Request):
    """Short booth address: enter the code once, the phone remembers it (host 11-30: 'just make mine /dj')."""
    return _booth_page(request, "/dj")


@app.get("/booth", response_class=HTMLResponse)
def booth(request: Request):
    return _booth_page(request, None)


if __name__ == "__main__":
    ip = lan_ip()
    print(f"\n  Guests:  http://{ip}:{PORT}/     (QR: http://{ip}:{PORT}/qr)   Booth: http://{ip}:{PORT}/dj")
    print("  Booth code: data/booth_key.txt (never printed: logs and screenshots get shared)\n")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
