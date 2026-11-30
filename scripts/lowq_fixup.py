"""One-off after the 2026-11-30 upgrade_lowq2 run (its code then didn't refresh tags yet): every song it swapped
and re-analysed still had the OLD file's length, outro/drop cues and first beat in library.json (e.g. Galin -
Все напред: l 215.7 s, file 228.9 s) and its YouTube "Most replayed" curve on the old timeline.

Reads data/upgrade_lowq2.log (lines "... offset +X ms ... => re-analyse" followed by "re-analysed: ok"), then
upgrade_lowq2.refresh_tags(): tag_library --only <new files> --no-llm + heatmap shift. Also re-tags the downloaded
requests that got energy 0.0 from the old --only ranking bug.

  python lowq_fixup.py [--dry-run]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library  # noqa: E402
from upgrade_lowq2 import refresh_tags  # noqa: E402


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    lines = (DATA / "upgrade_lowq2.log").read_text(encoding="utf-8").splitlines()
    lib = load_library()
    by_label = {f"{t.get('a', '')} - {t.get('t', '')}": t for t in lib}
    shifts: dict[int, float] = {}
    for k, ln in enumerate(lines[:-1]):
        m = re.match(r"[\d:]+ +(.+?): \d+k -> .* offset ([-+]\d+) ms, .*=> re-analyse$", ln)
        if m and "re-analysed: ok" in lines[k + 1]:
            t = by_label.get(m.group(1))
            if t:
                shifts[t["i"]] = int(m.group(2)) / 1000      # the last swap of a song wins
            else:
                print(f"  ? not in the library: {m.group(1)}")
    zero = [t for t in lib if t.get("e") == 0.0 and "Requests" in t["f"]]
    paths = [t["f"] for t in lib if t["i"] in shifts] + [t["f"] for t in zero]
    for t in lib:
        if t["i"] in shifts:
            print(f"  {t['i']:5d} {t.get('a', '')[:24]:24s} {t.get('t', '')[:28]:28s} shift {shifts[t['i']]:+.2f}s  l {t.get('l')}")
    for t in zero:
        print(f"  {t['i']:5d} {t.get('a', '')[:24]:24s} {t.get('t', '')[:28]:28s} (request, energy 0.0)")
    if args.dry_run or not paths:
        return 0
    refresh_tags(paths, shifts)
    new = {t["i"]: t for t in load_library()}
    for i in list(shifts) + [t["i"] for t in zero]:
        t = new.get(i, {})
        print(f"  -> {i:5d} l {t.get('l')} o {t.get('o')} d {t.get('d')} g {t.get('g')} e {t.get('e')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
