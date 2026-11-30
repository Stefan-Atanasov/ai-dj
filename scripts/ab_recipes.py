"""Listening set for the transition recipes (render_mix.RECIPES_*): the planner's own pick for random top-song
pairs, rendered once per recipe that fits, each passed through the player's check(), trimmed to the handover.

  python ab_recipes.py [--n 5] [--min-p 8] [--seed 3]

Writes data/renders/rx NN A - B.mp3 (the recipes back to back, 1.5 s silence between, order in rx.txt with
start times) and rx.txt. Idle CPU priority: safe next to the playing party.
"""
from __future__ import annotations

import argparse
import ctypes
import random
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library, song_key  # noqa: E402
from player import check  # noqa: E402
from render_chain import TARGET, ready, short  # noqa: E402

SR = rm.SR


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--min-p", type=float, default=8)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--drum", action="store_true", help="drum handovers (unmatched tempos) instead of blends")
    args = ap.parse_args()
    lib = [t for t in load_library() if t.get("b") and float(t.get("p") or 0) >= args.min_p and ready(t)
           and t.get("m") != "P"]
    rnd = random.Random(args.seed)
    gap = np.zeros((int(1.5 * SR), 2), np.float32)
    lines, used, k, tries = [], set(), 0, 0
    while k < args.n and tries < 800:
        tries += 1
        a, b = rnd.choice(lib), rnd.choice(lib)
        if song_key(a) == song_key(b) or {song_key(a), song_key(b)} & used:
            continue
        cs = plan.candidates(a, b, 0.0, TARGET, [])
        bar = 4 * 60.0 / float(a["b"])
        want = ("drum_handover",) if args.drum else ("intro_under_line", "outro_intro")
        c = next((c for c in cs[:3] if c["type"] in want and len(rm.recipes_for(c, bar)) >= (2 if args.drum else 4)), None)
        if c is None:
            continue
        k += 1
        used |= {song_key(a), song_key(b)}
        parts, t, desc = [], 0.0, []
        for recipe in rm.recipes_for(c, bar):
            y, info = rm.render_plan(a, b, dict(c, recipe=recipe))
            ok, msg = check(y, info, c)
            h = float(info["transition_at"]) + float(info["pre"])
            s0 = max(0.0, float(info["transition_at"]) - 6)
            s1 = min(len(y) / SR, h + float(info["fade"]) + 10)
            seg = y[int(s0 * SR):int(s1 * SR)]
            desc.append(f"     {int(t) // 60}:{int(t) % 60:02d}  {recipe:12s} {'ok ' if ok else 'REJECTED '}{msg}")
            parts += [seg, gap]
            t += len(seg) / SR + 1.5
        name = f"rx {k:02d} {a.get('t', '')[:20]} - {b.get('t', '')[:20]}"
        name = "".join(ch for ch in name if ch not in '<>:"/\\|?*')
        wav = rm.OUT / f"{name}.wav"
        rm.write(wav, np.concatenate(parts))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "256k", str(wav.with_suffix(".mp3"))])
        wav.unlink()
        line = (f"{k}. {short(a)} -> {short(b)} [{c['type']}, B under A {float(c['pre']):.0f}s, A out over "
                f"{float(c['fade']):.0f}s]  file: {name}.mp3\n" + "\n".join(desc))
        print(line, flush=True)
        lines.append(line)
    (rm.OUT / "rx.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
