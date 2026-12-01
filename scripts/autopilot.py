"""AI DJ autopilot: the deterministic live loop (no LLM in the timing path).

  python autopilot.py            # run the night
  python autopilot.py --dry      # print the next 25 picks without touching Mixxx

Reads  data/library.json, data/queue.json (up_next / cooldown), data/control.json (mood, pause, skip)
Writes data/state.json (decks, now/next, wave) and data/feed.jsonl (decision log for the booth).
Claude / the tablet steer it by editing queue.json & control.json (see dj.py) - they never time beats.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import (DATA, POP_BUCKET, BUCKETS, CONTROL, DEFAULT_CONTROL, DEFAULT_QUEUE, HIGH_ENERGY, LOW_ENERGY,  # noqa: E402
                    QUEUE, STATE, feed, load_library, read_json, search_token, song_key, update_json, write_json)
import transitions as tx  # noqa: E402

# Night = style blocks (research report "Chalga autopilot DJ research", Nov 2026: real Serato logs,
# DJ mixes, wedding timelines). Songs counted at ~22/hour. After "Close" it loops from "Build".
#   name, songs, nominal bucket (state/booth/request logic), anchors: 1 in N songs, pool filter
def _not_k(t): return t.get("v") != "k" and not t.get("foreign")
def _old(t): return t.get("y") in ("2000s", "1990s", "1980s")      # by era only: 2010s/2020s hits always welcome
def _era_retro(t): return t.get("tier") == "R" or t.get("m") == "R" or _old(t)   # by era, retro bucket or retro tier
def _club(t): return t.get("m") in ("C", "W") and not t.get("foreign") and not _era_retro(t)   # retro = its own block (user: Scandal -> Kato na 17 "don't match vibe")
def _kyuchek(t): return (t.get("m") == "K" or t.get("v") == "k") and not t.get("foreign")
def _retro(t): return not t.get("foreign") and _era_retro(t)


_LANG: dict = {"mt": None, "d": {}}


def song_lang(t: dict) -> str:
    """Main sung language from data/lang.json (scripts/lang_tag.py; WhiteGirl songs), '' = unknown."""
    f = DATA / "lang.json"
    try:
        mt = f.stat().st_mtime
        if mt != _LANG["mt"]:
            _LANG.update(mt=mt, d=json.loads(f.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return ""
    return str(_LANG["d"].get(str(t.get("i")), ""))


def mood_fits(t: dict, mood: str) -> bool:
    """Does this song belong in the booth mood? One predicate for the planner, the AI queue, the next-song swap and
    the emergency picks (11-30 audit: the plain bucket let 2000s / kyuchek-feel songs into Modern Club, 16%)."""
    m = t.get("m", "W")
    if mood == "C":
        return m == "C" and t.get("v") != "k" and not _old(t)
    if mood == "K":
        return _kyuchek(t) and m not in ("P", "L")
    if mood == "R":
        return _retro(t) and m != "P"
    if mood == "P":                 # WhiteGirl Pop = English pop (host 11-30); untagged songs count as English
        return m == "P" and song_lang(t) in ("", "en")
    if mood == "W":                 # Warmup = the Welcome block's rules: no kyuchek feel, no retro (12-01 review,
        return m == "W" and _not_k(t) and not _era_retro(t)   # verified: 84 kyuchek-feel W songs leaked in); 212 songs
    return m == mood
CLOSE_MIN_E = 0.25   # Close winds down, it doesn't stop the floor (unanalysed songs pass)


def _close(t):
    """Emotional singalongs, never retro and never near-silent. 11-30 23:15 host: "retro af and not in line with
    previous one" - 'Dar ot sadbata' (2000s, tier R, energy 0.006) after a 2020s song. Until then 69 of the 155
    songs allowed here were retro and 80 had energy < 0.2."""
    if t.get("foreign") or _era_retro(t):
        return False
    e = feats(t).get("energy")
    return (t.get("m") == "L" or (t.get("m") == "W" and t.get("p", 0) >= 8)) and (e is None or e >= CLOSE_MIN_E)


BLOCKS = [
    ("Welcome", 16, "W", 4, lambda t: t.get("m") in ("W", "C") and _not_k(t) and not _era_retro(t)),   # mid-tempo
    # favourites, no kyuchek; no retro since 2026-12-01 (21 of 653 songs, e.g. 'Chujdi Grehove'), like Build/Peak.
    # If < 3 are left, pick() falls back to any fresh W song.
    ("Build", 18, "C", 3, lambda t: _club(t) and t.get("v") != "k"),               # anthems 2009-2022
    ("Peak", 16, "C", 3, lambda t: _club(t) and t.get("v") != "k"),               # kyuchek-feel = its own blocks
    ("Kyuchek run", 10, "K", 3, _kyuchek),
    ("Kyuchek table", 10, "K", 3, _kyuchek),                                       # "върху маса" songs
    ("Peak 2", 16, "C", 2, lambda t: _club(t) or (_kyuchek(t) and not _era_retro(t) and t.get("m") != "L")),
    ("Retro singalong", 14, "R", 2, _retro),
    ("Close", 10, "L", 3, _close),                                                 # emotional singalongs, last anthem
]
# order (host 12-01): "first chill a bit, then gradation, peak peak peak, then kyuchek, then peak again, then retro
# and slow, and end" - retro moved from between the kyuchek blocks to after Peak 2 (was run -> retro -> table)
# 2026-11-30 host: "not that instant and not so much" + "no serbian or non bulgarian until i ask": blocks are
# >= 10 songs (~35 min), the 5-song Kyuchek run / Peak hops and the Serbian "Balkan" block are gone. Foreign songs
# are AI picks only after the host asks in the booth chat (dj_brief.foreign_ok); requests always play.
# energy shape per block (start -> end, 0..1 library percentile): climbs through Build, stays high at the
# peaks, the retro singalong breathes, Close comes down to the last emotional anthems
BLOCK_ENERGY = {"Welcome": (0.35, 0.55), "Build": (0.5, 0.78), "Peak": (0.75, 0.92), "Kyuchek run": (0.8, 0.95),
                "Balkan": (0.6, 0.8), "Retro singalong": (0.35, 0.6), "Kyuchek table": (0.82, 0.97),
                "Peak 2": (0.75, 0.95), "Close": (0.6, 0.3)}
SOON_MIN_AGE = 1          # "soon" requests: not before the 2nd song from now ...
SOON_MAX_AGE = 5          # ... and at the latest as the 6th (earlier when one fits the flow)
COOLDOWN_MAX_AGE = 12     # slow requests parked during a peak play as a breather after this many songs
USE_LLM = True            # DeepSeek picks the next song from the shortlist (falls back to the top score)
LOOKAHEAD_W = 0.5         # weight of "is there a good song after this one" (2-step lookahead)
LOOP_FROM = 1
PEAK_BLOCKS = {"Peak", "Kyuchek run", "Kyuchek table", "Peak 2"}
# A manual booth mood plays by the rules of the auto block it stands for (energy target, play length, Tier S
# encores, retro canon, slow songs). 12-01 review (Gemini, verified): the bucket names ("Heavy_Kyuchek"...) were in
# none of these tables, so manual K/C aimed at energy 0.5-0.7 and avoided the biggest bangers.
MOOD_BLOCK = {"Warmup_PopFolk": "Welcome", "Modern_Club_Bangers": "Peak", "Retro_2000s_Singalongs": "Retro singalong",
              "Heavy_Kyuchek": "Kyuchek run", "LateNight_Emotional": "Close"}
WAVE = [(b[2], b[1]) for b in BLOCKS]  # (bucket, songs) - kept for state/booth compatibility
ANCHOR_POP = 8            # p >= 8 = Tier S/A/R (and Bulgarian songs with 35M+ plays)
HIT_POP = 7               # the anchor slot's stand-in once no fitting anthem is left (12-01)
NO_REPEAT = 400           # no song repeats within a night (history keeps 400) ...
S_REPEAT_AFTER = 40       # ... except Tier S: once more, >= 40 songs (~2 h) later, in a peak block
NEW_NIGHT_AFTER = 8 * 3600  # state.json older than this = a new party (no-repeat history resets)
FILLER_P = 4              # never two filler songs (p <= 4) in a row
ENCORE_GAP = 8            # at most one Tier S encore per 8 songs
PRELOAD_LEAD = 55         # seconds before outro to load the next deck
TEST_LEAD = 45.0  # --test only
ARM_LEAD = 20             # seconds before transition start to arm it in Mixxx


# ---------------------------------------------------------------- picking

def cam_ok(a: str, b: str) -> bool:
    try:
        na, la, nb, lb = int(a[:-1]), a[-1], int(b[:-1]), b[-1]
    except (ValueError, IndexError):
        return False
    if la == lb:
        return (na - nb) % 12 in (0, 1, 11)
    return na == nb


_ARTISTS: dict = {}


def artists_of(t: dict | None) -> tuple[str, frozenset]:
    """(lead, every credited artist) in one spelling for all scripts (dj_brief.artists: 'Азис' = 'Azis'), plus a
    '(feat. X)' / 'ft. X' that is only in the title. 2026-12-01: lead() took the first comma part of `a` as typed,
    so 'Galin, Lidia' could follow 'Lidia', '... (feat. Lidia)' wasn't seen and 'Малина' wasn't 'MALINA'."""
    a, ti = (t or {}).get("a") or "", (t or {}).get("t") or ""
    if (a, ti) not in _ARTISTS:
        try:
            import re
            import dj_brief
            names = [" ".join(x) for x in dj_brief.artists({"a": a})]
            lead_ = names[0] if names else ""
            for m in re.findall(r"\b(?:feat|ft)\b\.?\s*([^()\[\]|]+?)\s*(?:\s[-–]\s|[()\[\]|]|$)", ti, flags=re.I):
                names += [" ".join(x) for x in dj_brief.artists({"a": m})]
        except Exception:  # noqa: BLE001  (never break a pick: the old rule)
            lead_ = a.split(",")[0].strip().lower()
            names = [lead_]
        _ARTISTS[(a, ti)] = (lead_, frozenset(n for n in names if n))
    return _ARTISTS[(a, ti)]


def lead(t: dict | None) -> str:
    """The lead artist, the same key as dj_brief.lead_key (✕ learning)."""
    return artists_of(t)[0]


def pop_ok_slow(lib: dict, hist: list, cur: dict | None) -> bool:
    """A slow (L) song may play now: neither the current nor the previous song is slow (slow songs one at a time)."""
    last = [lib.get(i, {}) for i in hist[-2:]] + ([cur] if cur else [])   # hist may already end with cur
    return not any((x or {}).get("m") == "L" for x in last)


def artist_clash(t: dict, recent: list) -> bool:
    """"Same lead artist not within 3 tracks", featured artists included (2026-12-01): no artist of t (lead or
    featured) among the artists of the last 3 songs (`recent`, dicts). Offline night: it penalises ~12 % of the
    scored candidates per pick (was ~6.5 %), so the pool doesn't starve."""
    al = artists_of(t)[1]
    return any(al & artists_of(r)[1] for r in recent)


def _title_key(t: dict) -> str:
    """Loose title for spotting one song under two spellings: no (...)/[...], ' - ...' or feat tails, a trailing
    remix/version word dropped, phone-Bulgarian spellings unified (dj_brief.name_toks: 'Vij' = 'Виж')."""
    import re
    import dj_brief
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", t.get("t") or "")
    s = re.split(r"\s[-–—|]\s|\b(?:feat|ft)\b", s, flags=re.I)[0]
    s = re.sub(r"\s+(?:remix|remake|rmx|mix|version|edit)\s*$", "", s.strip(), flags=re.I)
    return "".join(dj_brief.name_toks(s))


def _shared_artist(x: dict, y: dict) -> bool:
    ax, ay = artists_of(x)[1], artists_of(y)[1]
    if ax & ay:
        return True
    sx, sy = [set(n.split()) for n in ax], [set(n.split()) for n in ay]   # 'Slavi Trifonov Ku-Ku Band' (no comma)
    return any(p <= q or q <= p for p in sx for q in sy if p and q)


def same_songs(songs) -> dict:
    """id -> song_keys of the library's other entries that are the same song. 2026-12-01: song_key (exact
    transliteration of the title) missed 'Edin na million' / 'Един на милион', 'Vij Kakvo' / 'Виж какво', and
    the same audio downloaded under another title ('Мръсна Песен 2' = 'Мръсна Песен'). Twins = the same loose
    title and a shared artist, or the same audio (length, drop and outro equal to 10 ms)."""
    groups: dict = {}
    for t in songs:
        try:
            k = _title_key(t)
        except Exception:  # noqa: BLE001
            k = ""
        if k:
            groups.setdefault(("title", k), []).append(t)
        if t.get("l") and t.get("d") is not None and t.get("o"):
            groups.setdefault(("audio", round(float(t["l"]), 2), round(float(t["d"]), 2), round(float(t["o"]), 2)),
                              []).append(t)
    out: dict = {}
    for g, ts in groups.items():
        for x in ts:
            for y in ts:
                if x is not y and (g[0] == "audio" or _shared_artist(x, y)):
                    out.setdefault(x["i"], set()).add(song_key(y))
    return out


FEATS: dict = {}
_FEATS_MT = 0.0


def feats(t: dict | None) -> dict:
    """data/song_feats.json (song_feats.py), reloaded when it changes. {} for songs not analysed yet."""
    global FEATS, _FEATS_MT
    p = DATA / "song_feats.json"
    try:
        mt = p.stat().st_mtime
        if mt != _FEATS_MT:
            FEATS, _FEATS_MT = read_json(p, {}) or {}, mt
    except OSError:
        pass
    return FEATS.get(str((t or {}).get("i")), {}) if t else {}


_HOOKS: dict = {}


def chorus_hook(t: dict) -> str:
    """First chorus line (Genius/LRCLIB/Whisper via the planner) - what the crowd will sing."""
    i = t.get("i")
    if i not in _HOOKS:
        try:
            from plan import lines_of, load_analysis
            an = load_analysis(i)
            ls = lines_of(an) if an else []
            _HOOKS[i] = next((l["text"] for l in ls if l.get("chorus") and l.get("text")), "")
        except Exception:  # noqa: BLE001
            _HOOKS[i] = ""
    return _HOOKS[i]


def flow(t: dict, cur: dict | None, target_e: float | None, block_change: bool = False) -> float:
    """How well t continues the floor after cur: energy on the block's curve, no energy crash, small tempo
    steps inside a run (big jumps only at block changes), a song we can leave cleanly, room to mix in."""
    f, s = feats(t), 0.0
    if f:
        s += 1.5                                        # analysed: gets the voice-aware rendered transitions
        e = f.get("energy")
        if e is not None and target_e is not None:
            s -= (10.0 if target_e >= 0.75 else 6.0) * abs(e - target_e)   # peaks need bangers
        if cur and e is not None and feats(cur).get("energy") is not None:
            ce = feats(cur)["energy"]
            drop = ce - e
            if block_change:
                # a new block opens with a BRIDGE song: it may head for the block's energy, but no crash from
                # what's playing (2026-11-30 host: "so unmatching" - a 0.58 mashup -> a 0.33 Serbian ballad
                # opened the Balkan block; block changes used to ignore energy and tempo completely)
                allowed = max(0.0, ce - (target_e if target_e is not None else ce)) + 0.08
                s -= 16.0 * max(0.0, drop - allowed)
            else:
                s -= 8.0 * max(0.0, drop - 0.15)        # don't kill the floor mid-run (was 4 x beyond 0.25)
        if f.get("exits", 1) == 0:
            s -= 3.0                                    # nowhere to leave it cleanly
        if f.get("intro", 0) >= 4:
            s += 0.8                                    # an intro to mix in under the previous song
    if cur:
        gap = tx.bpm_gap(cur.get("b", 0), t.get("b", 0))
        if block_change:                                # bigger steps allowed between blocks, not any step
            s -= 40.0 * max(0.0, gap - 0.10)
        else:
            s -= 80.0 * max(0.0, gap - 0.06)            # 6 % free, 15 % costs ~7 points
    return s


# Blend-aware choice, off by default: env AIDJ_BLENDMAP=1 or the file data/blendmap_on (+ player restart). The
# planner prefers songs that really blend out of the current one (data/blend_map.json, built offline by
# blend_map.py; one string lookup per song). AI picks only: requests and the DJ's picks return before scoring.
BLENDMAP = os.environ.get("AIDJ_BLENDMAP", "0") == "1" or (DATA / "blendmap_on").exists()
BLEND_Q = 0.35           # per blend quality step ('1'..'9', 5 = neutral)
BLEND_D = -5.0           # only a drum handover
BLEND_C = -9.0           # only a cut
BLEND_N = -12.0          # no transition at all (dead end)
ANCHOR_W = 3.0           # popularity weight in an anthem slot
ANCHOR_W_BM = 3.0        # ... with the switch on


def blend_code(cur: dict | None, t: dict) -> str:
    """'1'..'9' blends, 'd' drum handover, 'c' cut, 'n' nothing, '.' unknown (= neutral, as without a map)."""
    if not BLENDMAP or not cur:
        return "."
    try:
        import blend_map
        return blend_map.code(cur["i"], t["i"])
    except Exception:  # noqa: BLE001  (never break a pick)
        return "."


def blend_bonus(cur: dict | None, t: dict) -> float:
    c = blend_code(cur, t)
    return BLEND_Q * (int(c) - 5) if c.isdigit() else {"d": BLEND_D, "c": BLEND_C, "n": BLEND_N}.get(c, 0.0)


# Style-aware choice (2026-12-01), off by default: env AIDJ_STYLE=1 or the file data/style_on (+ player restart).
# Host on test pairs: the liked ones stayed in one style (kyuchek -> kyuchek, even 0.41 -> 0.87 energy), the meh
# ones jumped style mid-block (Azis 'Kazhi Chestno' -> Emilia 'Прощавам ти': "songs kinda unmatching"). The
# bucket/feel flags are too coarse, so this uses how alike the songs SOUND (stylesim: AST fingerprint from
# scan_style.py), as a z-score against random pairs. Songs without a fingerprint get 0.
STYLE = os.environ.get("AIDJ_STYLE", "0") == "1" or (DATA / "style_on").exists()
STYLE_W = 1.5            # points per standard deviation of similarity ...
STYLE_CAP = 2.0          # ... clipped at +-2 sd: +-3 points, about one cam_ok or a 2-point popularity step


def style_bonus(cur: dict | None, t: dict) -> float:
    if not STYLE or not cur:
        return 0.0
    try:
        import stylesim
        z = stylesim.z(cur["i"], t["i"])
    except Exception:  # noqa: BLE001  (never break a pick)
        return 0.0
    return 0.0 if z is None else STYLE_W * max(-STYLE_CAP, min(STYLE_CAP, z))


def style_word(cur: dict | None, t: dict) -> str:
    """For DeepSeek's shortlist (it ranks songs within 3.5 points, more than the style bonus): '' when unknown/average."""
    if not cur:
        return ""
    try:
        import stylesim
        z = stylesim.z(cur["i"], t["i"])
    except Exception:  # noqa: BLE001
        return ""
    if z is None or abs(z) < 1.0:
        return ""
    return "sounds close to the song playing now" if z > 0 else "sounds different from the song playing now"


def score(t: dict, cur: dict | None, want_anchor: bool, recent_leads: list[str], last_filler: bool,
          target_e: float | None = None, block_change: bool = False) -> float:
    s = t.get("p", 5) * ((ANCHOR_W_BM if BLENDMAP else ANCHOR_W) if want_anchor else 1.0) + \
        flow(t, cur, target_e, block_change)
    if BLENDMAP:
        s += blend_bonus(cur, t)
    s += style_bonus(cur, t)
    if cur:
        s -= min(tx.bpm_gap(cur.get("b", 0), t.get("b", 0)), 0.3) * 12   # octave-folded tempo gap
        if cam_ok(cur.get("k", ""), t.get("k", "")):
            s += 2.5
        if cur.get("v") == t.get("v"):
            s += 1.0
            if tx.bpm_gap(cur.get("b", 0), t.get("b", 0)) <= tx.BLEND_LIMIT:
                s += 2.0                                              # -> a smooth synced blend
    if artist_clash(t, recent_leads):   # same artist (lead or featured) at least 3 songs apart; recent_leads =
        s -= 8                         # the last 3 songs (dicts) since 2026-12-01, was their lead names
    if last_filler and t.get("p", 5) <= FILLER_P:
        s -= 6
    return s + random.uniform(-1.5, 1.5)


TIER_NAME = {"S": "mega-anthem", "A": "anthem", "B": "proven hit", "C": "fresh hit", "R": "retro classic",
             "X": "Balkan import", "F": "deep cut", "P": "pop", "-": "hit"}


def pop_label(t: dict) -> str:
    """Booth/feed text for a song's popularity, e.g. 'anthem · 47M views' (tier '-' used to show as 'tier -')."""
    v = t.get("views") or 0
    vs = f"{v / 1e6:.0f}M views" if v >= 1e6 else (f"{v / 1e3:.0f}k views" if v else "")
    return " · ".join(x for x in (TIER_NAME.get(t.get("tier") or "-", t.get("tier")), vs) if x)


_MUFFLED: dict = {"mt": None, "ids": set()}
MUFFLED_CUT = 14500      # Hz: a brick wall below this = an audibly muffled upload (Hangover 11-30: 12.0 kHz)


def muffled_ids() -> set:
    """Songs quality_scan.py found botched (high end cut off) - no AI picks until upgrade_lowq2 replaces them;
    requests and the DJ's own picks still play. Re-read when the scan file changes."""
    f = DATA / "quality_scan.json"
    try:
        mt = f.stat().st_mtime
    except OSError:
        return set()
    if mt != _MUFFLED["mt"]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            _MUFFLED["ids"] = {int(k) for k, v in d.items()
                               if 0 < float(v.get("cut") or 0) < MUFFLED_CUT and float(v.get("wall") or 0) >= 20}
            _MUFFLED["mt"] = mt
        except Exception:  # noqa: BLE001
            pass
    return _MUFFLED["ids"]


def _foreign_ok(rules: list[dict]) -> bool:
    try:
        import dj_brief
        return dj_brief.foreign_ok(rules)
    except Exception:  # noqa: BLE001
        return False


def _brief_rules() -> list[dict]:
    """The host's live instructions (dj_brief.py: booth chat + ✕ learning). A broken brief never breaks a pick."""
    try:
        import dj_brief
        return dj_brief.active()
    except Exception as e:  # noqa: BLE001
        print(f"! dj_brief: {type(e).__name__}: {e}", flush=True)
        return []


class Planner:
    def __init__(self, lib: list[dict], state: dict):
        self.lib = {t["i"]: t for t in lib if t.get("d") is not None and t.get("o")}
        self.s = state
        names = [b[0] for b in BLOCKS]
        cb = (state or {}).get("cur_block")
        i = (state or {}).get("wave_i", 0) % len(BLOCKS)
        if cb in names and names[i] != cb:
            # cur_block = the block of the last PLAYED song, so right after a block change it is the previous
            # block. That is normal: keep the new one. 11-30 23:20: a restart there went back to Close with
            # Build's 18 songs. Any other mismatch = BLOCKS was edited since state.json was written.
            prev = {i - 1} if i != LOOP_FROM else {i - 1, len(BLOCKS) - 1}
            if not (names.index(cb) in prev and state.get("wave_left") == BLOCKS[i][1]):
                i = state["wave_i"] = names.index(cb)
        if (state or {}).get("wave_left") is not None:
            state["wave_left"] = min(state["wave_left"], BLOCKS[i][1])   # never more songs than the block has

    def twin_keys(self, ids) -> set:
        """song_keys of the other spellings / copies of these songs (same_songs), cached per planner library."""
        tw = getattr(self, "_twins", None)
        if tw is None or tw[0] is not self.lib:   # the player swaps in a new lib dict when songs get ready
            tw = self._twins = (self.lib, same_songs(self.lib.values()))
        return {k for i in ids for k in tw[1].get(i, ())}

    def block(self) -> tuple:
        return BLOCKS[self.s.get("wave_i", 0) % len(BLOCKS)]

    def bucket(self, mood: str) -> str:
        if mood in BUCKETS:
            return mood
        return self.block()[2]

    def block_name(self, mood: str) -> str:
        return BUCKETS.get(mood, mood) if mood in BUCKETS else self.block()[0]

    def advance(self, mood: str):
        if mood in BUCKETS:
            return
        self.s["wave_left"] = self.s.get("wave_left", BLOCKS[0][1]) - 1
        if self.s["wave_left"] <= 0:
            i = self.s.get("wave_i", 0) + 1
            if i >= len(BLOCKS):
                i = LOOP_FROM
            self.s["wave_i"] = i
            self.s["wave_left"] = BLOCKS[i][1]

    def _repeat_ok(self, t: dict, keys: list[str], block: str) -> bool:
        """Tier S anthems may come back once, >= S_REPEAT_AFTER songs later, only in a peak block,
        and never two encores within ENCORE_GAP songs."""
        k = song_key(t)
        if t.get("tier") != "S" or MOOD_BLOCK.get(block, block) not in PEAK_BLOCKS or keys.count(k) >= 2:
            return False
        if any(keys[:j].count(x) for j, x in enumerate(keys) if j >= len(keys) - ENCORE_GAP):
            return False  # an encore already happened recently
        if k not in keys:          # the current song (not in history yet): not a repeat candidate
            return False
        last = len(keys) - 1 - keys[::-1].index(k)
        return len(keys) - last >= S_REPEAT_AFTER

    def pick(self, cur: dict | None, mood: str, queue: dict) -> tuple[dict | None, str]:
        """The next song after cur. The live player plans the song after B as soon as B's audio is QUEUED, ~20 s
        before B is audible and _announce calls played(B) (12-01 review, verified): picks ran without B in the
        history (artist rule, no two fillers, anchor counter, block countdown all one song behind). So when cur
        isn't counted yet, pick on a copy of the state with cur played; the real state is left to _announce."""
        hist = self.s.get("history", [])
        if cur and (not hist or hist[-1] != cur["i"]):
            import copy
            shadow = copy.copy(self)
            shadow.s = json.loads(json.dumps(self.s))
            shadow.played(cur, mood)
            return Planner._pick(shadow, cur, mood, queue)
        return self._pick(cur, mood, queue)

    def _pick(self, cur: dict | None, mood: str, queue: dict) -> tuple[dict | None, str]:
        hist = self.s.get("history", [])
        bucket = self.bucket(mood)
        # 1) forced / approved requests first
        for lst in ("up_next",):
            while queue.get(lst):
                item = queue[lst][0]
                t = self.lib.get(item["i"])
                queue[lst].pop(0)
                if t:
                    who = f" (request{' from ' + item['by'] if item.get('by') else ''})"
                    # "▶ next": the host pressed ▶ Next (force) - it plays next even by a cut (player: no bridge)
                    return t, f"queue{who}" + (" · ▶ next" if item.get("force") else "")
        # 2) slow requests parked for a low-energy block
        if bucket in LOW_ENERGY and queue.get("cooldown"):
            item = queue["cooldown"].pop(0)
            if item["i"] in self.lib:
                return self.lib[item["i"]], "cooldown request"
        # ...but never longer than COOLDOWN_MAX_AGE songs (12-01 review, verified: Welcome -> Close is ~74 songs, a
        # slow request at 23:30 waited until ~03:00): then it plays as a breather, if the last 2 songs weren't slow
        if queue.get("cooldown") and pop_ok_slow(self.lib, hist, cur):
            n_now = self.s.get("n_played", 0)
            old = [x for x in queue["cooldown"] if n_now - x.get("at", n_now) >= COOLDOWN_MAX_AGE and x["i"] in self.lib]
            if old:
                item = old[0]
                queue["cooldown"] = [y for y in queue["cooldown"] if y is not item]
                who = f" from {item['by']}" if item.get("by") else ""
                return self.lib[item["i"]], f"request{who} · slow song as a breather (waited {COOLDOWN_MAX_AGE}+ songs)"
        keys = [song_key(self.lib[i]) for i in hist if i in self.lib]
        recent = set(keys[-NO_REPEAT:])
        if cur:
            recent.add(song_key(cur))
        # 2026-12-01: the same song under another spelling / a second copy of its audio counts as played too
        recent |= self.twin_keys(hist[-NO_REPEAT:] + ([cur["i"]] if cur else []))
        # the pop block and the chalga night never leak into each other
        lib = [t for t in self.lib.values() if (t.get("m") == POP_BUCKET) == (bucket == POP_BUCKET)]
        lib = lib or list(self.lib.values())
        # songs that must not be picked now (the DJ's ✕ skip list, songs already tried for this slot). Removed
        # outright: 11-30 they were faked into the history instead, which (a) padded it by ~50 plays so the
        # 40-song encore gap passed 7 songs after a play, and (b) let the encore rule bring a ✕'d song back
        # ('Окадар' 3x in one retry loop, 8 songs after it played).
        ex = getattr(self, "exclude", None)
        if ex:
            lib = [t for t in lib if t["i"] not in ex]
        # the host's live instructions (AI picks only: requests and the DJ's up_next were handled above)
        rules = _brief_rules()
        fo_ok = bucket == POP_BUCKET or _foreign_ok(rules)
        if not fo_ok:                       # Bulgarian only, unless the host asked for foreign songs
            lib = [t for t in lib if not t.get("foreign")] or lib
        bad = muffled_ids()                 # botched audio: not an AI pick until it's upgraded
        if bad:
            lib = [t for t in lib if t["i"] not in bad] or lib
        name, _, _, anchor_every, flt = self.block()
        if mood in BUCKETS:  # manual mood from the booth / Claude: plain bucket filter
            name, anchor_every, flt = BUCKETS[mood], 3, (lambda t: mood_fits(t, mood))   # was every 2nd: zigzag
        if fo_ok and bucket != POP_BUCKET:   # asked for: foreign songs may join any block (flow + nudge choose)
            flt = (lambda t, f=flt: f(t) or bool(t.get("foreign")))
        fresh = [t for t in lib if song_key(t) not in recent or self._repeat_ok(t, keys, name)]
        nud = lambda t: 0.0  # noqa: E731
        if rules:
            import dj_brief
            if any(r.get("kind") == "ban" for r in rules):
                fresh = [t for t in fresh if not dj_brief.banned(t, rules)] or fresh
                lib = [t for t in lib if not dj_brief.banned(t, rules)] or lib
            nud = lambda t: dj_brief.nudge(t, rules)  # noqa: E731
        pool = [t for t in fresh if flt(t)]
        if len(pool) < 3:  # block pool exhausted: same bucket, then anything fresh
            pool = ([t for t in fresh if mood_fits(t, mood)] if mood in BUCKETS else []) or \
                   [t for t in fresh if t.get("m", "W") == bucket] or fresh
        if not pool:
            last = hist[-1:] + ([cur["i"]] if cur else [])
            pool = [t for t in lib if t["i"] not in last] or lib
        want_anchor = self.s.get("since_anchor", 0) >= anchor_every - 1
        anchors = [t for t in pool if t.get("p", 0) >= ANCHOR_POP and not (name == "Welcome" and t.get("tier") == "S")]
        rule = MOOD_BLOCK.get(name, name)   # a manual mood follows its auto block's rules
        if rule == "Retro singalong":  # the 1990s-2000s canon first, 2010s anthems only as backup
            old = [t for t in pool if t.get("tier") == "R" or _old(t)]
            anchors = [t for t in anchors if t.get("tier") == "R"] or anchors
            pool = old or pool
        if want_anchor and cur and anchors:   # an anthem only if it doesn't yank the energy (audit: 0.99 -> 0.06)
            ce = feats(cur).get("energy")
            if ce is not None:
                anchors = [t for t in anchors if feats(t).get("energy") is None
                           or abs(feats(t)["energy"] - ce) <= 0.35]
        if want_anchor and not anchors:
            # no anthem left that fits (Build/Peak have 28 club anthems for ~29 slots a night, 12-01 review): the slot
            # goes to the biggest remaining hits (p >= HIT_POP: 155 club songs); played() counts it as the anchor
            ce = feats(cur).get("energy") if cur else None
            anchors = [t for t in pool if t.get("p", 0) >= HIT_POP and (ce is None or feats(t).get("energy") is None
                                                                      or abs(feats(t)["energy"] - ce) <= 0.35)]
        if want_anchor and not anchors:
            # nothing at all: an ordinary slot (the 3x popularity weight must not stay on for every pick)
            want_anchor = False
        if want_anchor:
            pool = anchors or pool
        else:  # keep the anthems for anthem slots, or they're all burnt in the first hour
            pool = [t for t in pool if t.get("p", 0) < ANCHOR_POP] or pool
        last2 = [self.lib.get(i, {}) for i in hist[-2:]] + ([cur] if cur else [])
        if rule != "Close" and any(x.get("m") == "L" for x in last2):  # slow songs alone, >= 2 songs apart
            pool = [t for t in pool if t.get("m") != "L"] or pool
        recent_leads = [self.lib.get(i) or {} for i in hist[-3:]]   # songs, for artist_clash (2026-12-01)
        # house rule "no artist of the last 3 tracks" as a filter (12-01 sim: the -8 penalty lost to anthem/style
        # bonuses for featured artists 3 songs back: Galin & Azis -> Azis); only if something else is left
        pool = [t for t in pool if not artist_clash(t, recent_leads)] or pool
        last_filler = bool(hist) and self.lib.get(hist[-1], {}).get("p", 5) <= FILLER_P
        size = self.block()[1]
        done_frac = 1.0 - (self.s.get("wave_left", size) - 1) / max(1, size - 1) if size > 1 else 0.5
        if mood in BUCKETS:               # open-ended: aim at the middle of its block's energy range
            done_frac = 0.5
        e0, e1 = BLOCK_ENERGY.get(rule, (0.5, 0.7))
        target_e = e0 + (e1 - e0) * min(1.0, max(0.0, done_frac))
        bc = self.block_change(mood)
        # 3) "soon" requests: the first slot 2-6 songs out where the song fits the floor (tempo, energy);
        #    the 6th song is the deadline. Most-voted first.
        soon = queue.get("soon") or []
        n_now = self.s.get("n_played", 0)
        if soon:
            ready = []
            for x in soon:
                t = self.lib.get(x["i"])
                age = n_now - x.get("at", n_now)
                if not t or age < SOON_MIN_AGE:
                    continue
                f = feats(t)
                gap = tx.bpm_gap(cur.get("b", 0), t.get("b", 0)) if cur else 0.0
                fits = gap <= 0.08 and (f.get("energy") is None or abs(f["energy"] - target_e) <= 0.3)
                if age >= SOON_MAX_AGE or fits:
                    ready.append((age >= SOON_MAX_AGE, x.get("votes", 1), -x.get("at", 0), x, t))
            if ready:
                due, votes, _, x, t = max(ready, key=lambda r: r[:3])
                queue["soon"] = [y for y in soon if y is not x]
                who = f" from {x['by']}" if x.get("by") else ""
                return t, f"request{who}{f' x{votes}' if votes > 1 else ''} · {'due now' if due else 'fits the flow here'}"
            pool = [t for t in pool if t["i"] not in {x["i"] for x in soon}] or pool   # don't play them early by chance
        first = sorted(pool, key=lambda t: -(score(t, cur, want_anchor, recent_leads, last_filler, target_e, bc) + nud(t)))[:12]
        # 2-step lookahead: prefer songs that have a good song after them (no dead ends, smooth runs)
        nxt_pool = [t for t in pool if t.get("p", 0) < ANCHOR_POP] or pool
        nxt_e = target_e + (e1 - e0) / max(1, size)
        def ahead(b: dict) -> float:
            cands = [c for c in nxt_pool if c["i"] != b["i"] and lead(c) != lead(b)]
            if BLENDMAP:                  # a song that blends into nothing good is a dead end
                return max((flow(c, b, nxt_e) + 0.3 * c.get("p", 5) + blend_bonus(b, c) + style_bonus(b, c)
                            for c in cands), default=-5.0)
            return max((flow(c, b, nxt_e) + 0.3 * c.get("p", 5) + style_bonus(b, c) for c in cands), default=-5.0)
        total = {t["i"]: score(t, cur, want_anchor, recent_leads, last_filler, target_e, bc) + LOOKAHEAD_W * ahead(t)
                 + nud(t) for t in first}
        ranked = sorted(first, key=lambda t: -total[t["i"]])
        best, llm_why = ranked[0], ""
        # only near-equals on flow go to the LLM: taste decides between good options, never against the flow
        shortlist = [t for t in ranked[:6] if total[t["i"]] >= total[best["i"]] - 3.5]
        if BLENDMAP:                      # DeepSeek can't hear transitions: only blendable songs, if there are any
            shortlist = [t for t in shortlist if blend_code(cur, t) not in ("d", "c", "n")] or shortlist
            best = shortlist[0]
        if USE_LLM and not getattr(self, "no_llm", False) and len(shortlist) > 1:   # taste: DeepSeek picks
            try:
                import chooser
                ids = [i for i in hist[-6:] if i in self.lib] + ([cur["i"]] if cur else [])
                ids = [i for k, i in enumerate(ids) if i not in ids[k + 1:]][-5:]    # no duplicates
                recent_t = [self.lib[i] for i in ids]
                ctx = {"block": name, "block_progress": f"{min(1.0, max(0.0, done_frac)):.0%}",
                       "anthem_slot": want_anchor, "time": time.strftime("%H:%M")}
                if rules:
                    import dj_brief
                    lines = dj_brief.brief_lines(rules)
                    if lines:
                        ctx["dj_brief"] = lines
                sound = (lambda t: style_word(cur, t)) if STYLE else None
                k, reason, src = chooser.choose_next(shortlist, recent_t, ctx, feats, chorus_hook, sound)
                best, llm_why = shortlist[k], (f" · {reason}" if reason else "")
            except Exception:  # noqa: BLE001
                pass
        why = f"{name}{' · anchor' if best.get('p', 0) >= ANCHOR_POP else ''} · {pop_label(best)}{llm_why}"
        if song_key(best) in keys:
            why += " · encore"
        return best, why

    def played(self, t: dict, mood: str):
        self.s.setdefault("history", []).append(t["i"])
        self.s["history"] = self.s["history"][-400:]
        every = 3 if mood in BUCKETS else self.block()[3]
        due = self.s.get("since_anchor", 0) >= every - 1
        # an anthem, or the biggest-hit stand-in in an anthem slot (pick() when no anthem is left), resets the count
        hit = t.get("p", 0) >= ANCHOR_POP or (due and t.get("p", 0) >= HIT_POP)
        self.s["since_anchor"] = 0 if hit else self.s.get("since_anchor", 0) + 1
        self.s["n_played"] = self.s.get("n_played", 0) + 1
        self.s["cur_block"] = self.block_name(mood)
        self.advance(mood)

    def block_change(self, mood: str) -> bool:
        """Is the next pick the first song of a new style block? (-> short, hard transition)"""
        return self.s.get("cur_block") not in (None, self.block_name(mood))


def play_target(t: dict, block: str) -> float:
    """How long this song should play (s). Research: retro megamix blocks 1:20-2:30 per song, peak sets
    ~2:45-3:00 (range 1:40-3:50), big singalongs longer - the crowd wants the last chorus."""
    block = MOOD_BLOCK.get(block, block)
    if block == "Retro singalong":
        return random.uniform(85, 145)
    if block == "Close":
        return random.uniform(190, 240)
    p = t.get("p", 5)
    if p >= 9:
        return random.uniform(180, 225)
    if p <= 4:
        return random.uniform(105, 150)
    return random.uniform(140, 190)


def voice_exit(t: dict, start: float, target: float, not_before: float = 0.0) -> dict | None:
    """Best voice-safe exit (plan.exits): right after a sung line, on A's bar, with instrumental after it.
    Prefers instrumental breaks/outros with room for a long blend, close to the play target."""
    try:
        from plan import exits, load_analysis
        an = load_analysis(t["i"])
        if not an:
            return None
        cands = [e for e in exits(t, an, start, target) if e["h"] - start >= 60 and e["h"] >= not_before
                 and e["h"] <= an["len"] - 12]   # the mix needs A's audio: an exit 2 s before the end = safety cut
    except Exception:  # noqa: BLE001
        return None
    if not cands:
        return None
    def val(e):
        return -abs(e["h"] - start - target) / 25.0 + {"break": 1.0, "outro": 0.8}.get(e["kind"], 0.0) + min(e["gap"], 10) / 10
    return max(cands, key=val)


def choose_out(t: dict, start: float, block: str, struct: dict) -> dict:
    """Voice-aware exit when the song is analysed (never cut a singer mid-line), else the chorus-end logic."""
    ve = voice_exit(t, start, play_target(t, block))
    if ve:
        t = dict(t)
        t["o"], t["gap"], t["exit_line"] = round(ve["h"], 3), ve["gap"], ve.get("text", "")
        t["play"] = round(t["o"] - start)
        return t
    return choose_out_struct(t, start, block, struct)


def choose_out_struct(t: dict, start: float, block: str, struct: dict) -> dict:
    """Copy of t whose cue-out `o` is the chorus end (data/structure.json) closest to the play target,
    never before the first chorus has finished and never < 60 s after `start` (0 = from the intro for
    fades, d = from the drop otherwise). The old outro point stays a candidate."""
    t = dict(t)
    s = struct.get(str(t["i"])) or {}
    old, length = float(t["o"]), float(t.get("l") or float(t["o"]) + 20)
    c1 = float(s.get("c1") or 0)
    # A must stay loud through the first ~60% of a 32-beat blend: the old outro cue is the start of
    # the last 4-bar phrase before the music fades, so the loud part ends ~4 s after it.
    room = 0.6 * 32 * 60.0 / max(60.0, float(t.get("b") or 120))
    loud_end = min(old + 4.0, length - 3.0)
    cands = [float(x) for x in s.get("x", []) if x >= c1 and x + room <= loud_end]
    cands = [x for x in cands if x - start >= 60]
    if not cands:  # no usable chorus end: one 32-beat phrase before the old outro cue
        fb = old - 32 * 60.0 / max(60.0, float(t.get("b") or 120))
        cands = [fb if fb - start >= 60 else old]
    target = start + play_target(t, block)
    t["o"] = round(min(cands, key=lambda x: abs(x - target)), 3)
    t["play"] = round(t["o"] - start)
    return t


def voice_entry(cur: dict, t: dict, kind: str, entry: float) -> tuple[dict, float]:
    """Cue the incoming song so its singing starts only after the handover: B starts at an instrumental
    stretch before an entry line (intro / fresh phrase / first chorus). Blend length from A's
    instrumental gap after its exit, so A is never heard singing under B."""
    try:
        from plan import downbeats, entries, load_analysis
        bn = load_analysis(t["i"])
    except Exception:  # noqa: BLE001
        bn = None
    t = dict(t)
    beat_a = 60.0 / max(60.0, float(cur.get("b") or 120))
    gap_a = cur.get("gap")
    if kind == "blend" and gap_a is not None:
        t["blend_n"] = 32 if gap_a >= 0.75 * 32 * beat_a else 16 if gap_a >= 0.75 * 16 * beat_a else 8
    if not bn:
        return t, entry
    n = t.get("blend_n", tx.blend_beats(cur, t)) if kind == "blend" else 4
    beat_b = 60.0 / max(60.0, float(t.get("b") or 120))
    ens = [e for e in entries(t, bn) if e["at"] <= 90]
    if not ens:
        return t, entry
    # the most instrumental room before a line, preferring the intro and the first chorus
    e = max(ens, key=lambda e: min(e["pre"], n * beat_b) + {"intro": 2.0, "chorus": 1.5}.get(e["kind"], 0.0)
            - (3.0 if not e.get("loud", True) else 0.0))
    dbs = downbeats(t["i"])
    if kind == "blend":
        want = e["at"] - min(e["pre"], 0.75 * n * beat_b)          # B sings only in the last quarter or after
        cue = max([d for d in dbs if d <= want], default=max(0.0, want)) if dbs else max(0.0, want)
        t["cue_in"] = round(max(0.0, cue), 3)
        return t, t["cue_in"]
    land = max([d for d in dbs if d <= e["at"] + 0.05], default=e["at"]) if dbs else e["at"]
    t["land"] = round(max(0.0, land), 3)                           # cut: B lands on its phrase bar
    return t, t["land"]


MIXXX_EXE = r"C:\Program Files\Mixxx\mixxx.exe"


def mixxx_state() -> str:
    """'ok' | 'hung' (main window not responding: library/loading dead, decks still play) | 'gone'."""
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if not u.IsWindowVisible(h):
            return True
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        hp = k.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
        if hp:
            buf, n = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
            if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)) and buf.value.lower().endswith("mixxx.exe"):
                found.append(h)
            k.CloseHandle(hp)
        return True
    u.EnumWindows(cb, 0)
    if not found:
        return "gone"
    return "hung" if all(u.IsHungAppWindow(h) for h in found) else "ok"


def label(t: dict | None) -> str:
    return f"{t.get('a', '?')} – {t.get('t', '?')}" if t else "-"


# ---------------------------------------------------------------- live loop

class Autopilot:
    def __init__(self, test: bool = False):
        self.test = test  # --test: jump each track to TEST_LEAD s before its mix point
        from mixxx_link import MixxxLink
        self.link = MixxxLink()
        if not self.link.wait_ready(8):
            raise SystemExit("Mixxx mapping not responding: is Mixxx open with 'AI-DJ Bridge' enabled on the loopMIDI port?")
        self.lib_mtime = 0
        self.reload_library()
        st = raw_state = read_json(STATE, {}) or {}
        if time.time() - float(st.get("epoch") or 0) > NEW_NIGHT_AFTER:  # last night's history: start fresh
            st = {}
        self.s = {k: st.get(k) for k in ("history", "wave_i", "wave_left", "since_anchor", "cur_block", "n_played")
                  if st.get(k) is not None}
        self.s.setdefault("wave_i", 0)
        self.s.setdefault("wave_left", WAVE[0][1])
        self.planner = Planner(self.lib, self.s)
        self.active = None          # deck number playing the main track
        self.tracks = {1: None, 2: None}
        self.next_why = ""
        self.kind = None
        self.prepared = False
        self.armed = False
        self.armed_at = 0.0
        self.arm_ts = 0.0
        self.cut_ts = 0.0
        self.wd_ts = 0.0            # Mixxx watchdog: last check, since when frozen, warned
        self.hung_since = 0.0
        self.hung_warned = False
        self.home_ts = 0.0
        self.adopt(raw_state)

    def adopt(self, st: dict):
        """Restarted mid-song: keep the deck that's playing instead of starting over (state.json says
        which track it is; the duration must match)."""
        time.sleep(0.6)  # first status frames from Mixxx
        lib = {t["i"]: t for t in self.lib}
        for n, d in self.link.decks.items():
            info = (st.get("decks") or {}).get(str(n)) or {}
            t = lib.get(info.get("id"))
            if not (d.playing and t and abs(d.dur - float(t.get("l") or 0)) < 1.5):
                continue
            s = self.struct.get(str(t["i"])) or {}
            target = play_target(t, self.planner.block_name("auto"))
            cands = [float(x) for x in s.get("x", []) + [t["o"]] if float(x) > d.sec + 25]
            t = dict(t, o=round(min(cands, key=lambda x: abs(x - target)) if cands else d.sec + 25, 3))
            self.active, self.tracks[n] = n, t
            feed(f"↻ resumed on deck {n}: {label(t)}, mixing out at {int(t['o']) // 60}:{int(t['o']) % 60:02d}", "sys")
            return

    def reload_library(self):
        from djcore import LIBRARY
        try:
            m = LIBRARY.stat().st_mtime
        except FileNotFoundError:
            raise SystemExit("data/library.json missing - run scripts\\tag_library.py first")
        if m != self.lib_mtime:
            self.lib = load_library()
            self.lib_mtime = m
            if hasattr(self, "planner"):
                self.planner.lib = {t["i"]: t for t in self.lib if t.get("d") is not None and t.get("o")}
        sp = DATA / "structure.json"   # chorus ends (structure.py); also reloaded when that file changes
        sm = sp.stat().st_mtime if sp.exists() else 0
        if sm != getattr(self, "struct_mtime", None):
            self.struct = read_json(sp, {}) or {}
            self.struct_mtime = sm

    # -------------------------------------------------- deck ops
    def load(self, deck: int, t: dict) -> bool:
        ok = self.link.load_track(deck, t, search_token(t["i"]))
        if not ok:
            feed(f"⚠ could not load {label(t)} - is it in Mixxx's library? (rescan)", "warn")
            return False
        self.link.reset_deck(deck, volume=0.0)
        if not self.link.set_cues(deck, float(t["d"]), float(t["o"])):
            feed(f"⚠ hotcues didn't stick on {label(t)} - Mixxx will seek to the drop instead", "warn")
        self.tracks[deck] = t
        return True

    def start_first(self, mood: str):
        holder = {}

        def fn(q):
            holder["res"] = self.planner.pick(None, mood, q)

        update_json(QUEUE, DEFAULT_QUEUE, fn)
        t, why = holder.get("res") or (None, "")
        if t:
            t = choose_out(t, 0.0, self.planner.block_name(mood), self.struct)
        if not t or not self.load(1, t):
            time.sleep(3)
            return
        self.link.seek(1, max(0.0, float(t["o"]) - TEST_LEAD) if self.test else 0.0)
        self.link.set("[Channel1]", "volume", 1.0)
        self.link.set("[Master]", "crossfader", 0.0)
        self.link.set("[Channel1]", "play", 1)
        self.active = 1
        self.planner.played(t, mood)
        feed(f"▶ opening with {label(t)} ({why})")

    def rescan_safe(self) -> bool:
        """A library rescan may stall Mixxx's window; only rescan when no song load is due soon: the next
        song is already loaded, or the next load is >= 60 s away."""
        if self.active is None or not self.tracks.get(self.active):
            return True
        if self.prepared:
            return True
        A, cur = self.link.decks[self.active], self.tracks[self.active]
        return float(cur["o"]) - PRELOAD_LEAD - A.sec >= 60

    @property
    def mixxx_bad(self) -> bool:
        return bool(self.hung_since) and time.time() - self.hung_since > 15

    def watchdog(self):
        """Mixxx's window froze tonight (2026-11-29 ~20:20): decks kept playing but the library ignored
        every move, so no next song could load -> silence. Detect it; restart Mixxx at the next mix point."""
        if time.time() - self.wd_ts < 5:
            return
        self.wd_ts = time.time()
        st = mixxx_state()
        if st == "ok":
            if self.hung_warned:
                feed("Mixxx is responding again", "sys")
            self.hung_since, self.hung_warned = 0.0, False
            return
        if not self.hung_since:
            self.hung_since = time.time()
        elif time.time() - self.hung_since > 30 and not self.hung_warned:
            self.hung_warned = True
            feed(f"⚠ Mixxx {'is not running' if st == 'gone' else 'froze (window not responding)'}: the song keeps "
                 f"playing, but nothing new can load. Restarting it at the mix point.", "warn")

    def recover_mixxx(self):
        feed("⚠ restarting Mixxx (about 15 s break)", "warn")
        import subprocess
        subprocess.run(["taskkill", "/F", "/IM", "mixxx.exe"], capture_output=True)
        time.sleep(2)
        subprocess.Popen([MIXXX_EXE], close_fds=True)
        t0 = time.time()
        while time.time() - t0 < 90 and mixxx_state() != "ok":
            time.sleep(1)
        time.sleep(3)
        self.link._ready = False
        self.link.wait_ready(30)
        self.link._row = None
        self.link.events.clear()
        self.active, self.tracks = None, {1: None, 2: None}
        self.prepared = self.armed = False
        self.hung_since, self.hung_warned, self.wd_ts = 0.0, False, time.time()
        feed("Mixxx restarted", "sys")

    def prepare_next(self, mood: str, forced_only: bool = False):
        if self.mixxx_bad:          # loading would hang the loop; keep playing, recover at the mix point
            return False
        other = 2 if self.active == 1 else 1
        cur = self.tracks[self.active]

        def take(q):
            if forced_only and not (q.get("up_next") and q["up_next"][0].get("force")):
                return None
            return self.planner.pick(cur, mood, q)

        holder = {}

        def fn(q):
            holder["res"] = take(q)

        update_json(QUEUE, DEFAULT_QUEUE, fn)
        res = holder.get("res")
        if not res:
            return False
        t, why = res
        kind = tx.choose(cur, t, block_change=self.planner.block_change(mood))
        cur = self.replan_exit(cur)
        entry = tx.blend_in_point(cur, t) if kind == "blend" else float(t["d"])
        t, entry = voice_entry(cur, t, kind, entry)
        t = choose_out(t, entry, self.planner.block_name(mood), self.struct)
        for k in ("cue_in", "blend_n", "land"):
            if k in res[0] and k not in t:
                t[k] = res[0][k]
        if not self.load(other, t):
            return False
        self.kind = kind
        self.next_why = why
        self.prepared = True
        self.armed = False
        gap = tx.bpm_gap(cur.get("b", 0), t.get("b", 0)) * 100
        if cur.get("exit_line"):
            why += f" · leaves after '{cur['exit_line'][:30]}'"
        feed(f"next: {label(t)} · {why} · {self.kind} ({cur.get('b', 0):.0f}→{t.get('b', 0):.0f} bpm, {gap:.0f}%)"
             f" · plays {t['play'] // 60}:{t['play'] % 60:02d}")
        return True

    def replan_exit(self, cur: dict) -> dict:
        """The current song's exit was chosen when it loaded; if it's not analysed-voice-safe yet (or a
        better one is still ahead), move it to a voice-safe one >= 30 s from now."""
        if cur.get("gap") is not None:
            return cur
        try:
            pos = self.link.decks[self.active].sec
        except Exception:  # noqa: BLE001
            return cur
        ve = voice_exit(cur, 0.0, float(cur["o"]), not_before=pos + 30)
        if ve and abs(ve["h"] - float(cur["o"])) <= 45:
            cur = dict(cur)
            cur["o"], cur["gap"], cur["exit_line"] = round(ve["h"], 3), ve["gap"], ve.get("text", "")
            self.tracks[self.active] = cur
            # NOT link.set_cues here: it places hotcues by seeking, which made the live song jump to its new
            # exit (2026-11-29 20:49 and 20:54). Transitions use cur["o"] in seconds; hotcue 2 is display only.
            feed(f"exit moved to {int(cur['o']) // 60}:{int(cur['o']) % 60:02d}, right after a sung line "
                 f"({ve['gap']:.0f}s instrumental after)")
        return cur

    def arm(self, now_sec: float | None = None):
        a, b = self.active, (2 if self.active == 1 else 1)
        cur, nxt = dict(self.tracks[a]), self.tracks[b]
        if now_sec is not None:  # skip: transition from right here (snap is done by Mixxx's beat)
            beat = 60.0 / max(60.0, float(cur.get("b") or 120))
            cur["o"] = now_sec + (4 * beat if self.kind == "loop" else 1.0)
        self.armed_at = tx.arm(self.link, self.kind, a, b, cur, nxt)
        self.armed = True
        self.arm_ts = time.time()

    def on_cut(self, mood: str):
        a = self.active
        b = 2 if a == 1 else 1
        t = self.tracks[b]
        self.active = b
        self.prepared = self.armed = False
        self.cut_ts = time.time()
        self.planner.played(t, mood)
        feed(f"▶ {label(t)} ({self.kind})")

    def tempo_home(self, deck: int):
        """Drift back to the song's own tempo over ~20 s after a synced blend. Sync is often already off
        by now (2026-11-29: a song stayed 8.5% slow for its whole play), so check the rate, not sync."""
        d = self.link.decks[deck]
        if d.sync > 0.5 or abs(d.rate) > 0.002:
            g = f"[Channel{deck}]"
            self.link.set(g, "sync_enabled", 0)
            self.link.ramp(g, "rate", 0.0, 4000)    # 20 s sounded bad (user, 2026-11-29): home in 4 s
            self.home_ts = time.time()

    def after_done(self):
        b = self.active
        g = f"[Channel{b}]"
        self.tempo_home(b)
        old = 2 if b == 1 else 1
        self.link.reset_deck(old, volume=0.0)
        t = self.tracks[b]
        if self.test and t and self.link.decks[b].sec < float(t["o"]) - TEST_LEAD:
            self.link.seek(b, float(t["o"]) - TEST_LEAD)

    # -------------------------------------------------- state for booth / Claude
    def publish(self, mood: str):
        decks = {}
        for n, d in self.link.decks.items():
            t = self.tracks.get(n)
            decks[n] = {"id": t["i"] if t else None, "title": label(t), "pos": round(d.sec, 1),
                        "dur": round(d.dur, 1), "bpm": round(d.bpm, 1), "play": d.playing,
                        "m": t.get("m") if t else None, "outro": t.get("o") if t else None}
        nxt = self.tracks.get(2 if self.active == 1 else 1) if self.prepared else None
        write_json(STATE, {
            "ts": time.strftime("%H:%M:%S"), "active": self.active, "decks": decks, "mood": mood,
            "bucket": self.planner.bucket(mood), "block": self.planner.block_name(mood), "epoch": time.time(),
            "wave_i": self.s.get("wave_i"), "wave_left": self.s.get("wave_left"),
            "since_anchor": self.s.get("since_anchor", 0), "cur_block": self.s.get("cur_block"), "next": {"id": nxt["i"], "title": label(nxt), "why": self.next_why,
                                                                    "kind": self.kind} if nxt else None,
            "armed_at": self.armed_at if self.armed else None, "history": self.s.get("history", [])[-400:],
            "n_played": self.s.get("n_played", 0),
            "mixxx": "frozen" if self.mixxx_bad else "ok",
        })

    # -------------------------------------------------- main loop
    def run(self):
        feed("autopilot online")
        last_pub = 0.0
        while True:
            self.reload_library()
            c = read_json(CONTROL, DEFAULT_CONTROL) or dict(DEFAULT_CONTROL)
            mood = c.get("mood", "auto")
            if c.get("rescan") and self.rescan_safe():
                from mixxx_link import rescan_library
                ok = rescan_library()
                feed("library rescan " + ("started" if ok else "FAILED - use Library > Rescan in Mixxx"), "sys")
                update_json(CONTROL, DEFAULT_CONTROL, lambda x: x.update(rescan=False))

            if c.get("paused"):
                if time.time() - last_pub > 1:
                    self.publish(mood)
                    last_pub = time.time()
                time.sleep(0.5)
                continue

            self.watchdog()
            if self.active is None or not self.tracks[self.active]:
                if self.mixxx_bad:
                    self.recover_mixxx()
                self.start_first(mood)
                continue

            A = self.link.decks[self.active]
            cur = self.tracks[self.active]

            # Mixxx events: cut -> new track is live; done -> cleanup
            for ts, ev in list(self.link.events):
                if ts < self.arm_ts:
                    continue
                if ev[0] == "cut" and self.armed:
                    self.on_cut(mood)
                elif ev[0] == "done" and ts > self.cut_ts and self.cut_ts:
                    self.after_done()
                    self.cut_ts = 0
            A = self.link.decks[self.active]
            cur = self.tracks[self.active]

            if (not self.armed and (not self.cut_ts or time.time() - self.cut_ts > 40) and abs(A.rate) > 0.002 and A.playing
                    and time.time() - self.home_ts > 8 and time.time() - self.arm_ts > 25):
                self.tempo_home(self.active)
                feed(f"tempo back to the song's own speed ({-A.rate * 8:+.1f}% → 0)", "sys")

            # frozen Mixxx and nothing loaded next: restart it when the song reaches its (voice-safe) exit
            if self.mixxx_bad and not self.prepared and (not A.playing or A.sec >= float(cur["o"]) - 0.3):
                self.recover_mixxx()
                continue

            skip = c.get("skip")
            if skip:
                update_json(CONTROL, DEFAULT_CONTROL, lambda x: x.update(skip=False))
                feed("⏭ skip requested", "sys")

            # forced request arrived while another track is already prepared -> swap it in
            if self.prepared and not self.armed:
                q = read_json(QUEUE, DEFAULT_QUEUE) or {}
                if q.get("up_next") and q["up_next"][0].get("force"):
                    self.prepare_next(mood, forced_only=True)

            if not self.prepared and (skip or A.sec >= float(cur["o"]) - PRELOAD_LEAD):
                self.prepare_next(mood)
            if self.prepared and not self.armed:
                beat = 60.0 / max(60.0, float(cur.get("b") or 120))
                start = tx.start_time(self.kind, cur, beat)
                if skip:
                    self.arm(now_sec=A.sec)
                    feed(f"transition now ({self.kind})", "sys")
                elif A.sec >= start - ARM_LEAD:
                    self.arm()
            # safety net: outgoing track ended but no cut happened
            if self.armed and A.dur and (A.pos > 0.995 or (not A.playing and A.sec > float(cur["o"]) + 5)):
                b = 2 if self.active == 1 else 1
                self.link.abort()
                self.link.seek(b, float(self.tracks[b]["d"]))
                from mixxx_link import eq, qfx
                for k in ("parameter1", "parameter2", "parameter3"):   # a blend starts B with its bass killed
                    self.link.set(eq(b), k, 1)
                self.link.set(qfx(b), "super1", 0.5)
                self.link.set(f"[Channel{b}]", "volume", 1.0)
                self.link.set(f"[Channel{b}]", "play", 1)
                feed("⚠ safety cut (transition didn't fire)", "warn")
                self.on_cut(mood)
            # safety net: live deck "playing" before its start = silence (bad hotcue jump) -> go to the drop
            A = self.link.decks[self.active]
            if A.playing and A.dur and A.sec < -1 and time.time() - self.cut_ts > 1.5:
                self.link.seek(self.active, float(self.tracks[self.active].get("d") or 0))
                feed("⚠ dead air caught (deck before its start) - jumped to the drop", "warn")

            if time.time() - last_pub > 1:
                self.publish(mood)
                last_pub = time.time()
            time.sleep(0.2)


def dry_run(n: int = 25, summary: bool = False):
    import collections
    lib = load_library()
    if not lib:
        print("library empty")
        return
    st = {"wave_i": 0, "wave_left": BLOCKS[0][1]}
    p = Planner(lib, st)
    cur, kinds, tiers, block = None, collections.Counter(), collections.Counter(), None
    struct, plays = read_json(DATA / "structure.json", {}) or {}, []
    for k in range(n):
        q = {"up_next": [], "cooldown": []}
        change = p.block_change("auto")
        t, why = p.pick(cur, "auto", q)
        kind = tx.choose(cur, t, block_change=change) if cur else "-"
        entry = 0.0 if kind == "-" else tx.blend_in_point(cur, t) if kind == "blend" else float(t["d"])
        t = choose_out(t, entry, p.block_name("auto"), struct)
        plays.append(t["play"])
        kinds[kind] += 1
        tiers[t.get("tier", "?")] += 1
        if not summary:
            if p.block()[0] != block:
                block = p.block()[0]
                print(f"--- {block} ---")
            fe = feats(t)
            en = f"E{fe['energy']:.2f}" if fe.get("energy") is not None else "E -  "
            print(f"{k + 1:3d}. [{t.get('m')}{t.get('v')}] {t.get('b', 0):5.1f}bpm {en} p{t.get('p', '?'):<2} {kind:5s} "
                  f"{t['play'] // 60}:{t['play'] % 60:02d} "
                  f"{label(t)}  ({why})")
        p.played(t, "auto")
        cur = t
    import statistics as st
    print("transitions:", dict(kinds), "| tiers:", dict(sorted(tiers.items())),
          f"| play median {st.median(plays):.0f}s, range {min(plays)}-{max(plays)}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--dry-n", type=int, default=25, help="songs to simulate with --dry (130 = a 6-hour night)")
    ap.add_argument("--summary", action="store_true", help="with --dry: only the totals")
    ap.add_argument("--llm", action="store_true", help="with --dry: DeepSeek picks from the shortlist (live: always)")
    ap.add_argument("--test", action="store_true", help=f"quick test: each track jumps to {TEST_LEAD:.0f}s before "
                    "its mix-out point, so a real transition happens about every minute")
    args = ap.parse_args()
    if args.dry:
        USE_LLM = args.llm
        dry_run(args.dry_n, args.summary)
    else:
        try:
            Autopilot(test=args.test).run()
        except KeyboardInterrupt:
            feed("autopilot stopped", "sys")
