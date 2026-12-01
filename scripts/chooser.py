"""LLM transition chooser (PLAN_transitions.md 2.4): taste, never timing.

The planner (plan.py) produces voice-safe, scored candidates. The model sees the top few described in
words (lyrics of the exit and entry lines, overlap/dip/stretch numbers, night context) and picks one with a
short reason for the booth feed. DeepSeek Flash first (~2 s), Claude Sonnet via `claude -p` as fallback,
the best score if both fail or answer something invalid.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import load_env_file  # noqa: E402
from plan import describe  # noqa: E402

# The host's own feedback, collected while listening (dated). Shared by both prompts; add new rules here.
HOUSE_RULES = [
    "Instant cuts feel like 'zero vibe': only acceptable when nothing smooth exists.",
    "Transitions that are too fast feel bad: prefer several seconds of real overlap / intro.",
    "The host LOVES songs' real intros: entering B from its very start (full intro plays) beats skipping "
    "into a later line. An intro is quieter by design: a dip under ~6 dB there is NOT an energy hole.",
    "Never cut or talk over a singer: every candidate you see is already vocal-safe.",
    "YouTube 'Most replayed' shows each song's best part: an entry that skips it is worse than one that plays it.",
    "Keep the vibe and era coherent: no 2000s retro in a club/peak block; big 2010s-2020s hits are fine.",
    "The next song must MATCH what is playing in feel and energy (2026-11-30: a club/hip-hop mashup followed by "
    "a slow Serbian ballad was 'so unmatching'). A similar bpm number is not enough: never go from a banger "
    "straight into a slow or emotional song. At a new block, pick the song that bridges both.",
    "Songs play roughly 2:30-3:30; a song ending at a natural break or outro beats an early exit.",
]

SYSTEM = (
    "You are an expert Bulgarian chalga / pop-folk party DJ deciding HOW to mix from the current song into the "
    "next one at a house party where everyone sings along. The next song is already chosen; each candidate is "
    "a different, already vocal-safe way to do the handover.\n"
    "House rules from the host (most important first):\n- " + "\n- ".join(HOUSE_RULES) + "\n"
    "Decide in this order: (1) avoid anything that feels instant or leaves a hole; (2) B from its start, or "
    "entering on a hook/chorus the crowd knows, beats a random verse line; (3) longer smooth overlap; "
    "(4) A leaves at a natural point (break/outro) near the target play time; (5) variety only as a tie-break. "
    "Candidate 1 is the planner's own top pick: keep it unless another is clearly better by these rules. "
    "Do not invent facts that are not in the data. Reply ONLY JSON: {\"choice\": <number>, \"reason\": "
    "\"<max 14 words, plain English musical reason for the DJ booth feed; never mention the planner or candidate numbers>\"}.")


def _cand(k: int, c: dict) -> dict:
    """One candidate as structured facts (prose hid the numbers; the model chased whatever it could parse)."""
    ex, en = c["exit"], c["entry"]
    mm = lambda x: f"{int(x) // 60}:{int(x) % 60:02d}"  # noqa: E731
    kind = {"intro_under_line": "B's intro slides in under A's last line, A's music fades",
            "drum_handover": "A's beat carries on ~2 bars, B's intro takes over (tempos differ, no beat-match)",
            "outro_intro": "long DJ blend: A's outro under B's intro, beat-matched",
            "phrase_cut": "hard cut on the bar"}.get(c["type"], c["type"])
    if en["kind"] == "start":
        b_in = f"from its very start (its whole intro plays)"
    else:
        b_in = f"on its {en['kind']} '{(en.get('text') or '')[:40]}' at {mm(en['at'])} (skips its first {en['at']:.0f}s)"
    return {"n": k + 1, "type": kind,
            "A_leaves": f"after '{(ex.get('text') or '')[:40]}' at {mm(ex['h'])} ({ex['kind']}, "
                        f"{ex['gap']:.0f}s without singing after); A played {mm(ex['play'])} in total",
            "B_enters": b_in + ("" if c.get("b_peak") is None else
                                (f"; SKIPS B's most-replayed part on YouTube ({mm(c['b_peak'])})" if c.get("skips_b_peak")
                                 else f"; plays B's most-replayed part on YouTube ({mm(c['b_peak'])})")),
            "overlap_s": round(c.get("pre", 0) + c.get("fade", 0), 1),
            "level_dip_db": c.get("dip_db"),
            "beatmatched": f"yes, {abs(c.get('tempo_b', 1) - 1) * 100:.1f}% stretch" if c.get("beatmatch") else "no"}


def _prompt(a: dict, b: dict, cands: list[dict], ctx: dict) -> str:
    return json.dumps({
        "night": ctx,
        "now_playing": f"{a.get('a')} - {a.get('t')} ({float(a.get('b') or 0):.0f} bpm, popularity {a.get('p')}/10)",
        "next_song": f"{b.get('a')} - {b.get('t')} ({float(b.get('b') or 0):.0f} bpm, popularity {b.get('p')}/10)",
        "candidates": [_cand(k, c) for k, c in enumerate(cands)],
    }, ensure_ascii=False)


def _parse(text: str, n: int) -> tuple[int, str] | None:
    try:
        s = text[text.index("{"):text.rindex("}") + 1]
        d = json.loads(s)
        k = int(d.get("choice"))
        if 1 <= k <= n:
            return k - 1, str(d.get("reason", ""))[:120]
    except Exception:  # noqa: BLE001
        return None
    return None


LAST_ERROR = {}


def ask_deepseek(prompt: str, n: int, timeout: float = 20.0, system: str | None = None) -> tuple[int, str] | None:
    """Low-effort thinking first, non-thinking as the fallback. eval_thinking.py (2026-11-29, 12 real
    shortlists x2, reference deepseek-v4-pro max): low agreed 71% / consistent 75% / median 4.7 s;
    off 50% / 67% / 0.8 s; high 54% / 58% / 6.2 s (max 27 s); max 67% / 67%. Reasoning counts against
    max_tokens, so thinking needs a big budget (a small one returned empty answers)."""
    load_env_file()
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        return None
    from openai import OpenAI
    c = OpenAI(api_key=key, base_url="https://api.deepseek.com", timeout=timeout, max_retries=0)
    msgs = [{"role": "system", "content": system or SYSTEM}, {"role": "user", "content": prompt}]
    for kw in ({"reasoning_effort": "low", "max_tokens": 3000},
               {"extra_body": {"thinking": {"type": "disabled"}}, "max_tokens": 200}):
        try:
            r = c.chat.completions.create(model="deepseek-flash", response_format={"type": "json_object"},
                                          temperature=0.5, messages=msgs, **kw)
            got = _parse(r.choices[0].message.content or "", n)
            if got:
                return got
            LAST_ERROR["deepseek"] = f"unparseable ({r.choices[0].finish_reason}): {(r.choices[0].message.content or '')[:80]!r}"
        except Exception as e:  # noqa: BLE001
            LAST_ERROR["deepseek"] = f"{type(e).__name__}: {str(e)[:120]}"
    return None


def ask_sonnet(prompt: str, n: int, timeout: float = 40.0) -> tuple[int, str] | None:
    exe = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude.exe")
    if not Path(exe).exists() and not shutil.which("claude"):
        return None
    try:
        p = subprocess.run([exe, "-p", "--model", "sonnet", SYSTEM + "\n\n" + prompt], capture_output=True, text=True,
                           encoding="utf-8", timeout=timeout)
        return _parse(p.stdout, n)
    except Exception:  # noqa: BLE001
        return None


CHOOSE_BUDGET = 25.0     # s for the whole LLM chain of one transition choice; then the planner's top pick


def choose(a: dict, b: dict, cands: list[dict], ctx: dict, top_n: int = 4) -> tuple[dict, str, str]:
    """-> (candidate, reason, source) ; source = deepseek | sonnet | score"""
    smooth = [c for c in cands if c["type"] != "phrase_cut"]
    if smooth:   # listener feedback: instant cuts = "zero vibe"; offer a cut only if clearly better
        cands = [c for c in cands if c["type"] != "phrase_cut" or c["score"] > smooth[0]["score"] + 1.0]
    top = cands[:top_n]
    if len(top) == 1:
        return top[0], "only safe option", "score"
    prompt = _prompt(a, b, top, ctx)
    t0 = time.time()
    # one budget for the whole chain (12-01 review, verified): on a hanging network it was 20 s (DeepSeek thinking)
    # + 20 s (non-thinking) + 40 s (claude CLI) = 80 s inside the planning thread, enough to run the song out
    deadline = t0 + CHOOSE_BUDGET
    for name, fn, share in (("deepseek", ask_deepseek, 0.5), ("sonnet", ask_sonnet, 1.0)):
        left = deadline - time.time()
        if left < 4:
            break
        r = fn(prompt, len(top), timeout=min(20.0 if name == "deepseek" else 40.0, left * share))
        if r:
            k, reason = r
            return top[k], reason, f"{name} {time.time() - t0:.1f}s"
    return top[0], "best score (LLM unavailable)", "score"


# ---------------------------------------------------------------- next-song choice (set order)
ORDER_SYSTEM = (
    "You are an expert Bulgarian chalga / pop-folk DJ playing a house party where everyone sings along. Pick "
    "the NEXT song from the shortlist. Every candidate already fits the tempo/energy plan of the current block.\n"
    "House rules from the host:\n- " + "\n- ".join(HOUSE_RULES) + "\n"
    "Choose by crowd feel, in this order: (1) it fits the block's vibe and era (club/peak = current 2010s-2020s "
    "hits and bangers; retro block = 1990s-2000s singalongs; kyuchek/table songs when the block says so); "
    "(2) a song the room knows: bigger hits first unless the flow clearly wants a fresher one, never two deep "
    "cuts in a row; (3) it connects to the last songs (same era or summer, duet partners, answer songs) without "
    "repeating the last 2 songs' artist or vibe; (4) female/male vocal variety. Candidate 1 is the planner's "
    "own top pick: keep it unless another is clearly better. If the night has a \"dj_brief\" (the host's live "
    "instructions from the booth, e.g. 'less Azis', 'more duets', 'host note: ...'), follow it: it outranks (2)-(4) "
    "and the keep-candidate-1 rule. Do not invent facts that are not in the data. "
    "Reply ONLY JSON: {\"choice\": <number>, \"reason\": \"<max 12 words, plain English musical reason for the DJ booth feed; never mention the planner or candidate numbers>\"}.")


def song_line(t: dict, f: dict, hook: str = "") -> str:
    style = {"C": "club pop-folk", "W": "warm pop-folk", "K": "kyuchek", "R": "retro 1990s-2000s", "L": "slow/emotional",
             "P": "foreign pop"}.get(t.get("m"), t.get("m") or "?")
    bits = [f"{t.get('a')} - {t.get('t')}", style, f"{float(t.get('b') or 0):.0f} bpm"]
    if t.get("y"):
        bits.append(str(t["y"]))
    if f.get("energy") is not None:
        bits.append(f"energy {f['energy']:.2f}")
    tn = {"S": "mega-anthem", "A": "anthem", "B": "proven hit", "C": "fresh hit", "R": "retro classic",
          "X": "Balkan import", "F": "deep cut", "-": "hit"}.get(t.get("tier") or "", "")
    v = t.get("views") or 0
    bits.append(f"popularity {t.get('p', '?')}/10" + (f" {tn}" if tn else "") + (f", {v / 1e6:.0f}M YouTube views" if v >= 1e6 else ""))
    if hook:
        bits.append(f'chorus: "{hook[:50]}"')
    return ", ".join(bits)


def choose_next(cands: list[dict], recent: list[dict], ctx: dict, feats, hook, sound=None) -> tuple[int, str, str]:
    """-> (index into cands, reason, source). DeepSeek only (Sonnet's ~10 s is fine too but not needed here).
    sound(t) -> '' or 'sounds close to / different from the song playing now' (autopilot.STYLE, audio fingerprint)."""
    if len(cands) == 1:
        return 0, "", "score"

    def line(t):
        s = song_line(t, feats(t), hook(t))
        w = sound(t) if sound else ""
        return f"{s}, {w}" if w else s
    prompt = json.dumps({
        "night": ctx,
        "last_songs_oldest_first": [song_line(t, feats(t)) for t in recent],
        "shortlist": [{"n": k + 1, "song": line(t)} for k, t in enumerate(cands)],
    }, ensure_ascii=False)
    t0 = time.time()
    r = ask_deepseek(prompt, len(cands), timeout=15.0, system=ORDER_SYSTEM)
    if r:
        return r[0], r[1], f"deepseek {time.time() - t0:.1f}s"
    return 0, "", "score"
