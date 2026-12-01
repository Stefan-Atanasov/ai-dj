"""DJ brief: the host's standing instructions for the next songs (2026-11-30, user: "go").

Two sources write it:
  * the booth's "Tell the DJ" chat (server.py /api/booth/chat -> chat()): DeepSeek turns a sentence into
    actions - queue songs, ban / avoid / prefer an artist, style or era for a while, change the mood for a
    while, a free-text note - and they are executed here;
  * the booth's "✕ Not this one" (player.skip_next -> learn_from_veto()): a veto may teach something broader
    ("less Azis for a while"). One veto is weak evidence: at most a short soft rule. The same lead artist
    vetoed twice tonight = banned tonight (deterministic, no LLM needed).

data/dj_brief.json  {"rules": [...], "vetoes": [...], "chat": [...]}
  rule: {"id", "kind": ban|avoid|prefer|mood|note, "field": artist|song|style|era|None, "value", "until_ts",
         "text" (short, for the booth), "src": chat|veto, "ts", "prev" (mood rules: the mood to go back to)}
Expired rules are ignored on read and dropped by tick() (the player calls it every second; an expired mood
rule switches the mood back if nobody changed it meanwhile).

Who obeys it: autopilot.Planner.pick (AI picks only - requests and the DJ's up_next are never filtered):
bans filter the pool, avoid/prefer nudge the ranking (-4 / +3), and brief_lines() go to DeepSeek's next-song
prompt as "dj_brief". player.forecaster refills the AI queue when this file changes.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import (_BG, _LAT, CONTROL, DATA, DEFAULT_CONTROL, feed, load_env_file, read_json,  # noqa: E402
                    update_json)

BRIEF = DATA / "dj_brief.json"
DEFAULT = {"rules": [], "vetoes": [], "chat": []}
STYLES = {"C": "club pop-folk (2010s-2020s bangers)", "W": "warm mid-tempo pop-folk", "K": "kyuchek",
          "R": "retro 1990s-2000s singalongs", "L": "slow / emotional", "P": "foreign pop",
          "F": "Serbian / Balkan / Greek songs"}
ERAS = ("1980s", "1990s", "2000s", "2010s", "2020s")
MOODS = {"auto": "Auto Wave (the planned night)", "W": "Warmup", "C": "Modern Club", "R": "Retro 2000s",
         "K": "Heavy Kyuchek", "L": "Late Night (slow, emotional)", "P": "WhiteGirl Pop (foreign pop)"}
TONIGHT_MIN = 8 * 60
NUDGE = {"prefer": 3.0, "avoid": -4.0}


# ---------------------------------------------------------------- names (same spelling rules as server.search_lib)
def _toks(x: str) -> list[str]:
    x = unicodedata.normalize("NFKC", x or "").lower().translate(_LAT)
    x = "".join(_BG.get(c, c) for c in x)
    return [t for t in re.split(r"[^a-z0-9]+", x) if t]


def _loose(t: str) -> str:
    t = t.replace("4", "ch").replace("6", "sht").replace("w", "v").replace("ya", "q").replace("ia", "q")
    t = t.replace("zh", "j").replace("u", "a").replace("y", "i").replace("j", "i").replace("tz", "ts")
    t = re.sub(r"c(?=[eiv])", "ts", t)
    t = re.sub(r"c(?!h)", "k", t)
    return re.sub(r"(.)\1+", r"\1", t)


def name_toks(s: str) -> list[str]:
    return [_loose(t) for t in _toks(s)]


def artists(t: dict) -> list[list[str]]:
    """'Desi Slava, Azis' -> [['desi','slava'], ['azis']] (loose spelling: Азис = Azis)."""
    a = re.sub(r"\(.*?\)", " ", t.get("a") or "")
    parts = re.split(r",|&|\bfeat\.?|\bft\.?|\bx\b|\bи\b|\band\b", a, flags=re.I)
    return [p for p in (name_toks(x) for x in parts) if p]


def artist_match(t: dict, name: str) -> bool:
    want = name_toks(name)
    return bool(want) and any(all(w in art for w in want) for art in artists(t))


def library_spelling(t: dict, name: str) -> str:
    """The artist's name as song t credits it, if it is exactly that name (any script/spelling), else `name`."""
    want = name_toks(name)
    parts = [p.strip() for p in re.split(r",|&|\bfeat\.?|\bft\.?", t.get("a") or "", flags=re.I) if p.strip()]
    return next((p for p in parts if name_toks(p) == want), name)


def lead_key(t: dict) -> str:
    a = artists(t)
    return " ".join(a[0]) if a else ""


def song_match(t: dict, value: str) -> bool:
    want = name_toks(value)
    have = name_toks(f"{t.get('a', '')} {t.get('t', '')}")
    return bool(want) and all(w in have for w in want)


def style_match(t: dict, code: str) -> bool:
    code = (code or "").upper()[:1]
    if code == "F":
        return bool(t.get("foreign"))
    if code == "K":
        return t.get("m") == "K" or t.get("v") == "k"
    if code == "R":
        return t.get("m") == "R" or t.get("tier") == "R"
    return t.get("m") == code


def matches(t: dict, r: dict) -> bool:
    f, v = r.get("field"), str(r.get("value") or "")
    if f == "artist":
        return artist_match(t, v)
    if f == "song":
        return song_match(t, v)
    if f == "style":
        return style_match(t, v)
    if f == "era":
        return (t.get("y") or "") == v
    return False


# ---------------------------------------------------------------- store
def load() -> dict:
    d = read_json(BRIEF, None) or {}
    return {k: list(d.get(k) or []) for k in DEFAULT}


def active(now: float | None = None) -> list[dict]:
    now = now or time.time()
    return [r for r in load()["rules"] if float(r.get("until_ts") or 0) > now]


def mtime() -> float:
    try:
        return BRIEF.stat().st_mtime
    except OSError:
        return 0.0


def left_min(r: dict, now: float | None = None) -> int:
    return max(0, int(round((float(r.get("until_ts") or 0) - (now or time.time())) / 60)))


def describe(r: dict) -> str:
    """Short human text, e.g. 'no Azis (tonight)', 'less slow / emotional (18 min)'."""
    left = left_min(r)
    dur = "tonight" if left > 180 else f"{left} min"
    v = r.get("value")
    what = {"style": STYLES.get(str(v).upper()[:1], v), "era": f"{v} songs"}.get(r.get("field"), v)
    k = r.get("kind")
    if k == "mood":
        return f"mood {MOODS.get(v, v)} ({dur}, then {MOODS.get(r.get('prev') or 'auto', 'Auto Wave')})"
    if k == "note":
        return f"note: {r.get('text') or v} ({dur})"
    word = {"ban": "no", "avoid": "less", "prefer": "more"}.get(k, k)
    return f"{word} {what} ({dur})"


def add_rule(kind: str, field: str | None, value, minutes: float, text: str = "", src: str = "chat",
             prev: str | None = None) -> dict:
    """Add (or replace: same kind+field+value, or any older mood rule for a mood rule) an expiring rule."""
    now = time.time()
    r = {"id": secrets.token_hex(3), "kind": kind, "field": field, "value": value,
         "until_ts": now + max(1.0, float(minutes)) * 60, "text": text[:80], "src": src, "ts": now}
    if prev is not None:
        r["prev"] = prev

    def fn(d):
        rules = [x for x in d.get("rules", []) if float(x.get("until_ts") or 0) > now]
        same = lambda x: (x.get("kind") == "mood" if kind == "mood" else  # noqa: E731
                          (x.get("field"), _norm(x.get("value"))) == (field, _norm(value)) and x.get("kind") in
                          ("ban", "avoid", "prefer"))
        old = [x for x in rules if same(x)]
        if kind == "mood" and old and prev is not None:
            r["prev"] = old[0].get("prev", prev)        # back to the mood before the FIRST timed change
        d["rules"] = [x for x in rules if not same(x)] + [r]
    update_json(BRIEF, DEFAULT, fn)
    return r


def _norm(v) -> str:
    return " ".join(name_toks(str(v or "")))


def clear(rule_id: str = "all") -> list[dict]:
    """Remove rules (id or 'all'); a removed mood rule puts the mood back. -> removed rules."""
    gone: list[dict] = []

    def fn(d):
        keep = []
        for x in d.get("rules", []):
            (gone if rule_id in ("all", x.get("id")) else keep).append(x)
        d["rules"] = keep
        now = time.time()                  # removed by the DJ: ✕ learning must not bring it back tonight
        d["cleared"] = [c for c in d.get("cleared", []) if now - float(c.get("ts") or 0) < TONIGHT_MIN * 60] + [
            {"field": x.get("field"), "value": x.get("value"), "ts": now}
            for x in gone if x.get("kind") in ("avoid", "ban") and x.get("field")]
    update_json(BRIEF, DEFAULT, fn)
    for x in gone:
        if x.get("kind") == "mood":
            _restore_mood(x)
    return gone


def drop_mood_rules():
    """The DJ picked a mood by hand: a timed mood change from the chat no longer applies (no switch back)."""
    d = read_json(BRIEF, None)
    if d and any(x.get("kind") == "mood" for x in d.get("rules", [])):
        update_json(BRIEF, DEFAULT, lambda dd: dd.update(rules=[x for x in dd.get("rules", []) if x.get("kind") != "mood"]))


def _restore_mood(r: dict):
    back = r.get("prev") or "auto"
    def fn(c):
        if c.get("mood") == r.get("value"):           # the DJ didn't change it meanwhile
            c["mood"] = back
    update_json(CONTROL, DEFAULT_CONTROL, fn)


def tick() -> bool:
    """Drop expired rules (mood rules switch the mood back). Cheap when nothing expired. -> changed?"""
    now = time.time()
    d = read_json(BRIEF, None)
    if not d or not any(float(r.get("until_ts") or 0) <= now for r in d.get("rules", [])):
        return False
    gone: list[dict] = []

    def fn(dd):
        keep = []
        for x in dd.get("rules", []):
            (keep if float(x.get("until_ts") or 0) > now else gone).append(x)
        dd["rules"] = keep
    update_json(BRIEF, DEFAULT, fn)
    for x in gone:
        if x.get("kind") == "mood":
            _restore_mood(x)
            feed(f"⏱ {MOODS.get(x.get('value'), x.get('value'))} time is over - back to "
                 f"{MOODS.get(x.get('prev') or 'auto', 'Auto Wave')}", "dj")
    return bool(gone)


# ---------------------------------------------------------------- what the planner uses
def banned(t: dict, rules: list[dict] | None = None) -> bool:
    rules = active() if rules is None else rules
    return any(r.get("kind") == "ban" and matches(t, r) for r in rules)


def foreign_ok(rules: list[dict] | None = None) -> bool:
    """Foreign (Serbian / Balkan / Greek) songs are AI picks only while the host asked for them: a "prefer"
    rule for style F (booth chat). Requests and the DJ's own queue always play."""
    rules = active() if rules is None else rules
    return any(r.get("kind") == "prefer" and r.get("field") == "style"
               and str(r.get("value") or "").upper().startswith("F") for r in rules)


def nudge(t: dict, rules: list[dict]) -> float:
    return sum(NUDGE.get(r.get("kind"), 0.0) for r in rules if r.get("kind") in NUDGE and matches(t, r))


def brief_lines(rules: list[dict] | None = None) -> list[str]:
    """For DeepSeek's next-song prompt: the host's live instructions."""
    rules = active() if rules is None else rules
    out = []
    for r in rules:
        if r.get("kind") == "mood":
            continue                                    # the mood itself already shapes the block
        out.append(describe(r) if r.get("kind") != "note" else f"host note: {r.get('text') or r.get('value')}")
    return out[:8]


# ---------------------------------------------------------------- DeepSeek (same client + settings as chooser.py)
LAST_ERROR: dict = {}


def ask_json(system: str, prompt: str, timeout: float = 20.0) -> dict | None:
    """Low-effort thinking first, non-thinking fallback (chooser.ask_deepseek settings). -> parsed JSON or None."""
    load_env_file()
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        LAST_ERROR["deepseek"] = "no DEEPSEEK_API_KEY"
        return None
    from openai import OpenAI
    c = OpenAI(api_key=key, base_url="https://api.deepseek.com", timeout=timeout, max_retries=0)
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    for kw in ({"reasoning_effort": "low", "max_tokens": 3000},
               {"extra_body": {"thinking": {"type": "disabled"}}, "max_tokens": 600}):
        try:
            r = c.chat.completions.create(model="deepseek-flash", response_format={"type": "json_object"},
                                          temperature=0.3, messages=msgs, **kw)
            text = r.choices[0].message.content or ""
            return json.loads(text[text.index("{"):text.rindex("}") + 1])
        except Exception as e:  # noqa: BLE001
            LAST_ERROR["deepseek"] = f"{type(e).__name__}: {str(e)[:120]}"
    return None


# ---------------------------------------------------------------- ✕ learning
VETO_SYSTEM = (
    "You help an AI DJ at a Bulgarian chalga / pop-folk house party learn from the host. The host just pressed "
    "'Not this one' on the song that was about to play. Decide whether this veto says something broader about "
    "what the host wants for a while, or nothing. Be conservative: ONE veto is weak evidence - most of the time "
    "the answer is nothing (the song itself, a repeat feel, the wrong moment) or a SHORT soft rule (avoid, 15-30 "
    "min). Only when earlier vetoes tonight share the same artist, style or era is a stronger or longer rule "
    "justified. Styles: " + "; ".join(f"{k} = {v}" for k, v in STYLES.items()) + ". Eras: " + ", ".join(ERAS) + ".\n"
    "Reply ONLY JSON: {\"rule\": null} or {\"rule\": {\"kind\": \"avoid\"|\"ban\", \"field\": \"artist\"|\"style\"|"
    "\"era\", \"value\": \"<artist name exactly as given / style letter / era>\", \"minutes\": <number>, "
    "\"text\": \"<max 8 words for the DJ booth, e.g. 'less Azis for a while'>\"}}.")


def _veto_line(t: dict) -> str:
    return (f"{t.get('a')} - {t.get('t')} | style {STYLES.get(t.get('m'), t.get('m'))}"
            f"{' (kyuchek feel)' if t.get('v') == 'k' else ''} | era {t.get('y') or '?'} | "
            f"{float(t.get('b') or 0):.0f} bpm | popularity {t.get('p', '?')}/10")


def _veto_blocked(field: str, value, ctx: dict | None) -> str:
    """Why a learned rule must not be added ('' = fine): the DJ removed the same rule tonight, or it's a style
    rule against the mood the DJ picked."""
    now, val = time.time(), str(value or "").strip().lower()
    for c in (read_json(BRIEF, None) or {}).get("cleared", []):
        if (c.get("field") == field and str(c.get("value") or "").strip().lower() == val
                and now - float(c.get("ts") or 0) < TONIGHT_MIN * 60):
            return "the DJ removed that rule tonight"
    if field in ("style", "era"):
        # the mood at the veto AND now (11-30: a veto at 21:10:49, mood K at 21:10:53 -> "less kyuchek" learned),
        # plus the Auto block's own style (a ✕ in "Kyuchek table" is about that song, not kyuchek)
        moods = {str((ctx or {}).get("mood") or ""), str((read_json(CONTROL, DEFAULT_CONTROL) or {}).get("mood") or "")}
        blk = str((ctx or {}).get("block") or "").lower()
        moods |= {"K"} if "kyuchek" in blk else {"R"} if "retro" in blk else {"L"} if blk == "close" else set()
        if field == "style" and val[:1].upper() in {m_[:1].upper() for m_ in moods if m_ and m_ != "auto"}:
            return "it's the mood / block the DJ is playing"
        if field == "era" and ("R" in moods) and any(x in val for x in ("199", "200", "retro")):
            return "retro is the mood the DJ picked"
    return ""


def drop_style_rules_for(mood: str):
    """The DJ picked this mood: avoid/ban rules against its style go (else the pool empties and it plays anything)."""
    code = (mood or "")[:1].upper()
    if not code or mood == "auto":
        return
    def fn(d):
        d["rules"] = [r for r in d.get("rules", []) if not (r.get("kind") in ("avoid", "ban") and r.get("field") == "style"
                                                         and str(r.get("value") or "")[:1].upper() == code)]
    update_json(BRIEF, DEFAULT, fn)


def learn_from_veto(t: dict, ctx: dict | None = None, use_llm: bool = True) -> dict | None:
    """Record the veto; maybe add a rule. Runs in a daemon thread (never blocks the skip). -> the rule or None."""
    try:
        now = time.time()
        v = {"i": t.get("i"), "a": t.get("a"), "t": t.get("t"), "m": t.get("m"), "y": t.get("y"),
             "lead": lead_key(t), "ts": now}
        prior = [x for x in load()["vetoes"] if now - float(x.get("ts") or 0) < TONIGHT_MIN * 60]

        def rec(d):
            d["vetoes"] = (list(d.get("vetoes") or []) + [v])[-40:]
        update_json(BRIEF, DEFAULT, rec)
        # the lead artist as artists() splits it (12-01 review, verified: split(",") kept 'Azis & Galena' whole,
        # and that rule matched no song, since artist_match wants every word inside ONE credited artist)
        parts = re.split(r",|&|\bfeat\.?|\bft\.?|\bx\b|\bи\b|\band\b", re.sub(r"\(.*?\)", " ", t.get("a") or ""),
                         flags=re.I)
        name = next((p.strip() for p in parts if name_toks(p)), (t.get("a") or "").strip())
        # deterministic floor: the same lead artist vetoed twice tonight -> no more of them tonight
        if v["lead"] and any(x.get("lead") == v["lead"] for x in prior) and not _veto_blocked("artist", name, ctx):
            r = add_rule("ban", "artist", name, TONIGHT_MIN, f"no more {name} tonight", "veto")
            feed(f"✕ learned: no more {name} tonight (2nd veto)", "dj")
            return r
        if not use_llm:
            return None
        recent = [x for x in prior if now - float(x.get("ts") or 0) < 3 * 3600][-6:]
        prompt = json.dumps({
            "vetoed_now": _veto_line(t),
            "earlier_vetoes_tonight": [f"{x.get('a')} - {x.get('t')} | style {STYLES.get(x.get('m'), x.get('m'))} | "
                                       f"era {x.get('y') or '?'} | {int((now - float(x['ts'])) / 60)} min ago"
                                       for x in recent],
            "night": ctx or {},
            "active_rules": [describe(r) for r in active(now)],
        }, ensure_ascii=False)
        d = ask_json(VETO_SYSTEM, prompt, timeout=20.0)
        rule = (d or {}).get("rule")
        if not isinstance(rule, dict):
            return None
        field, value = rule.get("field"), str(rule.get("value") or "").strip()
        probe = {"field": field, "value": value}
        if field not in ("artist", "style", "era") or not value or not matches(t, probe):
            return None                                    # a rule must describe the vetoed song itself
        if field == "artist":
            value = library_spelling(t, value)
        n_prior = sum(1 for x in recent if matches(x, {"field": field, "value": value}))
        why_not = _veto_blocked(field, value, ctx)
        if not why_not and field == "style" and n_prior == 0:
            why_not = "one ✕ is about that song, not the whole style"
        if why_not:
            print(f"  veto: not learning {field}={value} ({why_not})", flush=True)
            return None
        kind = rule.get("kind") if rule.get("kind") in ("avoid", "ban") else "avoid"
        minutes = float(rule.get("minutes") or 20)
        if n_prior == 0:                                   # first time: weak evidence -> short and soft
            kind, minutes = "avoid", min(max(minutes, 10), 30)
        else:
            minutes = min(max(minutes, 20), TONIGHT_MIN if field == "artist" else 60)
        text = str(rule.get("text") or "")[:60] or describe({"kind": kind, "field": field, "value": value,
                                                               "until_ts": now + minutes * 60})
        r = add_rule(kind, field, value, minutes, text, "veto")
        feed(f"✕ learned: {text} ({int(minutes)} min)", "dj")
        return r
    except Exception as e:  # noqa: BLE001
        print(f"! learn_from_veto: {type(e).__name__}: {e}", flush=True)
        return None


# ---------------------------------------------------------------- "Tell the DJ" chat
CHAT_SYSTEM = (
    "You are the assistant of an AI DJ at a Bulgarian chalga / pop-folk house party. The host (the DJ) types a "
    "short instruction, in English, Bulgarian or Bulgarian written in Latin letters (e.g. 'pusni neshto na "
    "Preslava', 'bez Azis', 'po-spokoino'). Turn it into actions. Actions:\n"
    "- {\"do\":\"queue\",\"artist\":\"<name>\",\"title\":\"<song title or empty>\",\"count\":1-3,\"when\":\"next\"|\"soon\"}"
    " - play specific songs ('play some Preslava soon' = artist only, count 1-2, when soon; 'play X next' = next).\n"
    "- {\"do\":\"ban\"|\"avoid\"|\"prefer\",\"field\":\"artist\"|\"song\"|\"style\"|\"era\",\"value\":\"...\","
    "\"minutes\":N} - ban = never for that time; avoid = less; prefer = more of it (within the current style block). "
    "'for a while' = 45, 'tonight' = 480, no time given = 60.\n"
    "Foreign songs (Serbian, Balkan, Greek, style F) are OFF by default: the AI only plays Bulgarian songs. "
    "'play some Serbian', 'malko srabsko', 'Balkan songs for 20 min' = prefer style F for that time (default "
    "30); 'no more Serbian' = clear that rule. A specific foreign song or artist the host names = queue it.\n"
    "- {\"do\":\"mood\",\"value\":\"auto|W|C|R|K|L|P\",\"minutes\":N} - switch the whole style of the night "
    "(N = 0 means until changed; 'for 20 min' = 20, then it goes back by itself). Use this for 'more retro "
    "for 20 min', 'calm it down' (W, or L for slow/emotional), 'party time' (C), 'kyuchek time' (K); "
    "'back to normal' = auto with 0.\n"
    "- {\"do\":\"clear\",\"id\":\"<rule id from active_rules>\"|\"all\"} - remove earlier instructions.\n"
    "- {\"do\":\"note\",\"text\":\"<short note for the song picker>\",\"minutes\":N} - anything else the song "
    "picker should keep in mind (a birthday, 'more duets', 'songs everyone knows').\n"
    "Moods: " + "; ".join(f"{k} = {v}" for k, v in MOODS.items()) + ". Styles: " +
    "; ".join(f"{k} = {v}" for k, v in STYLES.items()) + ". Eras: " + ", ".join(ERAS) + ".\n"
    "Artist names: write them as the host means them (Latin or Cyrillic both fine). Use as few actions as needed. "
    "If the message is a question or unclear, no actions and a short answer.\n"
    "Reply ONLY JSON: {\"actions\": [...], \"reply\": \"<one short line in the SAME language and script as the host's message: English in -> English out, Bulgarian (Cyrillic or Latin letters) in -> the same>\"}.")


def chat_context(state: dict, control: dict, lib: dict) -> dict:
    d1 = ((state.get("decks") or {}).get("1") or {})
    hist = [lib[i] for i in (state.get("history") or [])[-8:] if i in lib]
    rules = active()
    return {
        "time": time.strftime("%H:%M"),
        "now_playing": d1.get("title"),
        "next": (state.get("next") or {}).get("title"),
        "block": state.get("block"),
        "mood": MOODS.get(control.get("mood") or "auto"),
        "last_songs": [f"{t.get('a')} - {t.get('t')}" for t in hist],
        "active_rules": [{"id": r["id"], "rule": describe(r)} for r in rules],
        "recent_chat": [f"host: {x.get('q')} / you: {x.get('a')}" for x in load()["chat"][-4:]],
    }
