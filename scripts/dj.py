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
  dj health                 health check: processes, state age, audio counters, server, warnings, locks, switches
"""
from __future__ import annotations

import difflib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import (BUCKETS, CONTROL, DATA, DEFAULT_CONTROL, DEFAULT_QUEUE, QUEUE, STATE,  # noqa: E402
                    feed, load_library, read_json, tail_feed, update_json)

FORECAST = DATA / "forecast.json"   # the player's AI queue (written by its forecaster thread)


def row(t: dict) -> str:
    return f"{t['i']}|{t.get('a', '')}|{t.get('t', '')}|{t.get('m', '?')}|{t.get('b', 0):.0f}|{t.get('k', '')}|p{t.get('p', '?')}"


def find(lib: list[dict], q: str, n: int = 8) -> list[dict]:
    # dj_brief.name_toks: one spelling for Cyrillic / Latin / shlyokavitsa ('азис няма' = 'Azis Nyama' = 'nqma').
    # 12-01: norm() dropped every Cyrillic letter, so Cyrillic queries and titles never matched.
    from dj_brief import name_toks
    nq = " ".join(name_toks(q))
    scored = []
    for t in lib:
        hay = " ".join(name_toks(f"{t.get('a', '')} {t.get('t', '')}"))
        s = difflib.SequenceMatcher(None, nq, hay).ratio()
        if nq and nq in hay:
            s += 1
        if all(w in hay for w in nq.split()):
            s += 0.5
        scored.append((s, t))
    scored.sort(key=lambda x: -x[0])
    return [t for s, t in scored[:n] if s > 0.35]


def health() -> int:
    """`dj health`: the dj-ops health check in one command (12-01). Prints OK/WARN/BAD lines; exit 0 = all OK,
    1 = a warning, 2 = something is down. Reads files and the process list only, changes nothing."""
    import json
    import time
    import urllib.request
    res = []
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # song titles / feed emoji on a cp1252 console
    except Exception:  # noqa: BLE001
        pass

    def say(level: str, msg: str):
        res.append(level)
        print(f"{level:4s} {msg}")

    try:
        import psutil
        procs = {}
        for p in psutil.process_iter(["name", "cmdline"]):
            cl = " ".join(p.info.get("cmdline") or [])
            for k in ("player.py", "server.py", "watchdog.py", "autopilot.py", "colab_pull.py", "analyze_song.py",
                      "scan_crowd.py", "scan_style.py"):
                if k in cl and "python" in (p.info.get("name") or "").lower():
                    procs.setdefault(k, []).append(p.pid)
    except Exception as e:  # noqa: BLE001
        procs = None
        say("WARN", f"process list unavailable: {e}")
    off = (DATA / "party_off").exists()
    if procs is not None:
        dj = [k for k in ("player.py", "autopilot.py") if k in procs]
        # the venv launcher + its Python child = 2 pids per script; more than that = a second instance
        if not dj:
            say("WARN" if off else "BAD", "no DJ process (player.py)" + (" - party_off set: party stopped" if off else ""))
        elif len(dj) > 1:
            say("BAD", "player.py AND autopilot.py both running: they fight over state.json")
        else:
            say("OK", f"{dj[0]} running (pids {procs[dj[0]]})")
        say("OK" if "server.py" in procs else ("WARN" if off else "BAD"),
            "request server " + ("running" if "server.py" in procs else "not running"))
        if "watchdog.py" not in procs and not off:
            say("WARN", "watchdog not running (no automatic restarts)")
        busy = [k for k in ("analyze_song.py", "colab_pull.py", "scan_crowd.py", "scan_style.py") if k in procs]
        if busy:
            say("OK", "background work: " + ", ".join(busy))
    s = read_json(STATE, {}) or {}
    age = time.time() - float(s.get("epoch") or 0)
    if age > 8:
        say("WARN" if off else "BAD", f"state.json {age / 60:.0f} min old" if age < 86400 else "state.json stale (booth: AUTOPILOT OFFLINE)")
    else:
        d = (s.get("decks") or {}).get(str(s.get("active"))) or {}
        say("OK", f"playing {d.get('title', '-')} {d.get('pos', 0):.0f}/{d.get('dur', 0):.0f}s, next "
                  f"{(s.get('next') or {}).get('title', '- (not planned yet)')}")
        u, lt = s.get("underruns") or 0, s.get("late") or 0
        say("WARN" if u or lt else "OK", f"audio: underruns {u}, late callbacks {lt}"
            + (" (counters can't see USB/Bluetooth faults: trust ears)" if not (u or lt) else ""))
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/now", timeout=3) as r:
            say("OK" if r.status == 200 else "BAD", f"guest page answers ({r.status})")
    except Exception as e:  # noqa: BLE001
        if procs is None or "server.py" in (procs or {}):
            say("BAD", f"guest page does not answer: {str(e)[:60]}")
    c = read_json(CONTROL, DEFAULT_CONTROL) or {}
    if c.get("paused") and not off:                        # a new night starts unpaused anyway
        say("WARN", "paused (booth Pause / dj pause): no new songs get planned")
    feed_ = tail_feed(30)
    warns = [f for f in feed_ if f.get("k") == "warn"]
    if warns:
        say("WARN", f"{len(warns)} warnings in the last 30 feed lines, latest {warns[-1]['ts']}: {warns[-1]['m'][:80]}")
    locks = [p for p in (DATA / "analysis").glob("*.lock") if time.time() - p.stat().st_mtime > 900]
    if locks:
        say("WARN", f"{len(locks)} stale analysis locks (> 15 min): {', '.join(p.stem for p in locks[:5])}")
    try:
        import shutil
        free = shutil.disk_usage(str(DATA)).free / 1e9
        say("OK" if free > 5 else "WARN", f"disk free {free:.0f} GB")
    except Exception:  # noqa: BLE001
        pass
    for fn in ("song_feats.json", "queue.json", "control.json"):
        try:
            json.loads((DATA / fn).read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            say("BAD", f"{fn} does not parse: {str(e)[:60]}")
    sw = [n for n in ("tx2_on", "reach_on", "style_on", "energy2_on", "tag_overrides_on", "crowd_on", "blendmap_on")
          if (DATA / n).exists()]
    say("OK", "switches on: " + (", ".join(sw) or "none"))
    return 2 if "BAD" in res else 1 if "WARN" in res else 0


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 0
    try:   # Cyrillic titles on a cp1252 console crashed `dj find` (12-01)
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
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
    elif cmd == "health":
        return health()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
