"""Check each song's year / style / language / mood on the web with DeepSeek's built-in web search (host 11-30).
Searches are free since 2026-11-18, only tokens are billed (https://api-docs.deepseek.com/guides/web_tools).

-> data/web_tags.json {id: {...answer, sources, tokens}}. A PROPOSAL only: nothing live reads this file, and
library.json / tiers.json are not touched. Compare with --report before applying anything.
Only artist + title are sent. Resumable: songs already in the file are skipped.

  python web_tags.py --ids 12 34          # some songs
  python web_tags.py --limit 50 --workers 4
  python web_tags.py --report             # differences to the current tags, no API calls
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_env_file, load_library, read_json, update_json  # noqa: E402

OUT = DATA / "web_tags.json"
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


def era(y) -> str:
    return f"{int(y) // 10 * 10}s" if y else ""


def ask(t: dict) -> dict:
    from openai import OpenAI
    c = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com", timeout=180, max_retries=1)
    t0 = time.time()
    r = c.chat.completions.create(      # response_format=json_object is refused together with the web tools
        model="deepseek-flash", max_tokens=2000, tools=[{"type": "deepseek_web_search"}],
        extra_body={"thinking": {"type": "disabled"}},
        messages=[{"role": "system", "content": SYSTEM},
                  {"role": "user", "content": f"Artist: {t.get('a')}\nTitle: {t.get('t')}"}])
    d = r.model_dump()
    msg, u = d["choices"][0]["message"], d.get("usage") or {}
    text = msg.get("content") or ""
    out = json.loads(text[text.rindex("{"):text.rindex("}") + 1])
    urls = []
    for step in msg.get("server_tool_calls") or []:
        for call in step.get("calls") or []:
            urls += [x.get("url") for x in call.get("sources") or [] if x.get("url")]
    out.update(searches=(u.get("server_tool_use") or {}).get("tool_search", 0), sources=list(dict.fromkeys(urls))[:5],
               tok_in=u.get("prompt_tokens", 0), tok_hit=u.get("prompt_cache_hit_tokens", 0) or 0,
               tok_out=u.get("completion_tokens", 0), secs=round(time.time() - t0, 1), ts=int(time.time()))
    return out


def report():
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


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*", type=int)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    if args.report:
        report()
        return 0
    if not args.ids and not args.limit:
        sys.exit("pass --ids or --limit (each song costs tokens)")
    load_env_file()
    have = read_json(OUT, {}) or {}
    todo = [t for t in load_library() if str(t["i"]) not in have and (not args.ids or t["i"] in args.ids)]
    todo = todo[:args.limit] if args.limit else todo
    print(f"{len(todo)} songs to check", flush=True)
    tot, fails, t0 = [0, 0, 0], 0, time.time()
    with cf.ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(ask, t): t for t in todo}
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
            update_json(OUT, {}, lambda d, k=str(t["i"]), w=w: d.__setitem__(k, w))
            tot = [tot[0] + w["tok_in"] - w["tok_hit"], tot[1] + w["tok_hit"], tot[2] + w["tok_out"]]
            if n % 50 == 0:
                print(f"  {n}/{len(todo)} ({time.time() - t0:.0f}s, {fails} failed)", flush=True)
    off = (tot[0] * 0.15 + tot[1] * 0.003 + tot[2] * 0.6) / 1e6      # off-peak $ per token (peak = 2x)
    print(f"done in {time.time() - t0:.0f}s, {fails} failed | tokens in {tot[0]} + cached {tot[1]}, out {tot[2]} "
          f"| about ${off:.4f} off-peak, ${2 * off:.4f} peak", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
