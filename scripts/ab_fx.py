"""Listening set for the DJ-move recipes (loop_out / echo_out / roll) on a REALISTIC run of the night: the
planner picks each next song like the live player does (blocks, energy, popularity; no DeepSeek), the
planner's best candidate is rendered once per recipe that fits, each passed through the player's check().
(The 11-30 recipe set used random pairs - "retro with club, tf u doing".)

  python ab_fx.py [--n 6] [--seed 1] [--wave 2] [--tag fx]

Writes data/renders/<tag> NN A - B.mp3 (recipes back to back, 1.5 s silence between) + <tag>.txt with start
times. Idle CPU priority: safe next to the playing party.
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
import autopilot as ap  # noqa: E402
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import load_library  # noqa: E402
from player import check  # noqa: E402
from render_chain import TARGET, ready, short  # noqa: E402

SR = rm.SR
ORDER = ("classic", "echo_out", "roll", "loop_out", "filter", "drums_first", "staggered", "long")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x40)
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=6)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--wave", type=int, default=2, help="BLOCKS index the night starts in")
    p.add_argument("--tag", default="fx")
    p.add_argument("--only", nargs="*", help="recipes to render (default: all that fit)")
    p.add_argument("--types", nargs="*", help="only pairs whose planned transition is one of these types")
    p.add_argument("--mood", default="auto", help="auto or a bucket code (booth mood) for the planner")
    args = p.parse_args()
    ap.USE_LLM = False
    random.seed(args.seed)
    lib = [t for t in load_library() if t.get("b") and ready(t) and t.get("m") != "P"]
    planner = ap.Planner(lib, {"wave_i": args.wave, "history": [], "n_played": 0})
    top = sorted(planner.lib.values(), key=lambda t: -float(t.get("p") or 0))[:40]
    cur = random.choice(top)
    planner.played(cur, "auto")
    gap = np.zeros((int(1.5 * SR), 2), np.float32)
    lines, k = [], 0
    for _ in range(args.n * 12):
        if k >= args.n:
            break
        b, why = planner.pick(cur, args.mood, {})
        if not b:
            break
        cs = plan.candidates(cur, b, 0.0, TARGET, [], planner.block_name("auto"))
        planner.played(b, args.mood)
        if not cs or (args.types and cs[0]["type"] not in args.types):
            cur = b
            continue
        c = cs[0]
        bar = 4 * 60.0 / float(cur["b"])
        recipes = [r for r in ORDER if r in rm.recipes_for(c, bar) and (not args.only or r in args.only)]
        k += 1
        parts, t, desc = [], 0.0, []
        for recipe in recipes:
            y, info = rm.render_plan(cur, b, dict(c, recipe=recipe))
            ok, msg = check(y, info, c)
            h = float(info["transition_at"]) + float(info["pre"])
            s0 = max(0.0, float(info["transition_at"]) - 8)
            s1 = min(len(y) / SR, h + float(info["fade"]) + 8)
            seg = y[int(s0 * SR):int(s1 * SR)]
            got = info.get("recipe", recipe)
            desc.append(f"     {int(t) // 60}:{int(t) % 60:02d}  {recipe:11s}{'' if got == recipe else ' (-> ' + got + ')':16s} "
                        f"{'ok ' if ok else 'REJECTED '}{msg}  · handover at +{h - s0:.0f}s")
            parts += [seg, gap]
            t += len(seg) / SR + 1.5
        name = f"{args.tag} {k:02d} {cur.get('t', '')[:20]} - {b.get('t', '')[:20]}"
        name = "".join(ch for ch in name if ch not in '<>:"/\\|?*')
        wav = rm.OUT / f"{name}.wav"
        rm.write(wav, np.concatenate(parts))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-b:a", "256k",
                        str(wav.with_suffix(".mp3"))])
        wav.unlink()
        line = (f"{k}. {short(cur)} ({cur.get('b', 0):.0f} bpm, {cur.get('y', '?')}) -> {short(b)} ({b.get('b', 0):.0f} bpm, "
                f"{b.get('y', '?')}) [{c['type']}] {planner.block_name('auto')} · {why[:60]}\n   file: {name}.mp3\n"
                + "\n".join(desc))
        print(line, flush=True)
        lines.append(line)
        cur = b
    (rm.OUT / f"{args.tag}.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
