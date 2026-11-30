"""Song sections from Genius ([Интро], [Куплет], [Припев], [Инструментална пауза] ...), mapped onto the
LRCLIB timed lines in data/analysis/<id>.json. Human-labelled structure instead of guessing it.

  python genius.py --all          # every library song without data/genius/<id>.json (most popular first)
  python genius.py --ids 132 538

Cache: data/genius/<id>.json  {"url", "title", "artist", "sections": [{"type", "label", "lines": [...]}]}
or {"miss": true} when no verified match. Polite: ~1 request/s, generic browser User-Agent.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, norm  # noqa: E402

OUT = DATA / "genius"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
TYPES = [  # (type, label prefixes in bg / sr-hr / ro / en, lower-case)
    ("prechorus", ("предприпев", "пред-припев", "пред припев", "pre-chorus", "prechorus", "pre chorus", "prelaz", "pred-refren", "pre-refren")),
    ("postchorus", ("post-chorus", "postchorus", "след припев")),
    ("chorus", ("припев", "рефрен", "refren", "refrain", "chorus", "hook", "куплет-припев", "pripev")),
    ("verse", ("куплет", "строфа", "strofa", "verse", "vers", "strofă", "рап", "rap", "кuплет")),
    ("bridge", ("бридж", "мост", "bridge", "most", "middle")),
    ("intro", ("интро", "intro", "uvod", "увод", "въведение", "встъпление")),
    ("outro", ("аутро", "outro", "кода", "coda", "kraj", "край", "финал")),
    ("instrumental", ("инструмент", "instrument", "соло", "solo", "пауза", "pauza", "break", "drop")),
]


def sec_type(label: str) -> str:
    l = label.lower().strip("[] ")
    for t, pre in TYPES:
        if any(l.startswith(p) or p in l.split(":")[0] for p in pre):
            return t
    return "other"


class _Lyrics(HTMLParser):
    """Text of every <div data-lyrics-container="true"> (nested tags handled), <br> -> newline."""

    def __init__(self):
        super().__init__()
        self.depth, self.out, self.skip = 0, [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.depth:
            if tag == "div":
                self.depth += 1
                if a.get("data-exclude-from-selection") == "true":
                    self.skip = self.depth
            if tag == "br":
                self.out.append("\n")
        elif tag == "div" and a.get("data-lyrics-container") == "true":
            self.depth = 1

    def handle_startendtag(self, tag, attrs):
        if self.depth and tag == "br":
            self.out.append("\n")

    def handle_endtag(self, tag):
        if self.depth and tag == "div":
            if self.skip == self.depth:
                self.skip = 0
            self.depth -= 1
            if not self.depth:
                self.out.append("\n")

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.out.append(data)


def parse_sections(page: str) -> list[dict]:
    p = _Lyrics()
    p.feed(page)
    txt = html.unescape("".join(p.out))
    secs, cur = [], None
    for raw in txt.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.fullmatch(r"\[([^\]]+)\]", line)
        if m:
            cur = {"type": sec_type(m.group(1)), "label": m.group(1), "lines": []}
            secs.append(cur)
        else:
            if cur is None:
                cur = {"type": "other", "label": "", "lines": []}
                secs.append(cur)
            cur["lines"].append(line)
    return secs


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _variants(s: str) -> list[str]:
    """'Кой (Koy)' -> ['кой (koy)', 'кой', 'koy'] normalised (Cyrillic -> Latin by djcore.norm)."""
    out = {norm(s)}
    m = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", s)
    if m:
        out |= {norm(m.group(1)), norm(m.group(2))}
    return [x for x in out if x]


def verify(t: dict, hit: dict) -> float:
    title = max(_sim(a, b) for a in _variants(t["t"]) for b in _variants(hit["title"]))
    art_lib = [norm(x) for x in re.split(r",|&| feat\.? | ft\.? | и | x ", t["a"]) if x.strip()]
    art_hit = _variants(hit["primary_artist"]["name"]) + _variants(hit.get("artist_names", ""))
    artist = max((_sim(a, b) for a in art_lib for b in art_hit), default=0.0)
    if any(a and a in " ".join(art_hit) for a in art_lib):
        artist = max(artist, 0.95)
    return min(title, artist) if title < 0.95 else max(title * 0.6 + artist * 0.4, min(title, artist))


_TL = [("sht", "щ"), ("zh", "ж"), ("ts", "ц"), ("ch", "ч"), ("sh", "ш"), ("yu", "ю"), ("ya", "я"), ("yo", "йо"),
       ("dj", "дж"), ("a", "а"), ("b", "б"), ("v", "в"), ("w", "в"), ("g", "г"), ("d", "д"), ("e", "е"), ("z", "з"),
       ("i", "и"), ("y", "й"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("r", "р"),
       ("s", "с"), ("t", "т"), ("u", "у"), ("f", "ф"), ("h", "х"), ("c", "ц"), ("q", "к"), ("x", "кс")]


def to_cyr(s: str) -> str:
    """Bulgarian Latin -> Cyrillic for search queries ('Azis MMA' -> 'Азис ММА'); good enough for Genius search."""
    out, i, low = [], 0, s.lower()
    while i < len(s):
        for lat, cyr in _TL:
            if low.startswith(lat, i):
                out.append(cyr[0].upper() + cyr[1:] if s[i].isupper() else cyr)
                i += len(lat)
                break
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def search(t: dict, sess: requests.Session) -> dict | None:
    lead = re.split(r",|&| feat", t["a"])[0].strip()
    title = re.sub(r"\s*[\(\[].*?[\)\]]", "", t["t"]).strip() or t["t"]
    best = (0.0, None)
    qs = [f"{lead} {title}", f"{to_cyr(lead)} {to_cyr(title)}", f"{to_cyr(lead)} {title}", title]
    for q in dict.fromkeys(qs):
        r = sess.get("https://genius.com/api/search/song", params={"q": q, "per_page": 10}, timeout=15)
        time.sleep(0.8)
        if not r.ok:
            continue
        for sec in r.json()["response"]["sections"]:
            for h in sec["hits"]:
                s = verify(t, h["result"])
                if s > best[0]:
                    best = (s, h["result"])
        if best[0] >= 0.85:
            break
    return best[1] if best[0] >= 0.78 else None


def fetch(t: dict, sess: requests.Session) -> dict:
    hit = search(t, sess)
    if not hit:
        return {"miss": True}
    r = sess.get(hit["url"], timeout=20)
    time.sleep(0.8)
    secs = parse_sections(r.text) if r.ok else []
    return {"url": hit["url"], "title": hit["title"], "artist": hit["primary_artist"]["name"], "sections": secs} if secs else {"miss": True, "url": hit["url"]}


# ---------------------------------------------------------------- map onto timed lines
def _n(x: str) -> str:
    return re.sub(r"[^\w]+", " ", norm(x)).strip()


def label_timed(timed: list[dict], g: dict) -> list[dict] | None:
    """Align Genius lines (with section type) to LRCLIB timed lines (DP, fuzzy text), give each timed line
    "stype" / "sec" / "chorus". None if the two lyric versions don't agree well enough."""
    G = [(k, s["type"], _n(l)) for k, s in enumerate(g.get("sections") or []) for l in s["lines"]]
    T = [_n(l["text"]) for l in timed]
    if not G or not T:
        return None
    n, m = len(T), len(G)
    S = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            sim = _sim(T[i - 1], G[j - 1][2])
            S[i][j] = max(S[i - 1][j], S[i][j - 1], S[i - 1][j - 1] + (sim if sim >= 0.6 else -0.2))
    i, j, match = n, m, {}
    while i and j:
        sim = _sim(T[i - 1], G[j - 1][2])
        if sim >= 0.6 and abs(S[i][j] - (S[i - 1][j - 1] + sim)) < 1e-9:
            match[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif S[i - 1][j] >= S[i][j - 1]:
            i -= 1
        else:
            j -= 1
    if len(match) < 0.6 * n:
        return None
    out, last = [], None
    for i, l in enumerate(timed):          # unmatched lines inherit the previous matched section
        if i in match:
            last = G[match[i]]
        if last is None:
            nxt = next((G[match[k]] for k in range(i, n) if k in match), G[0])
            last = nxt
        out.append(dict(l, stype=last[1], sec=last[0], chorus=last[1] == "chorus"))
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ids", type=int, nargs="*")
    ap.add_argument("--redo", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    lib = load_library()
    if args.ids:
        todo = [t for t in lib if t["i"] in set(args.ids)]
    else:
        todo = sorted(lib, key=lambda t: -float(t.get("p") or 0))
    todo = [t for t in todo if args.redo or args.ids or not (OUT / f"{t['i']}.json").exists()]
    sess = requests.Session()
    sess.headers.update(UA)
    hits = 0
    for k, t in enumerate(todo, 1):
        try:
            d = fetch(t, sess)
        except Exception as e:  # noqa: BLE001
            print(f"{k}/{len(todo)} {t['a'][:18]} - {t['t'][:24]}  ERROR {type(e).__name__}", flush=True)
            time.sleep(5)
            continue
        (OUT / f"{t['i']}.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        hits += not d.get("miss")
        lab = " ".join(s["type"][:3] for s in d.get("sections", []))
        print(f"{k}/{len(todo)} {t['a'][:18]} - {t['t'][:24]}  {'MISS' if d.get('miss') else d['title'][:24] + ' | ' + lab}", flush=True)
    print(f"done: {hits}/{len(todo)} found")
    return 0


if __name__ == "__main__":
    sys.exit(main())
