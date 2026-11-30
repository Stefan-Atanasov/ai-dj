"""Tiny, token-cheap control CLI for Claude / you during the party.

  dj status                 one line: now / next / block / mood / DJ queue / AI queue
  dj ai                     the AI queue (next 6 planned picks, data/forecast.json) as compact rows
  dj find <text>            up to 8 compact library rows
  dj bucket <W|C|R|K|L> [n] top tracks in a bucket by popularity
  dj next <id>              put first in the DJ queue: played at the next planning moment, i.e. the song
                            AFTER the one already rendered as "next"
  dj queue <id>             append to the DJ queue (up_next)
  dj mood <auto|W|C|R|K|L|P> override the wave (W warmup, C club, R retro, K kyuchek, L late night,
                            P = whitegirl pop block; also "dj mood pop"/"whitegirl"; back with "dj mood auto")
  dj skip                   mix out at the earliest clean exit (~15-30 s, not instant)
  dj pause | resume         stop planning new songs (the current one plays on) / continue
  dj rescan                 Mixxx mode only (start_party.ps1 -Mixxx)
  dj feed [n]               last n decisions
"""
from __future__ import annotations

import difflib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import (BUCKETS, CONTROL, DATA, DEFAULT_CONTROL, DEFAULT_QUEUE, QUEUE, STATE,  # noqa: E402
                    feed, load_library, read_json, tail_feed, update_json)

FORECAST = DATA / "forecast.json"   # the player's AI queue (written by its forecaster thread)
from tag_library import norm  # noqa: E402


def row(t: dict) -> str:
    return f"{t['i']}|{t.get('a', '')}|{t.get('t', '')}|{t.get('m', '?')}|{t.get('b', 0):.0f}|{t.get('k', '')}|p{t.get('p', '?')}"


def find(lib: list[dict], q: str, n: int = 8) -> list[dict]:
    nq = norm(q)
    scored = []
    for t in lib:
        hay = norm(f"{t.get('a', '')} {t.get('t', '')}")
        s = difflib.SequenceMatcher(None, nq, hay).ratio()
        if nq and nq in hay:
            s += 1
        if all(w in hay for w in nq.split()):
            s += 0.5
        scored.append((s, t))
    scored.sort(key=lambda x: -x[0])
    return [t for s, t in scored[:n] if s > 0.35]


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 0
    cmd, args = argv[0].lower(), argv[1:]
    lib = load_library()
    by_id = {t["i"]: t for t in lib}

    if cmd == "status":
        s = read_json(STATE, {}) or {}
        q = read_json(QUEUE, DEFAULT_QUEUE) or {}
        c = read_json(CONTROL, DEFAULT_CONTROL) or {}
        a = s.get("active")
        d = (s.get("decks") or {}).get(str(a)) or {}
        nx = s.get("next") or {}
        ai = [x.get("i") for x in ((read_json(FORECAST, {}) or {}).get("items") or [])]
        block = s.get("block") or s.get("bucket", "?")
        print(f"now:{d.get('title', '-')} {d.get('pos', 0):.0f}/{d.get('dur', 0):.0f}s bpm{d.get('bpm', 0):.0f} "
              f"| next:{nx.get('title', '-')} [{nx.get('kind', '-')}] | block:{block} mood:{c.get('mood', 'auto')} "
              f"anchor_in:{max(0, 2 - s.get('since_anchor', 0))} "
              f"| q:{[x['i'] for x in q.get('up_next', [])]} cool:{[x['i'] for x in q.get('cooldown', [])]} ai:{ai}"
              f"{' | PAUSED' if c.get('paused') else ''}{' | UNDERRUNS ' + str(s['underruns']) if s.get('underruns') else ''}"
              f" @{s.get('ts', '?')}")
    elif cmd == "ai":
        for x in (read_json(FORECAST, {}) or {}).get("items") or []:
            t = by_id.get(x.get("i"))
            print((row(t) if t else f"{x.get('i')}|{x.get('title', '?')}") + f"|{x.get('src', '')}|{x.get('why', '')}"[:160])
    elif cmd == "find":
        for t in find(lib, " ".join(args)):
            print(row(t))
    elif cmd == "bucket":
        b = (args[0] if args else "C").upper()
        n = int(args[1]) if len(args) > 1 else 10
        recent = set((read_json(STATE, {}) or {}).get("history", [])[-80:])
        for t in sorted((t for t in lib if t.get("m") == b and t["i"] not in recent), key=lambda t: -t.get("p", 0))[:n]:
            print(row(t))
    elif cmd in ("next", "queue"):
        i = int(args[0])
        if i not in by_id:
            print("unknown id")
            return 1
        force = cmd == "next"

        def fn(q):
            q.setdefault("up_next", [])
            q["up_next"] = [x for x in q["up_next"] if x["i"] != i]
            item = {"i": i, "force": force, "by": "claude"}
            q["up_next"].insert(0, item) if force else q["up_next"].append(item)

        update_json(QUEUE, DEFAULT_QUEUE, fn)
        feed(f"{'forced next' if force else 'queued'}: {by_id[i].get('a')} – {by_id[i].get('t')}", "claude")
        print("ok")
    elif cmd == "mood":
        m = args[0] if args else "auto"
        m = "P" if m.lower() in ("pop", "whitegirl", "wg") else m
        m = m.upper() if m.upper() in BUCKETS else "auto"
        update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(mood=m))
        feed(f"mood → {BUCKETS.get(m, 'Auto Wave')}", "claude")
        print("ok")
    elif cmd in ("skip", "pause", "resume", "rescan"):
        upd = {"skip": {"skip": True}, "pause": {"paused": True}, "resume": {"paused": False},
               "rescan": {"rescan": True}}[cmd]
        update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(upd))
        print("ok")
    elif cmd == "feed":
        for f in tail_feed(int(args[0]) if args else 10):
            print(f"{f['ts']} {f['m']}")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
