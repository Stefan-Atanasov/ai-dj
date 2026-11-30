"""Main sung language of the WhiteGirl Pop songs -> data/lang.json {id: "en" | "es" | "pt" | "ko" | ...}.
The host wants WhiteGirl Pop = English pop only (11-30); autopilot.mood_fits drops non-English P songs.
Only untagged songs are asked (DeepSeek, 40 per call). import_folder.py runs this after an import.

  python lang_tag.py [--all]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dj_brief  # noqa: E402
from djcore import DATA, load_library, read_json, write_json  # noqa: E402

OUT = DATA / "lang.json"
SYSTEM = ("You classify songs by the main language of their sung lyrics. Answer JSON only: "
          '{"<id>": "<ISO 639-1 code>", ...} for every id given. Use "en" only when the song is mainly sung in '
          "English (a few foreign words are fine). Spanish reggaeton = es, Brazilian = pt, K-pop = ko.")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="re-ask tagged songs too")
    args = ap.parse_args()
    have = read_json(OUT, {}) or {}
    todo = [t for t in load_library() if t.get("m") == "P" and (args.all or str(t["i"]) not in have)]
    print(f"{len(todo)} WhiteGirl songs to tag")
    for k in range(0, len(todo), 40):
        chunk = todo[k:k + 40]
        prompt = json.dumps({str(t["i"]): f"{t.get('a')} - {t.get('t')}" for t in chunk}, ensure_ascii=False)
        d = dj_brief.ask_json(SYSTEM, prompt, timeout=60.0) or {}
        for t in chunk:
            v = str(d.get(str(t["i"])) or "").lower()[:2]
            if v:
                have[str(t["i"])] = v
        write_json(OUT, have)
    bad = [(i, l) for i, l in have.items() if l != "en"]
    lib = {str(t["i"]): t for t in load_library()}
    print(f"tagged {len(have)}; not English ({len(bad)}):")
    for i, l in bad:
        t = lib.get(i, {})
        print(f"  {l}  {t.get('a')} - {t.get('t')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
