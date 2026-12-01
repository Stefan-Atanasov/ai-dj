"""Blend map: which song pairs A -> B have a real smooth blend, so the planner can choose songs that mix.

Precomputed offline (no rendering) with plan.candidates -> data/blend_map.json. One character per ordered pair:
  '1'..'9' a smooth blend exists (higher = better), 'd' only a drum handover, 'c' only a cut, 'n' no transition
  at all, '.' not computed yet (= neutral: the planner behaves as without a map).
rows[A][col[B]] is an O(1) lookup in a string; nothing is computed in the live player.

The planner uses it only with env AIDJ_BLENDMAP=1 or the file data/blendmap_on (default off; restart the player
after switching). A missing / broken map, or one built for another TX2 setting, counts as "no map".

  python blend_map.py                # build / update (idle priority, 2 workers, resumable, only missing pairs)
  python blend_map.py --workers 1    # gentler
  python blend_map.py --stats        # what the map holds
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library, set_priority  # noqa: E402

VERSION = 1
MAP = DATA / "blend_map.json"
ON = os.environ.get("AIDJ_BLENDMAP", "0") == "1" or (DATA / "blendmap_on").exists()
TARGET = 160.0           # play target used for the map (blendable or not: same at 115..215 s in 249/250 pairs)
SMOOTH = ("intro_under_line", "outro_intro")


def quality(score: float) -> str:
    """plan score of the best smooth blend -> '1'..'9' (11-30 sample: p5 -3.8, median 1.2, p95 3.4)."""
    return str(int(min(9, max(1, round(score + 5)))))


# ---------------------------------------------------------------- lookup (live, O(1))
_M: dict = {"mt": None, "at": 0.0, "col": {}, "rows": {}}
RELOAD_S = 60.0          # look at the file's mtime at most this often


def _load() -> None:
    now = time.monotonic()
    if _M["mt"] is not None and now - _M["at"] < RELOAD_S:
        return
    _M["at"] = now
    try:
        mt = MAP.stat().st_mtime
        if mt == _M["mt"]:
            return
        import plan
        d = json.loads(MAP.read_text(encoding="utf-8"))
        if d.get("v") != VERSION or bool(d.get("tx2")) != bool(plan.TX2):
            raise ValueError("map built for another version / TX2 setting")
        _M.update(col={i: k for k, i in enumerate(d["ids"])}, rows={int(a): r for a, r in d["rows"].items()}, mt=mt)
    except Exception as e:  # noqa: BLE001  (a missing or broken map never breaks a pick)
        if _M["mt"] != -1:
            print(f"! blend map not used: {type(e).__name__}: {e}", flush=True)
        _M.update(mt=-1, col={}, rows={})


def code(a: int, b: int) -> str:
    """The pair's map character; '.' = unknown."""
    _load()
    row, k = _M["rows"].get(a), _M["col"].get(b)
    return row[k] if row is not None and k is not None and k < len(row) else "."


# ---------------------------------------------------------------- offline build
def _ready(t: dict) -> bool:                     # same rule as player.ready (not imported: it opens audio modules)
    sd = DATA / "stems" / str(t["i"])
    return (DATA / "analysis" / f"{t['i']}.json").exists() and (sd / "vocals.opus").exists() \
        and (sd / "drums.opus").exists()


def _songs() -> list[dict]:
    return [t for t in load_library() if t.get("d") is not None and t.get("o") and t.get("b") and _ready(t)]


def _sig(t: dict) -> str:
    """Changes when the song's analysis or the library fields plan.candidates uses change."""
    def mt(p: Path) -> int:
        return int(p.stat().st_mtime) if p.exists() else 0
    i = t["i"]
    s = [t.get(k) for k in ("b", "g", "k", "v")] + [(t.get("p") or 5) >= 9, mt(DATA / "analysis" / f"{i}.json"),
         mt(DATA / "stems" / str(i) / "beats.json"), mt(DATA / "stems" / str(i) / "whisper.json"),
         mt(DATA / "genius" / f"{i}.json")]
    heat = _heat(i)                      # 11-30: heatmap.json was wiped at 21:27, so the first map has no replay
    if heat:                             # data; songs whose data comes back (or changes) are rebuilt
        s.append(heat)
    return hashlib.md5(json.dumps(s).encode()).hexdigest()[:8]


_HEAT: dict | None = None


def _heat(i: int):
    """The song's Most-replayed points (plan.replay scores with them), None without data. Offline build only."""
    global _HEAT
    if _HEAT is None:
        try:
            _HEAT = json.loads((DATA / "heatmap.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _HEAT = {}
    h = _HEAT.get(str(i))
    return (h.get("pts") or None) if isinstance(h, dict) else None


def _engine() -> str:
    here = Path(__file__).parent
    h = hashlib.md5()
    for n in ("plan.py", "transitions.py"):
        h.update((here / n).read_bytes())
    return h.hexdigest()[:10]


_W: dict = {}


def _init(songs: list[dict]) -> None:
    """Worker: idle priority, per-song caches (488 -> 8 ms per pair, identical results)."""
    set_priority(0x40)
    import plan
    plan.BLENDMAP = True                     # the map is only used with the switch on: same scoring (own process only)
    plan.load_analysis = functools.lru_cache(maxsize=None)(plan.load_analysis)
    plan.downbeats = functools.lru_cache(maxsize=None)(plan.downbeats)
    plan.replay = functools.lru_cache(maxsize=None)(plan.replay)
    lines, cache = plan.lines_of, {}

    def lines_cached(an: dict) -> list[dict]:
        if an["id"] not in cache:
            cache[an["id"]] = lines(an)
        return cache[an["id"]]
    plan.lines_of = lines_cached
    _W.update(by={t["i"]: t for t in songs}, ex={}, en={})


def _flat(a: dict, b: dict) -> str:
    """Tempo / feel mismatch: no beat-matched blend by definition. Drum handover, cut or nothing?"""
    import plan
    if a["i"] not in _W["ex"]:
        _W["ex"][a["i"]] = plan.exits(a, plan.load_analysis(a["i"]), 0.0, TARGET)
    if b["i"] not in _W["en"]:
        _W["en"][b["i"]] = plan.entries(b, plan.load_analysis(b["i"]))
    exs, ens = _W["ex"][a["i"]], _W["en"][b["i"]]
    _, bar = plan.bar_grid(a)
    for ex in exs:
        if ex["kind"] == "line" or ex["gap"] < bar:
            continue
        k = int(min(max(0.0, ex["gap"] - 1.0), 2 * bar) // bar)
        used = dict(ex, gap=ex["gap"] - k * bar)
        for en in ens:
            if en["pre"] >= 0.8 * bar and sum(plan.plan_lengths("drum_handover", used, en, bar, 1.0)) >= 2 * bar:
                return "d"
    return "c" if exs and any(en["loud"] for en in ens) else "n"


def pair_code(a: dict, b: dict) -> str:
    import plan
    import transitions as tx
    if tx.bpm_gap(float(a["b"]), float(b["b"])) > 0.06 or a.get("v", "4") != b.get("v", "4"):
        return _flat(a, b)
    cs = plan.candidates(a, b, 0.0, TARGET, [])
    best = max((c["score"] for c in cs if c["type"] in SMOOTH), default=None)
    if best is not None:
        return quality(best)
    return "c" if cs else "n"


def _row(job: tuple[int, str, list[int]]) -> tuple[int, str]:
    """Fill the '.' cells of one row."""
    ai, row, ids = job
    by, out = _W["by"], list(row.ljust(len(ids), "."))
    for k, bi in enumerate(ids):
        if out[k] != ".":
            continue
        if bi == ai:
            out[k] = "n"
        elif bi in by:
            try:
                out[k] = pair_code(by[ai], by[bi])
            except Exception as e:  # noqa: BLE001  (one bad file: the pair stays unknown)
                print(f"! {ai}->{bi}: {type(e).__name__}: {e}", flush=True)
    return ai, "".join(out)


def save(d: dict) -> None:
    tmp = MAP.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
    for k in range(5):
        try:
            os.replace(tmp, MAP)
            return
        except PermissionError:              # Windows: the player is reading it right now
            time.sleep(0.3 * (k + 1))
    print("! blend_map.json is busy - will be saved with the next rows", flush=True)


def prepare(d: dict, songs: list[dict], tx2: bool, engine: str) -> dict:
    """Keep what is still valid: the cells of new / changed songs (row and column) become '.', which is all a
    (resumed) run has to fill. Another engine version or TX2 setting starts from zero."""
    if d.get("v") != VERSION or d.get("tx2") != tx2 or d.get("engine") != engine:
        d = {"v": VERSION, "tx2": tx2, "engine": engine, "ids": [], "sig": {}, "rows": {}}
    ids, sig, rows = d["ids"], d["sig"], d["rows"]
    known = set(ids)
    changed = {t["i"] for t in songs if sig.get(str(t["i"])) != _sig(t)}
    cols = {k for k, i in enumerate(ids) if i in changed}
    if cols:
        for a, r in rows.items():
            rows[a] = "".join("." if k in cols else c for k, c in enumerate(r))
    for t in songs:
        i = t["i"]
        if i not in known:
            ids.append(i)                    # append only: existing columns never move
        if i in changed:
            rows[str(i)] = ""
            sig[str(i)] = _sig(t)
    return d


def build(workers: int = 2, limit: int = 0) -> None:
    from multiprocessing import Pool
    import plan
    songs = _songs()
    try:
        old = json.loads(MAP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    d = prepare(old, songs, bool(plan.TX2), _engine())
    ids, rows = d["ids"], d["rows"]
    here = {t["i"] for t in songs}
    cols = [k for k, i in enumerate(ids) if i in here]
    todo = [(t["i"], rows[str(t["i"])], ids) for t in songs
            if len(rows[str(t["i"])]) < len(ids) or any(rows[str(t["i"])][k] == "." for k in cols)]
    todo = todo[:limit] if limit else todo
    print(f"{len(songs)} songs, {len(todo)} rows to fill, TX2 {d['tx2']}, engine {d['engine']}", flush=True)
    t0 = time.time()
    if todo:
        with Pool(max(1, min(2, workers)), initializer=_init, initargs=(songs,)) as pool:
            for n, (a, r) in enumerate(pool.imap_unordered(_row, todo, chunksize=4), 1):
                rows[str(a)] = r
                if n % 100 == 0 or n == len(todo):
                    save(d)
                    print(f"{time.strftime('%H:%M:%S')} {n}/{len(todo)} rows, {time.time() - t0:.0f} s", flush=True)
    else:
        save(d)
    stats()


def stats() -> None:
    from collections import Counter
    d = json.loads(MAP.read_text(encoding="utf-8"))
    c = Counter("".join(d["rows"].values()))
    n = sum(c.values()) or 1
    good = sorted(sum(x.isdigit() for x in r) for r in d["rows"].values())
    print(f"{MAP.name}: {MAP.stat().st_size / 1e6:.2f} MB, {len(d['rows'])} songs, TX2 {d['tx2']}")
    print({k: f"{v} ({100 * v / n:.1f}%)" for k, v in sorted(c.items())})
    if good:
        print("blend partners per song p10/p50/p90:", [good[int(len(good) * q)] for q in (0.1, 0.5, 0.9)],
              "| none:", sum(x == 0 for x in good))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2, help="1 or 2")
    ap.add_argument("--limit", type=int, default=0, help="only the first N missing rows (test)")
    ap.add_argument("--stats", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    set_priority(0x40)                       # idle: a party may be running on this PC
    if args.stats:
        stats()
    else:
        build(args.workers, args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
