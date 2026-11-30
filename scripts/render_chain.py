"""Render a test chain of voice-aware transitions between analysed top hits (plan.py candidates,
chooser.choose picks the transition, render_mix.render_plan renders it from the stems).

  python render_chain.py --n 8 --min-p 9 --tag t1 [--start ID] [--no-llm]

Writes data/renders/<tag> NN A - B [type].wav/.mp3 and <tag> chain.txt (what each transition does).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import chooser  # noqa: E402
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library, song_key  # noqa: E402

DATA = Path(r"C:\AI-DJ\data")
OUT = DATA / "renders"
TARGET = 165.0          # seconds of each song before it hands over (club-ish 2:45)


def ready(t: dict) -> bool:
    sd = DATA / "stems" / str(t["i"])
    return (DATA / "analysis" / f"{t['i']}.json").exists() and sd.exists() and any(sd.glob("vocals.*"))


def best_smooth(cs: list[dict]) -> float:
    smooth = [c["score"] for c in cs if c["type"] != "phrase_cut"]
    return max(smooth) if smooth else (max(c["score"] for c in cs) - 2.0 if cs else -99.0)


def short(t: dict) -> str:
    return f"{t.get('a', '')} - {t.get('t', '')}"[:60]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--min-p", type=float, default=9)
    ap.add_argument("--tag", default="t1")
    ap.add_argument("--start", type=int)
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()

    lib = [t for t in load_library() if t.get("b") and float(t.get("p") or 0) >= args.min_p and ready(t)
           and t.get("m") != "P"]          # WhiteGirl pop is its own mood, never mixed into chalga
    by_id = {t["i"]: t for t in lib}
    print(f"{len(lib)} analysed songs with popularity >= {args.min_p}", flush=True)
    cur = by_id.get(args.start) or max(lib, key=lambda t: float(t.get("p") or 0))
    used, start, last_types, report = {song_key(cur)}, 0.0, [], []
    for k in range(1, args.n + 1):
        options = []
        for b in lib:
            if song_key(b) in used:       # same song under a Latin and a Cyrillic title
                continue
            cs = plan.candidates(cur, b, start, TARGET, last_types)
            if cs:
                options.append((best_smooth(cs), b, cs))
        if not options:
            print("no more safe transitions", flush=True)
            break
        options.sort(key=lambda x: -x[0])
        _, b, cs = options[0]
        if args.no_llm:
            c, why, src = cs[0], "", "score"
        else:
            c, why, src = chooser.choose(cur, b, cs, {"tag": "test chain of top hits", "position": k})
        t0 = time.time()
        y, info = rm.render_plan(cur, b, c)
        name = f"{args.tag} {k:02d} {cur.get('t', '')[:22]} - {b.get('t', '')[:22]} [{c['type']}]"
        name = "".join(ch for ch in name if ch not in '<>:"/\\|?*')
        wav = OUT / f"{name}.wav"
        rm.write(wav, y)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "192k", str(wav.with_suffix(".mp3"))])
        line = (f"{k}. {short(cur)} ({float(cur['b']):.0f}) -> {short(b)} ({float(b['b']):.0f}): {c['type']} "
                f"[{src}] {why}\n     {plan.describe(c)}  (rendered in {time.time() - t0:.0f}s)")
        print(line, flush=True)
        report.append(line)
        last_types.append(c["type"])
        used.add(song_key(b))
        start = float(c["entry"]["at"])
        cur = b
    (OUT / f"{args.tag} chain.txt").write_text("\n".join(report), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
