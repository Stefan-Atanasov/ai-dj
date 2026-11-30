"""Which DeepSeek Flash thinking level picks songs best? Records real shortlist prompts from the autopilot's
planner, then asks each level (off/low/high/max) twice per prompt and compares with the reference
(deepseek-v4-pro, max effort): agreement, consistency, latency, tokens.

  python eval_thinking.py --n 12
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import autopilot as ap  # noqa: E402
import chooser  # noqa: E402
from djcore import load_env_file, load_library  # noqa: E402


def record_prompts(n: int) -> list[tuple[str, int]]:
    prompts = []

    def fake(prompt, k, timeout=20.0, system=None):
        prompts.append((prompt, k))
        return None                       # fall back to the score pick: keeps the dry night going

    chooser.ask_deepseek = fake
    ap.USE_LLM = True
    lib = load_library()
    st = {"wave_i": 0, "wave_left": ap.BLOCKS[0][1]}
    p = ap.Planner(lib, st)
    cur = None
    for _ in range(n * 3):
        t, why = p.pick(cur, "auto", {"up_next": [], "soon": [], "cooldown": []})
        p.played(t, "auto")
        cur = t
        if len(prompts) >= n:
            break
    return prompts


def ask(client, model: str, level: str, prompt: str, k: int) -> tuple[int | None, float, int]:
    kw = {"extra_body": {"thinking": {"type": "disabled"}}, "max_tokens": 300} if level == "off" else \
        {"reasoning_effort": level, "max_tokens": 6000}
    t0 = time.time()
    try:
        r = client.chat.completions.create(model=model, response_format={"type": "json_object"}, temperature=0.5,
                                           messages=[{"role": "system", "content": chooser.ORDER_SYSTEM},
                                                     {"role": "user", "content": prompt}], timeout=120, **kw)
        got = chooser._parse(r.choices[0].message.content or "", k)
        return (got[0] if got else None), time.time() - t0, r.usage.total_tokens
    except Exception as e:  # noqa: BLE001
        print("   error", level, str(e)[:100])
        return None, time.time() - t0, 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = argparse.ArgumentParser()
    a.add_argument("--n", type=int, default=12)
    args = a.parse_args()
    load_env_file()
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com", max_retries=0)
    prompts = record_prompts(args.n)
    print(f"{len(prompts)} real shortlist prompts ({statistics.mean(k for _, k in prompts):.1f} candidates on average)")
    save = {"prompts": [{"prompt": pr, "k": k} for pr, k in prompts], "answers": {}}
    ref = []
    for pr, k in prompts:
        c, dt, tok = ask(client, "deepseek-v4-pro", "max", pr, k)
        ref.append(c)
    save["answers"]["v4-pro-max"] = [[c] for c in ref]
    print(f"reference (v4-pro max) answered {sum(c is not None for c in ref)}/{len(ref)}")
    rows = []
    for level in ("off", "low", "high", "max"):
        agree = same = valid = 0
        lat, toks = [], []
        save["answers"][level] = []
        for (pr, k), rc in zip(prompts, ref):
            c1, d1, t1 = ask(client, "deepseek-flash", level, pr, k)
            c2, d2, t2 = ask(client, "deepseek-flash", level, pr, k)
            save["answers"][level].append([c1, c2])
            valid += (c1 is not None) + (c2 is not None)
            same += c1 is not None and c1 == c2
            agree += (c1 is not None and c1 == rc) + (c2 is not None and c2 == rc)
            lat += [d1, d2]
            toks += [t1, t2]
        n = len(prompts)
        rows.append((level, agree / (2 * n), same / n, valid / (2 * n), statistics.median(lat), max(lat), statistics.mean(toks)))
        print(f"{level:5s} agree-with-pro {agree / (2 * n):4.0%}  consistent {same / n:4.0%}  valid {valid / (2 * n):4.0%}  "
              f"latency median {statistics.median(lat):4.1f}s max {max(lat):4.1f}s  tokens {statistics.mean(toks):5.0f}", flush=True)
    Path(r"C:\AI-DJ\data\eval_thinking.json").write_text(json.dumps(rows), encoding="utf-8")
    Path(r"C:\AI-DJ\data\eval_thinking_runs.json").write_text(json.dumps(save, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
