"""Check each song's year / style / language on the web with DeepSeek (host 11-30).
Searches are free since 2026-11-18, only tokens are billed (https://api-docs.deepseek.com/guides/web_tools).

v1 (11-30 evening) -> data/web_tags.json: one built-in-search call per song, model's own year/style/kyuchek/language.
v2 (11-30 night, eval in the session scratchpad webtags2/) -> data/web_tags_v2.json: per-field EVIDENCE that code
checks against what the search really returned, then a confidence grade per field. Modes (--mode):
  search  built-in deepseek_web_search, thinking off, v2 prompt (source priority, both spellings, evidence, abstain)
  think   same with thinking on ("deep thinking search", up to ~20 tool calls)
  verify  search, then a 2nd call with deepseek_read_url on the cited pages (pages listed in the user message)
  api     Search API (/v1/tools/search, site: operators, $0.75/1000) x3, then flash extracts with numbered citations
Kyuchek feel is never asked in v2: it is a rhythm property and must come from audio, not the web.

PROPOSALS only: library.json / tiers.json are never touched. --overrides writes data/tag_overrides.json, which
djcore.load_library applies only when AIDJ_TAG_OVERRIDES=1.

  python web_tags.py --mode api --ids 12 34       # some songs (v2)
  python web_tags.py --mode api --v1-disagree     # only songs where v1 disagreed with the library
  python web_tags.py --report                     # v2: high-confidence, evidence-backed disagreements, ranked
  python web_tags.py --report-v1                  # v1 report (every difference)
  python web_tags.py --overrides                  # v2 -> data/tag_overrides.json (bar from the 11-30 eval)
  python web_tags.py --v1 --limit 50              # the old v1 run
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_env_file, load_library, read_json, update_json, write_json  # noqa: E402

OUT = DATA / "web_tags.json"          # v1
OUT2 = DATA / "web_tags_v2.json"      # v2
OVERRIDES = DATA / "tag_overrides.json"
STYLES = {"C": "modern club pop-folk / chalga", "K": "kyuchek (9/8 or oriental/Roma dance beat)",
          "R": "retro chalga of the 1990s-2000s", "W": "mid-tempo warm-up pop-folk", "L": "slow ballad",
          "P": "international pop"}
SYSTEM = (
    "You verify the tags of one song for a DJ at a Bulgarian chalga (pop-folk) party. SEARCH THE WEB for this exact "
    "artist and title (Cyrillic and Latin spellings; YouTube, Discogs, Wikipedia, Spotify/Apple, lyrics sites, "
    "signal.bg, planeta.tv, payner.bg). Do not answer from memory. Use the ORIGINAL release year, not a re-upload, "
    "remaster or compilation year. If the sources don't say, use null - never guess.\n"
    "Styles: " + "; ".join(f"{k} = {v}" for k, v in STYLES.items()) + ".\n"
    "Finish with ONE JSON object and nothing after it: {\"year\": <int|null>, \"style\": \"C|K|R|W|L|P\"|null, "
    "\"kyuchek_feel\": true|false|null, \"language\": \"<ISO 639-1 of the main sung language>\"|null, "
    "\"mood\": \"<max 6 words>\", \"confidence\": \"high|medium|low\", \"found\": true|false}. "
    "found = false when no source is clearly about this exact song.")

_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def client():
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            from openai import OpenAI
            _CLIENT = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com",
                             timeout=240, max_retries=1)
        return _CLIENT


def era(y) -> str:
    return f"{int(y) // 10 * 10}s" if y else ""


# ---------------------------------------------------------------- helpers shared by the v2 modes

def peak_now() -> bool:
    """DeepSeek peak hours: 01-04 and 06-10 UTC, Mon-Fri (2x price)."""
    n = dt.datetime.now(dt.timezone.utc)
    return n.weekday() < 5 and (1 <= n.hour < 4 or 6 <= n.hour < 10)


def usd(tok_miss: int, tok_hit: int, tok_out: int, searches_api: int = 0, peak: bool = False) -> float:
    """flash: input $0.15/M miss, $0.003/M hit, output $0.6/M off-peak (peak 2x); Search API $0.75/1000."""
    return (tok_miss * 0.15 + tok_hit * 0.003 + tok_out * 0.6) / 1e6 * (2 if peak else 1) + searches_api * 0.00075


def last_json(text: str) -> dict:
    """The last JSON object in a reply (v1 crashed on replies with two objects: 'Extra data')."""
    dec, best, i = json.JSONDecoder(), None, 0
    text = re.sub(r"```(?:json)?", "", text or "")
    while True:
        i = text.find("{", i)
        if i < 0:
            break
        try:
            obj, end = dec.raw_decode(text, i)
            if isinstance(obj, dict):
                best = obj
            i = end
        except ValueError:
            i += 1
    if best is None:
        raise ValueError("no JSON object in reply: " + (text or "")[:160])
    return best


_LAT2BG = [("sht", "щ"), ("zh", "ж"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"), ("yu", "ю"), ("ya", "я"),
           ("a", "а"), ("b", "б"), ("v", "в"), ("g", "г"), ("d", "д"), ("e", "е"), ("z", "з"), ("i", "и"),
           ("y", "й"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("r", "р"),
           ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("h", "х"), ("c", "ц"), ("w", "в"), ("x", "кс"),
           ("q", "к"), ("j", "дж")]
_BG2LAT = dict(zip("абвгдезийклмнопрстуфхъь", "abvgdeziyklmnoprstufhay"))
_BG2LAT.update({"ж": "zh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ю": "yu", "я": "ya"})


def other_spelling(s: str) -> str:
    """Cyrillic <-> Latin (Bulgarian streamlined system; Latin -> Cyrillic is a best guess for search only)."""
    s = s or ""
    if re.search("[а-яА-Я]", s):
        out = []
        for ch in s:
            lo = ch.lower()
            tr = _BG2LAT.get(lo)
            out.append(ch if tr is None else (tr.capitalize() if ch != lo else tr))
        return "".join(out)
    if not re.fullmatch(r"[A-Za-z0-9 ,.'!?&()\-/:]+", s):
        return ""                     # Serbian diacritics etc.: no Bulgarian Cyrillic guess
    res, i, low = [], 0, s.lower()
    while i < len(s):
        for lat, cyr in _LAT2BG:
            if low.startswith(lat, i):
                res.append(cyr.upper() if s[i].isupper() else cyr)
                i += len(lat)
                break
        else:
            res.append(s[i])
            i += 1
    return "".join(res)


def nurl(u: str) -> str:
    """URL key for matching a cited URL with a URL the search really returned."""
    try:
        p = urllib.parse.urlsplit(urllib.parse.unquote((u or "").strip()))
    except ValueError:
        return (u or "").strip().lower()
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
    return host + p.path.rstrip("/").lower() + (("?" + p.query) if "youtube.com" in host and p.query else "")


def domain(u: str) -> str:
    h = urllib.parse.urlsplit(u or "").netloc.lower().removeprefix("www.").removeprefix("m.")
    parts = h.split(".")
    return ".".join(parts[-3:]) if len(parts) > 2 and parts[-2] in ("co", "com") else ".".join(parts[-2:])


STRONG = {"discogs.com": "discogs", "payner.bg": "label", "wikipedia.org": "wikipedia", "youtube.com": "youtube",
          "music.apple.com": "streaming", "apple.com": "streaming", "spotify.com": "streaming",
          "deezer.com": "streaming", "tidal.com": "streaming", "signal.bg": "news", "planeta.tv": "news",
          "slava.bg": "news", "blitz.bg": "news", "bg-mamma.com": "weak", "musicbrainz.org": "musicbrainz",
          "allmusic.com": "streaming", "fen.bg": "news", "ringtv.bg": "news", "bnt.bg": "news", "nova.bg": "news",
          "btvnovinite.bg": "news", "vbox7.com": "video"}
WEAK = ("suno.com", "songdata.io", "shazam.com", "lyricshub", "kavar", "lyrics", "tekst", "pesni", "genius.com",
        "musixmatch", "last.fm", "facebook.com", "tiktok.com", "instagram.com", "soundcloud.com", "boomplay")


def src_type(u: str) -> str:
    d = domain(u)
    full = urllib.parse.urlsplit(u or "").netloc.lower()
    if any(w in full or w in (u or "").lower()[:60] for w in WEAK):
        return "weak"
    for k, v in STRONG.items():
        if full.endswith(k) or d == k:
            return v
    return "other"


# ---------------------------------------------------------------- v2 prompt

V2_FIELDS = (
    "Finish with ONE JSON object and nothing after it:\n"
    "{\"found\": true|false,\n"
    " \"year\": <int|null>,\n"
    " \"year_evidence\": [{\"src\": <n or url>, \"year\": <int>, \"type\": \"discogs|label|wikipedia|youtube_official|"
    "streaming|news|other\", \"original\": true|false, \"quote\": \"<max 15 words copied from that source>\"}],\n"
    " \"language\": \"<ISO 639-1 of the language most lines are sung in, e.g. bg sr hr mk el ro tr en es; rom = "
    "Romani>\"|null,\n"
    " \"language_evidence\": {\"src\": <n or url>, \"quote\": \"...\"}|null,\n"
    " \"artist_country\": \"<ISO 3166 alpha-2 of the lead artist, e.g. BG RS GR>\"|null,\n"
    " \"genre\": \"<the genre words the sources use, e.g. кючек, балада, поп-фолк, dance-pop>\"|null,\n"
    " \"genre_evidence\": {\"src\": <n or url>, \"quote\": \"...\"}|null,\n"
    " \"confidence\": \"high|medium|low\"}\n")
V2_RULES = (
    "You check facts about ONE song for the library of a DJ who plays Bulgarian chalga (pop-folk) at parties.\n"
    "RELEASE YEAR = the year the song was FIRST released (single, video premiere or original album).\n"
    "Source priority: 1) Discogs page of the original single/album; 2) the label (payner.bg, Planeta) or the "
    "artist's official site; 3) Wikipedia (bg/en) discography; 4) the official video's upload date on the artist's or "
    "label's YouTube channel (PlanetaOfficial, Payner, the artist) - a title like 'Official Video 2004' counts; "
    "5) Spotify/Apple/Deezer date ONLY for the original single/album - NOT a compilation, 'best of', 'hits', "
    "remaster, 'Topic' re-upload or a digital re-release of an old song (chalga back catalogues were put online in "
    "2010-2024 with new dates); 6) news of the premiere (signal.bg, planeta.tv, slava.bg).\n"
    "Weak: lyrics/chords sites, Shazam, Suno/AI covers, songdata, fan uploads, TikTok - never the only source.\n"
    "If credible sources disagree, the EARLIEST credible original year wins; list all of them in year_evidence. "
    "If you only found compilation / re-upload / streaming dates, set year null (list them with original=false).\n"
    "EVIDENCE: every value needs a source you actually saw in the search results and a short quote from it that "
    "shows the value. No source -> null. Never invent URLs or years. Abstaining (null) is better than guessing.\n"
    "language: Bulgarian songs often have a Serbian/Greek/Romani guest or English hook words: give the language of "
    "most lines. found = false when no source is clearly about this exact song (same artist AND title).\n")
V2_SEARCH = (V2_RULES + "SEARCH THE WEB; do not answer from memory. Search the exact title with the artist in BOTH "
             "spellings given (Cyrillic and Latin), and once more with 'discogs' or 'година'/'year'.\n" + V2_FIELDS
             + "src = the URL of the source.")


def user_msg(t: dict) -> str:
    a, ti = t.get("a") or "", t.get("t") or ""
    alt = " / ".join(x for x in (other_spelling(a), other_spelling(ti)) if x)
    return f"Artist: {a}\nTitle: {ti}" + (f"\nOther spelling (auto transliteration, may be imperfect): "
                                          f"{other_spelling(a) or a} - {other_spelling(ti) or ti}" if alt else "")


def _sources(msg: dict) -> tuple[dict, list[dict]]:
    """Every page the built-in tool returned: {nurl: {url,title,snippet,date}}, plus read_link results."""
    seen, reads = {}, []
    for step in msg.get("server_tool_calls") or []:
        for call in step.get("calls") or []:
            for x in call.get("sources") or []:
                if x.get("url"):
                    seen.setdefault(nurl(x["url"]), {"url": x["url"], "title": x.get("title") or "",
                                                     "text": x.get("snippet") or "", "date": x.get("published_at")})
            pg = call.get("page") or {}
            if call.get("kind") in ("read_link", "deep_search") and (pg.get("url") or (call.get("action") or {}).get("url")):
                u = pg.get("url") or call["action"].get("url")
                reads.append({"url": u, "status": call.get("status"), "title": pg.get("title"),
                              "date": pg.get("published_at")})
                if call.get("status") == "completed":
                    seen.setdefault(nurl(u), {"url": u, "title": pg.get("title") or "", "text": "", "date":
                                              pg.get("published_at"), "read": True})
    return seen, reads


def _chat(messages, tools, thinking: bool, max_tokens: int = 2500, json_mode: bool = False):
    kw = {"tools": tools} if tools else {}
    if json_mode:
        kw["response_format"] = {"type": "json_object"}
    r = client().chat.completions.create(model="deepseek-flash", max_tokens=max_tokens, messages=messages,
                                         extra_body={"thinking": {"type": "enabled" if thinking else "disabled"}},
                                         **kw)
    d = r.model_dump()
    if d.get("error"):
        raise RuntimeError(str(d["error"])[:200])
    return d["choices"][0]["message"], d.get("usage") or {}


def _usage(u: dict) -> dict:
    hit = u.get("prompt_cache_hit_tokens", 0) or 0
    return {"tok_in": u.get("prompt_tokens", 0) or 0, "tok_hit": hit, "tok_out": u.get("completion_tokens", 0) or 0,
            "searches": (u.get("server_tool_use") or {}).get("tool_search", 0) or 0,
            "fetches": (u.get("server_tool_use") or {}).get("tool_fetch", 0) or 0}


def _add(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b.get(k, 0) for k in set(a) | set(b)}


def ask_v1(t: dict, thinking: bool = False) -> dict:
    """The 11-30 v1 call (thinking=True = the same prompt with deep thinking search, eval only)."""
    t0 = time.time()
    msg, u = _chat([{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": f"Artist: {t.get('a')}\nTitle: {t.get('t')}"}],
                   [{"type": "deepseek_web_search"}], thinking, max_tokens=2000 if not thinking else 6000)
    out = last_json(msg.get("content") or "")
    seen, _ = _sources(msg)
    out.update(_usage(u), sources=[v["url"] for v in seen.values()][:5], secs=round(time.time() - t0, 1),
               ts=int(time.time()))
    return out


ask = ask_v1   # old name


def ask_search(t: dict, thinking: bool = False) -> dict:
    t0 = time.time()
    msg, u = _chat([{"role": "system", "content": V2_SEARCH}, {"role": "user", "content": user_msg(t)}],
                   [{"type": "deepseek_web_search"}], thinking, max_tokens=2500 if not thinking else 16000)
    seen, reads = _sources(msg)
    ans = last_json(msg.get("content") or "")
    return {"ans": ans, "seen": seen, "reads": reads, "use": _usage(u), "secs": round(time.time() - t0, 1),
            "ts": int(time.time())}


VERIFY = (
    "You check claims about ONE song against web pages. READ the pages listed below (use the URL reading tool) and "
    "keep only what the pages you read actually state about THIS song (same artist and title). Same rules:\n"
    + V2_RULES + V2_FIELDS + "src = the URL of a page you read.")


def ask_verify(t: dict) -> dict:
    """Pass 1 = ask_search; pass 2 = deepseek_read_url on the cited/strongest pages (they must be in the user
    message: read_url only reads URLs found in the last user message)."""
    r1 = ask_search(t)
    a1, seen = r1["ans"], r1["seen"]
    cited = [str(e.get("src")) for e in (a1.get("year_evidence") or []) if isinstance(e, dict)]
    for k in ("language_evidence", "genre_evidence"):
        if isinstance(a1.get(k), dict):
            cited.append(str(a1[k].get("src")))
    rank = {"discogs": 0, "label": 1, "wikipedia": 2, "youtube": 3, "news": 4, "streaming": 5, "musicbrainz": 2}
    pool = [x for x in cited if x.startswith("http")] + sorted(
        (v["url"] for v in seen.values()), key=lambda u: rank.get(src_type(u), 9))
    urls = [u for u in dict.fromkeys(pool) if src_type(u) != "weak"][:6]
    if not urls:
        r1["pass2"] = None
        return r1
    t0 = time.time()
    claims = json.dumps({k: a1.get(k) for k in ("year", "language", "artist_country", "genre")}, ensure_ascii=False)
    msg, u = _chat([{"role": "system", "content": VERIFY},
                    {"role": "user", "content": user_msg(t) + f"\nClaims from a web search: {claims}\nPages:\n"
                     + "\n".join(urls)}],
                   [{"type": "deepseek_read_url"}], False, max_tokens=2500)
    seen2, reads = _sources(msg)
    try:
        a2 = last_json(msg.get("content") or "")
    except ValueError:
        a2 = None
    # pass-2 citations count only for pages that were really read (status completed) or seen in pass 1
    read_ok = {nurl(x["url"]): x for x in reads if x.get("status") == "completed"}
    for k, v in read_ok.items():
        seen.setdefault(k, {"url": v["url"], "title": v.get("title") or "", "text": "", "date": v.get("date"),
                            "read": True})
        seen[k]["read"] = True
    r1.update(pass2=a2, reads=reads, use=_add(r1["use"], _usage(u)), secs=round(r1["secs"] + time.time() - t0, 1))
    return r1


EXTRACT = (V2_RULES + "You get numbered web search results (title, site, date the search engine has for the page, "
           "text). Use ONLY these results, not your memory. A YouTube result's date is its upload date.\n" + V2_FIELDS
           + "src = the result NUMBER (int). quote = words copied from that result.")


def search_api(q: str, count: int = 10) -> list[dict]:
    import requests
    r = None
    for attempt in range(4):
        try:
            r = requests.post("https://api.deepseek.com/v1/tools/search", timeout=60,
                              json={"query": q[:128], "count": count},
                              headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
        except requests.RequestException:          # connection resets happen (11-30)
            time.sleep(2 + 3 * attempt)
            continue
        if r.status_code in (408, 429) or r.status_code >= 500:
            time.sleep(2 + 3 * attempt)
            continue
        r.raise_for_status()
        return r.json().get("results") or []
    if r is not None:
        r.raise_for_status()
    raise RuntimeError("search API unreachable")


def api_queries(t: dict) -> list[tuple[str, int]]:
    a, ti = (t.get("a") or "").split(",")[0].strip(), re.sub(r"\(.*?\)|\[.*?\]", "", t.get("t") or "").strip()
    alt_a, alt_t = other_spelling(a), other_spelling(ti)
    qs = [(f"{a} {ti}", 10)]
    if alt_t:
        qs.append((f"{alt_a or a} {alt_t}", 10))
    qs.append((f"{a} {ti} site:discogs.com OR site:wikipedia.org OR site:payner.bg OR site:youtube.com", 10))
    return qs


def ask_api(t: dict) -> dict:
    t0 = time.time()
    res, seen = [], {}
    qs = api_queries(t)
    with cf.ThreadPoolExecutor(3) as ex:
        for rs in ex.map(lambda q: search_api(*q), qs):
            for x in rs:
                k = nurl(x.get("url"))
                if k in seen or (x.get("rerank_score") or 0) < 0.3:
                    continue
                seen[k] = {"url": x["url"], "title": x.get("title") or "", "date": x.get("date"),
                           "text": (x.get("summary") or x.get("snippet") or "")[:700], "site": x.get("site_name")}
                res.append(seen[k])
    res = res[:24]
    body = "\n\n".join(f"[{n}] {x['title'][:120]} | {x.get('site') or domain(x['url'])} | {x['url'][:160]} | "
                       f"date {str(x.get('date') or '?')[:10]}\n{x['text']}" for n, x in enumerate(res, 1))
    msg, u = _chat([{"role": "system", "content": EXTRACT},
                    {"role": "user", "content": user_msg(t) + "\n\nSearch results:\n" + (body or "(none)")}],
                   None, False, max_tokens=1500, json_mode=True)
    ans = last_json(msg.get("content") or "")

    def fix(e):         # result number -> URL
        if isinstance(e, dict):
            s = e.get("src")
            try:
                n = int(str(s).strip("[] "))
                if 1 <= n <= len(res):
                    e["src"] = res[n - 1]["url"]
            except ValueError:
                pass
        return e
    ans["year_evidence"] = [fix(e) for e in (ans.get("year_evidence") or []) if isinstance(e, dict)]
    for k in ("language_evidence", "genre_evidence"):
        ans[k] = fix(ans.get(k))
    use = _usage(u)
    use["api_searches"] = len(qs)
    return {"ans": ans, "seen": seen, "reads": [], "use": use, "secs": round(time.time() - t0, 1),
            "ts": int(time.time())}


def ask_ens(t: dict) -> dict:
    """The 11-30 winner: two independent passes, built-in search (model picks queries) and the Search API (code
    picks queries), each graded by code; a field is proposed only when both agree (grade_ens)."""
    with cf.ThreadPoolExecutor(2) as ex:
        fs, fa = ex.submit(ask_search, t), ex.submit(ask_api, t)
        out = {}
        for k, f in (("search", fs), ("api", fa)):
            try:
                out[k] = f.result()
            except Exception as e:  # noqa: BLE001
                out[k] = {"err": f"{type(e).__name__}: {str(e)[:200]}"}
    if all("err" in v for v in out.values()):
        raise RuntimeError(out["search"]["err"])
    out["use"] = _add(*(v.get("use") or {} for v in out.values()))
    out["secs"] = max(v.get("secs", 0) for v in out.values() if isinstance(v, dict))
    out["ts"] = int(time.time())
    return out


MODES = {"search": ask_search, "think": lambda t: ask_search(t, thinking=True), "verify": ask_verify, "api": ask_api,
         "ens": ask_ens}


# ---------------------------------------------------------------- grading (code, not the model)

def _ev_ok(e: dict, seen: dict, year: int | None = None) -> dict | None:
    """An evidence item counts only if its URL was really returned by the search (or read), and - for a year - the
    year is visible in that result's title / text / quote-in-text, or is the result's own date (YouTube upload)."""
    if not isinstance(e, dict):
        return None
    s = seen.get(nurl(str(e.get("src") or "")))
    if not s:
        return None
    if year is None:
        return s
    y = str(year)
    hay = (s.get("title") or "") + " " + (s.get("text") or "")
    if y in hay or str(s.get("date") or "")[:4] == y:
        return s
    if s.get("read") and y in str(e.get("quote") or ""):
        return s            # page read with read_url: its text is not returned to us, trust the quote
    return None


def grade(r: dict) -> dict:
    if "search" in r or "api" in r:
        return grade_ens(r)
    return grade_one(r)


def grade_ens(r: dict) -> dict:
    """Both passes must agree. era 'high': same decade in both, years within 1, at least one pass 'high' (>= 2
    checked domains) and neither 'conflict'. foreign 'high': both give the same foreign value, one with 'high'."""
    gs = [grade_one(r[k]) for k in ("search", "api") if isinstance(r.get(k), dict) and "err" not in r[k]]
    if len(gs) < 2:
        g = dict(gs[0]) if gs else {"found": False, "era_conf": "none", "lang_conf": "none", "foreign": None,
                                    "year": None, "era": None, "lang": None, "genre": None, "style_hint": None}
        g["era_conf"] = "low" if g.get("era_conf") not in ("none",) else "none"
        g["lang_conf"] = "low" if g.get("lang_conf") != "none" else "none"
        return g
    a, b = gs
    out = {"found": a["found"] and b["found"], "passes": [a, b]}
    ya, yb = a.get("year"), b.get("year")
    out["year"] = min(ya, yb) if ya and yb else (ya or yb)
    out["era"] = era(out["year"]) if out["year"] else None
    if ya and yb and era(ya) == era(yb) and abs(ya - yb) <= 1 and out["found"]:
        confs = {a["era_conf"], b["era_conf"]}
        out["era_conf"] = ("conflict" if "conflict" in confs else "high" if "high" in confs else
                           "one" if "one" in confs else "low")
        out["era_srcs"] = list(dict.fromkeys((a.get("era_srcs") or []) + (b.get("era_srcs") or [])))[:4]
    else:
        out["era_conf"] = "disagree" if ya and yb else "low" if (ya or yb) else "none"
        out["era_srcs"] = []
    if a["foreign"] is not None and a["foreign"] == b["foreign"]:
        out["foreign"] = a["foreign"]
        out["lang"] = a["lang"] if a["lang"] == b["lang"] else a["lang"]
        out["lang_conf"] = "high" if "high" in (a["lang_conf"], b["lang_conf"]) else "low"
        out["lang_src"] = a.get("lang_src") or b.get("lang_src")
    else:
        out["foreign"], out["lang"], out["lang_conf"], out["lang_src"] = None, a["lang"] or b["lang"], "none", None
    out["artist_country"] = a.get("artist_country") or b.get("artist_country")
    out["genre"] = a.get("genre") or b.get("genre")
    out["style_hint"] = a.get("style_hint") if a.get("style_hint") == b.get("style_hint") else None
    return out


def grade_one(r: dict) -> dict:
    """-> {year, era, era_conf, era_srcs, lang, lang_conf, foreign, genre, style_hint, found}.
    era_conf 'high' = >= 2 independent non-weak domains show the same decade and no checked source shows an earlier
    decade as original; 'one' = a single checked Discogs / label / Wikipedia page; else 'low'."""
    a = r.get("pass2") or r.get("ans") or {}
    a1 = r.get("ans") or {}
    seen = r.get("seen") or {}
    out = {"found": bool(a.get("found", a1.get("found")))}
    evs = [e for e in (a.get("year_evidence") or []) + (a1.get("year_evidence") or []) if isinstance(e, dict)]
    good = []
    for e in evs:
        try:
            y = int(e.get("year"))
        except (TypeError, ValueError):
            continue
        s = _ev_ok(e, seen, y)
        if s and src_type(s["url"]) != "weak" and e.get("original") is not False:
            good.append((y, domain(s["url"]), src_type(s["url"]), s["url"]))
    year = a.get("year") if isinstance(a.get("year"), int) else None
    out["year"] = year
    out["era"] = era(year) if year else None
    if year and out["found"]:
        dec = year // 10
        same = {d: u for y, d, ty, u in good if y // 10 == dec}
        earlier = [(y, d) for y, d, ty, u in good if y // 10 < dec]
        strong = [u for y, d, ty, u in good if y // 10 == dec and ty in ("discogs", "label", "wikipedia")]
        out["era_srcs"] = list(dict.fromkeys(same.values()))[:4]
        out["era_conf"] = "conflict" if earlier else "high" if len(same) >= 2 else "one" if strong else "low"
    else:
        out["era_conf"] = "none"
    lang = a.get("language") if isinstance(a.get("language"), str) else None
    out["lang"] = (lang or "").lower()[:3] or None
    le = a.get("language_evidence") or a1.get("language_evidence")
    ls = _ev_ok(le, seen) if le else None
    out["lang_src"] = ls["url"] if ls else None
    ac = (a.get("artist_country") or "").upper()[:2] or None
    out["artist_country"] = ac
    # foreign = not sung in Bulgarian AND the lead artist is not Bulgarian (both from the model, URL checked)
    if out["lang"] and out["found"]:
        f = out["lang"] != "bg"
        agree = ac is None or (ac != "BG") == f
        out["foreign"] = f
        out["lang_conf"] = "high" if ls and agree and a.get("confidence") == "high" else "low"
    else:
        out["foreign"], out["lang_conf"] = None, "none"
    g = (a.get("genre") or "") if isinstance(a.get("genre"), str) else ""
    out["genre"] = g or None
    gl = g.lower()
    out["style_hint"] = ("K" if re.search(r"кючек|kyuchek|kuchek|kyuchek|ки?ючек|cocek|čoček|kucek", gl) else
                         "L" if re.search(r"балад|ballad", gl) else None)
    return out


# ---------------------------------------------------------------- reports / overrides

def report_v1():
    lib = {str(t["i"]): t for t in load_library()}
    for i, w in (read_json(OUT, {}) or {}).items():
        t = lib.get(i)
        if not t:
            continue
        diff = []
        if w.get("year") and era(w["year"]) != t.get("y"):
            diff.append(f"era {t.get('y')} -> {w['year']}")
        if w.get("style") and w["style"] != t.get("m"):
            diff.append(f"style {t.get('m')} -> {w['style']}")
        if w.get("kyuchek_feel") is not None and w["kyuchek_feel"] != (t.get("v") == "k"):
            diff.append(f"kyuchek feel {t.get('v') == 'k'} -> {w['kyuchek_feel']}")
        if w.get("language") and t.get("m") != "P" and (w["language"] != "bg") != bool(t.get("foreign")):
            diff.append(f"foreign {bool(t.get('foreign'))} -> language {w['language']}")
        print(f"{i:>5} {t.get('a', '')[:24]} – {t.get('t', '')[:26]} | found {w.get('found')} {w.get('confidence')} "
              f"{w.get('searches')} searches | {'; '.join(diff) or 'same'} | {w.get('mood')}")


def proposals(lib: dict, v2: dict) -> dict:
    """The bar from the 11-30 eval (scratchpad webtags2/eval_report.txt):
    era: grade 'high' (>= 2 independent checked sources, same decade, no earlier original) -> y;
    foreign: lang_conf 'high', language and artist country agree -> foreign (non-P songs);
    style / kyuchek feel: never (style needs the DJ's ear; kyuchek feel is a rhythm property)."""
    out = {}
    for i, r in v2.items():
        t = lib.get(i)
        if not t or "err" in r:
            continue
        g = grade(r)
        row = {}
        version = re.search(r"remix|radio|acoustic|version|edit\b|live|mashup|cover|ремикс|акустик|версия",
                            t.get("t") or "", re.I)         # a version's year is not the song's year
        if g["era_conf"] == "high" and g["era"] != t.get("y") and not version:
            srcs = g.get("era_srcs") or []
            if len({domain(u) for u in srcs}) >= 2:      # the bar: two independent sites
                row["y"] = g["era"]
                row["why"], row["why2"] = srcs[0], next(u for u in srcs if domain(u) != domain(srcs[0]))
                row["year"] = g["year"]
        if (t.get("m") != "P" and g["lang_conf"] == "high" and g["foreign"] is not None
                and g["foreign"] != bool(t.get("foreign"))):
            row["foreign"] = g["foreign"]
            row.setdefault("why", g["lang_src"])
            row["lang"] = g["lang"]
        if row:
            row["was"] = {k: (t.get(k) if k != "foreign" else bool(t.get("foreign"))) for k in ("y", "foreign")
                          if k in row}
            out[i] = row
    return out


def report_v2():
    lib = {str(t["i"]): t for t in load_library()}
    v2 = read_json(OUT2, {}) or {}
    rows = proposals(lib, v2)
    # rank: era moves that cross the old/new line matter most for mood_fits (C excludes 1990s-2000s), then popularity
    def rank(item):
        i, r = item
        t = lib[i]
        old = lambda y: y in ("1980s", "1990s", "2000s")  # noqa: E731
        cross = "y" in r and old(r["y"]) != old(t.get("y"))
        return (not cross, "foreign" not in r, -(t.get("p") or 0))
    n = 0
    for i, r in sorted(rows.items(), key=rank):
        t = lib[i]
        ch = []
        if "y" in r:
            ch.append(f"era {t.get('y')} -> {r['y']} ({r['year']})")
        if "foreign" in r:
            ch.append(f"foreign {bool(t.get('foreign'))} -> {r['foreign']} ({r['lang']})")
        n += 1
        print(f"{i:>5} p{t.get('p')} {t.get('m')} {t.get('a', '')[:22]} – {t.get('t', '')[:24]} | {'; '.join(ch)} | "
              f"{r.get('why', '')[:70]}" + (f" + {r['why2'][:50]}" if r.get("why2") else ""))
    print(f"{n} high-confidence, evidence-backed disagreements out of {len(v2)} checked songs")


def write_overrides():
    lib = {str(t["i"]): t for t in load_library()}
    rows = proposals(lib, read_json(OUT2, {}) or {})
    rows = {i: {k: v for k, v in r.items() if k in ("y", "foreign", "why", "why2", "year", "lang", "was")}
            for i, r in rows.items()}
    write_json(OVERRIDES, {"_doc": "Proposed tag fixes from web_tags.py v2 (evidence-backed). Applied by "
                           "djcore.load_library ONLY when env AIDJ_TAG_OVERRIDES=1. Fields: y era, foreign. "
                           "why/why2 = the checked sources.", **rows})
    c = {"y": sum("y" in r for r in rows.values()), "foreign": sum("foreign" in r for r in rows.values())}
    print(f"wrote {OVERRIDES}: {len(rows)} songs, {c}")


# ---------------------------------------------------------------- main

def run(todo: list[dict], fn, out: Path, workers: int) -> None:
    tot, fails, cost, t0 = {}, 0, 0.0, time.time()
    peak = peak_now()
    print(f"{len(todo)} songs to check ({'PEAK' if peak else 'off-peak'} prices)", flush=True)
    with cf.ThreadPoolExecutor(max(1, min(workers, 6))) as ex:
        futs = {ex.submit(fn, t): t for t in todo}
        for n, fu in enumerate(cf.as_completed(futs), 1):
            t = futs[fu]
            try:
                w = fu.result()
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"  ! {t.get('a')} - {t.get('t')}: {type(e).__name__}: {str(e)[:160]}", flush=True)
                if fails >= 8 and fails == n:
                    sys.exit("the first 8 songs all failed - stopping")
                continue
            if "use" in w:
                w["grade"] = grade(w)
                u = w["use"]
            else:
                u = w
            tot = _add(tot, {k: u.get(k, 0) for k in ("tok_in", "tok_hit", "tok_out", "api_searches")})
            update_json(out, {}, lambda d, k=str(t["i"]), w=w: d.__setitem__(k, w))
            if n % 50 == 0:
                print(f"  {n}/{len(todo)} ({time.time() - t0:.0f}s, {fails} failed)", flush=True)
    cost = usd(tot.get("tok_in", 0) - tot.get("tok_hit", 0), tot.get("tok_hit", 0), tot.get("tok_out", 0),
               tot.get("api_searches", 0), peak)
    print(f"done in {time.time() - t0:.0f}s, {fails} failed | tokens {tot} | about ${cost:.4f}", flush=True)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*", type=int)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--mode", choices=sorted(MODES), default="api")
    ap.add_argument("--v1", action="store_true", help="the old v1 run -> web_tags.json")
    ap.add_argument("--v1-disagree", action="store_true", help="only songs where v1 disagreed with the library")
    ap.add_argument("--all", action="store_true", help="every song (v2)")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--report-v1", action="store_true")
    ap.add_argument("--overrides", action="store_true")
    args = ap.parse_args()
    if args.report:
        report_v2()
        return 0
    if args.report_v1:
        report_v1()
        return 0
    if args.overrides:
        write_overrides()
        return 0
    if not (args.ids or args.limit or args.v1_disagree or args.all):
        sys.exit("pass --ids, --limit, --v1-disagree or --all (each song costs tokens)")
    load_env_file()
    from djcore import set_priority
    set_priority(0x4000)                        # below normal: a party is playing on this PC
    out = OUT if args.v1 else OUT2
    have = read_json(out, {}) or {}
    lib = load_library()
    todo = [t for t in lib if str(t["i"]) not in have and (not args.ids or t["i"] in args.ids)]
    if args.v1_disagree:
        v1 = read_json(OUT, {}) or {}
        def dis(t):
            w = v1.get(str(t["i"])) or {}
            return ((w.get("year") and era(w["year"]) != t.get("y"))
                    or (w.get("language") and t.get("m") != "P" and (w["language"] != "bg") != bool(t.get("foreign")))
                    or not w)
        todo = [t for t in todo if dis(t)]
    todo = todo[:args.limit] if args.limit else todo
    run(todo, ask_v1 if args.v1 else MODES[args.mode], out, args.workers)
    return 0


if __name__ == "__main__":
    sys.exit(main())
