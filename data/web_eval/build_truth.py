"""Truth labels for the web-tag eval WITHOUT any LLM -> C:\\AI-DJ\\data\\web_eval\\truth.json
Era: decade agreed by >= 2 independent non-LLM signals, and no signal in an earlier decade:
  yt   = YouTube Music distributor metadata via yt-dlp ('Released on' date, else the (P) year); compilation albums
         ('hit', 'hitovi', 'collection', 'sezoni', 'best') dropped
  p    = the (P) year in the same description, used only when it differs from 'Released on' (else it is the same source)
  sp   = Spotify track page music:release_date (album release; compilations dropped the same way)
  ytt  = a year in the title of an upload on the label's / artist's channel ('Official Video 1996', ', 2004')
  up   = YouTube upload year of an official video (an upper bound)
  man  = a page read by hand (URL recorded)
  All dates are upper bounds on the first release (a reissue is later, never earlier), so the earliest signal
  decides, and it must be confirmed by a second signal within 2 years.
Language: the stored lyrics (LRCLIB) word statistics, code only (lyr_lang.py), or the lead artist's origin for
  Serbian / Macedonian artists singing a Serbian title. Mixed duets are left out.
Style: only P (song lives in the WhiteGirl folder = English-pop bucket) and the host's own statement for "6 bez 10".
Kyuchek feel: no labels (needs ears/audio)."""
import json, re, sys
sys.path.insert(0, r"C:\AI-DJ\scripts")
sys.stdout.reconfigure(encoding="utf-8")
from djcore import DATA, load_library

S = r"C:\Users\stefa\AppData\Local\Temp\claude\9519414f725d5b3e\136848ae-ae91-4445-9ca3-768bf7bd3ede\scratchpad\webtags2"
rows = json.load(open(S + r"\eval_songs.json", encoding="utf-8"))
yt = json.load(open(S + r"\ytmeta.json", encoding="utf-8"))
sp = json.load(open(S + r"\spotify_dates.json", encoding="utf-8"))
ll = json.load(open(S + r"\lyr_lang.json", encoding="utf-8"))
lib = {str(t["i"]): t for t in load_library()}
COMP = re.compile(r"hit|hitovi|collection|sezoni|best|greatest|хитовете|колекция|сборен", re.I)

MANUAL = {
    "1204": [("man", 1996, "https://www.discogs.com/release/23725334 (Search API summary: 'Сашка Васева – Инфлация и "
                           "Любов, Cassette, Album, Payner 9608144, 1996', track A1 Левовете В Марки)")],
    "1177": [("man", 2006, "https://www.vbox7.com/user:ancheto0o?p=favorites&page=10 (upload 'Ивана - Като На 17' "
                           "dated 19.08.2006, upper bound)")],
}
LANG_MANUAL = {"173": ("sr", "lead artist Ceca (Svetlana Ražnatović), Serbia; Serbian title; lyrics have Serbian "
                              "function words (no diacritics in the LRCLIB text)")}
STYLE = {"1185": ("K", "host, 2026-11-30: '6 bez 10' is a 9/8 kyuchek")}

truth = {}
for r in rows:
    i, t = r["i"], lib[r["i"]]
    sig = []
    y = yt.get(i) or {}
    alb = y.get("album") or ""
    if not COMP.search(alb):
        if y.get("released_on"):
            sig.append(("yt", int(y["released_on"][:4]), f"YouTube Music {y.get('vid')} 'Released on: {y['released_on']}'"))
            if y.get("p_year") and abs(y["p_year"] - int(y["released_on"][:4])) > 1:
                sig.append(("p", y["p_year"], f"YouTube Music {y.get('vid')} (P) {y['p_year']}"))
        elif y.get("p_year"):
            sig.append(("yt", y["p_year"], f"YouTube Music {y.get('vid')} (P) {y['p_year']}"))
    m = re.search(r"\b(19[6-9]\d|20[0-2]\d)\b", y.get("title") or "")
    if m and (y.get("channel") or "") in ("PlanetaOfficial", "fgod", "CHALGA TV") or (m and "official" in (y.get("title") or "").lower()):
        sig.append(("ytt", int(m.group(1)), f"YouTube {y.get('vid')} title '{(y.get('title') or '')[:80]}' ({y.get('channel')})"))
    if "official video" in (y.get("title") or "").lower() and y.get("upload_date"):
        sig.append(("up", int(y["upload_date"][:4]), f"YouTube official video {y.get('vid')} uploaded {y['upload_date']}"))
    s = sp.get(i) or {}
    if s.get("date"):
        salb = (s.get("desc") or "").split(" · ")[1] if " · " in (s.get("desc") or "") else ""
        if not COMP.search(salb):
            sig.append(("sp", int(s["date"][:4]), f"{s['url']} release_date {s['date']} (album '{salb}')"))
    for k, yr, why in MANUAL.get(i, []):
        sig.append((k, yr, why))
    row = {"a": t["a"], "t": t["t"], "lib": {"y": t.get("y"), "m": t.get("m"), "foreign": bool(t.get("foreign"))},
           "signals": [{"src": k, "year": yr, "why": why} for k, yr, why in sig]}
    if sig:
        ymin = min(yr for _, yr, _ in sig)
        support = {k for k, yr, _ in sig if ymin <= yr <= ymin + 2 and yr // 10 == ymin // 10}
        from djcore import norm
        salb2 = ((sp.get(i) or {}).get("desc") or "").split(" · ")[1] if " · " in ((sp.get(i) or {}).get("desc") or "") else ""
        tk = norm(t["t"].split("/")[0].split("(")[0])
        same_alb = (norm(alb) == norm(salb2)) or (tk and tk in norm(alb) and tk in norm(salb2))
        if support <= {"yt", "p", "sp"} and {"yt", "sp"} <= support and not same_alb:
            support = support - {"sp"}       # two different albums on YouTube and Spotify = a re-release somewhere
            row["era_note"] = f"YouTube album '{alb}' != Spotify album '{salb2}'"
        if len(support) >= 2:
            row["era"] = f"{ymin // 10 * 10}s"
            row["year"] = ymin
            row["era_rule"] = f">=2 independent signals ({', '.join(sorted(support))}) within 2 years of the earliest"
        else:
            row["era_skip"] = "fewer than 2 agreeing signals"
    lv = (ll.get(i) or {}).get("verdict")
    if lv:
        row["lang"] = lv
        row["lang_rule"] = "lyrics word statistics (code): " + json.dumps({k: (ll[i][k]) for k in ("words", "cyr", "sc")})
    elif i in LANG_MANUAL:
        row["lang"], row["lang_rule"] = LANG_MANUAL[i]
    if t.get("m") == "P" or "whitegirl" in (t.get("f") or "").lower():
        row["style"], row["style_rule"] = "P", "file is in the WhiteGirl (English pop) folder"
    if i in STYLE:
        row["style"], row["style_rule"] = STYLE[i]
    truth[i] = row

doc = {"_doc": __doc__, "songs": truth}
(DATA / "web_eval").mkdir(exist_ok=True)
json.dump(doc, open(DATA / "web_eval" / "truth.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
n = {k: sum(k in v for v in truth.values()) for k in ("era", "lang", "style")}
print(len(truth), "songs", n)
import collections
print("era", collections.Counter(v.get("era") for v in truth.values() if "era" in v))
print("lang", collections.Counter(v.get("lang") for v in truth.values() if "lang" in v))
for i, v in truth.items():
    print(i, v["a"][:20], "-", v["t"][:22], "| lib", v["lib"]["y"], "| truth", v.get("era"), v.get("year"), "|", [(s["src"], s["year"]) for s in v["signals"]])
