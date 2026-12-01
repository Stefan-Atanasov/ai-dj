"""Shared paths, buckets and safe JSON helpers for the AI DJ.

Every process (autopilot, server, dj.py CLI) talks through small JSON files in
C:\\AI-DJ\\data. Writes are atomic (tmp + replace) and read-modify-write goes
through a lock file so the server and autopilot never clobber each other.
"""
from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

ROOT = Path(os.environ.get("AIDJ_ROOT", r"C:\AI-DJ"))
DATA = ROOT / "data"
MUSIC = Path(os.environ.get("AIDJ_MUSIC", r"C:\Music\Chalga"))
REQUESTS_DIR = MUSIC / "Requests"

LIBRARY = DATA / "library.json"
QUEUE = DATA / "queue.json"
REQUESTS = DATA / "requests.json"
CONTROL = DATA / "control.json"
STATE = DATA / "state.json"
FEED = DATA / "feed.jsonl"
ANALYSIS_CACHE = DATA / "analysis_cache.json"
SPOTDL_STATE = DATA / "chalga.spotdl"

AUDIO_EXT = {".m4a", ".mp3", ".opus", ".ogg", ".flac", ".wav", ".aac"}

# One-letter bucket codes keep library.json and Claude's context tiny.
BUCKETS = {
    "W": "Warmup_PopFolk",
    "C": "Modern_Club_Bangers",
    "R": "Retro_2000s_Singalongs",
    "K": "Heavy_Kyuchek",
    "L": "LateNight_Emotional",
    "P": "WhiteGirl_Pop",   # separate block: only when the mood is set to P, never in the auto wave
}
POP_BUCKET = "P"
POP_SUBDIR = "WhiteGirl"  # tracks under MUSIC\WhiteGirl are always bucket P
BUCKET_CODE = {v: k for k, v in BUCKETS.items()}
HIGH_ENERGY = {"C", "K"}
LOW_ENERGY = {"W", "L"}

DEFAULT_CONTROL = {"mood": "auto", "paused": False, "skip": False, "rescan": False, "auto_requests": True}
DEFAULT_QUEUE = {"up_next": [], "soon": [], "cooldown": []}


def read_json(path: Path, default: Any = None) -> Any:
    for _ in range(5):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return default
        except (json.JSONDecodeError, PermissionError):
            time.sleep(0.05)  # mid-replace on Windows; retry
    return default


def write_json(path: Path, obj: Any, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    for _ in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


def move_in(src: str | Path, dest: str | Path) -> Path:
    """Move a downloaded file from a temp folder into the music folder as a NEW file there, so it gets the
    music folder's permissions. shutil.move renames on the same drive and keeps the temp folder's ACL: an
    elevated run's temp is admin-only, and on 11-30 18 swapped songs became unreadable to every non-elevated
    process (GPU import, tests, test renders: ffmpeg 'No such file', a NaN render). 2026-12-01."""
    import shutil
    shutil.copyfile(str(src), str(dest))
    os.remove(str(src))
    return Path(dest)


@contextmanager
def file_lock(path: Path, timeout: float = 45.0):
    # timeout 45 s (was 5): the player holds queue.json while Planner.pick runs, which can include a DeepSeek
    # call of 10-20 s; a booth action at that moment must wait, not fail (2026-11-30 "Not this one" died).
    lock = path.with_suffix(path.suffix + ".lock")
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except (FileExistsError, PermissionError):
            # stale lock (crashed process) -> break it after 10 s. The holder keeps the lock file open, so on
            # Windows a LIVE holder makes unlink fail (PermissionError): that means "busy", keep waiting.
            try:
                if time.time() - lock.stat().st_mtime > 10:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            except PermissionError:
                pass
            if time.time() > deadline:
                raise TimeoutError(f"lock busy: {lock}")
            time.sleep(0.02)
    try:
        yield
    finally:
        os.close(fd)
        lock.unlink(missing_ok=True)


def update_json(path: Path, default: Any, fn: Callable[[Any], Any]) -> Any:
    """Locked read-modify-write. fn mutates the object (returns None) or returns the NEW WHOLE object: a lambda
    with .pop() returns the removed entry. A big dict that would lose more than half its entries is refused
    (11-30 21:27: exactly that wiped heatmap.json and structure.json)."""
    with file_lock(path):
        obj = read_json(path, None)
        if obj is None and path.exists():
            # exists but unreadable: an unlocked writer was mid-replace - retry for ~1 s before giving up, and
            # keep a copy of a truly broken file instead of silently emptying it (review: queue.json reset)
            for _ in range(20):
                time.sleep(0.05)
                obj = read_json(path, None)
                if obj is not None:
                    break
            else:
                # 12-01 review (verified): read_json returns None for a LOCKED file too (PermissionError: antivirus,
                # a backup tool, an editor), and a healthy queue.json was renamed to .bad and reset = guest
                # requests gone. Only a file that really doesn't parse is set aside; a locked one is waited for
                # (~10 s), then the update fails loudly and the file stays as it is.
                broken = False
                for _ in range(100):
                    try:
                        with open(path, encoding="utf-8") as f:
                            obj = json.load(f)
                        break
                    except PermissionError:
                        time.sleep(0.1)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        broken = True
                        break
                    except FileNotFoundError:
                        break
                else:
                    raise OSError(f"{path.name} stays locked by another process: update skipped (file unchanged)")
                if broken:
                    try:
                        os.replace(path, path.with_suffix(path.suffix + f".bad-{int(time.time())}"))
                    except OSError:
                        pass
        if obj is None:
            obj = json.loads(json.dumps(default))
        n0 = len(obj) if isinstance(obj, dict) else 0
        res = fn(obj)
        obj = obj if res is None else res
        if n0 > 50 and (not isinstance(obj, dict) or len(obj) < n0 / 2):
            raise ValueError(f"{path.name}: refused to shrink from {n0} entries (file unchanged)")
        write_json(path, obj)
        return obj


# ---------- library.json: one compact line per track ----------
# keys: i id, a artist, t title, f file path, b bpm, k camelot key, e energy 0-1,
#       d drop_sec (hotcue 1), o outro_sec (hotcue 2), l length sec, g first-beat sec,
#       m bucket code, p popularity 1-10, y era, v feel ('4'=4/4 club, 'k'=kyuchek/odd)

def set_priority(cls: int) -> bool:
    """Windows priority class of this process (0x4000 below / 0x8000 above normal). The handle must be typed:
    windll's default int return cuts the 64-bit pseudo-handle, the call failed silently (found 2026-11-30)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    ok = bool(k.SetPriorityClass(k.GetCurrentProcess(), cls))
    if not ok:
        print(f"! priority {cls:#x} not set (error {ctypes.get_last_error()})", flush=True)
    return ok


def load_library_raw() -> list[dict]:
    """library.json exactly as tag_library.py wrote it (use this when reading to re-save)."""
    lib = read_json(LIBRARY, {"tracks": []})
    return lib.get("tracks", []) if isinstance(lib, dict) else lib


TIERS = DATA / "tiers.json"

_BG = dict(zip("абвгдезийклмнопрстуфхъь", "abvgdeziyklmnoprstufhay"))
_BG.update({"ж": "zh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ю": "yu", "я": "ya"})
_LAT = str.maketrans({"č": "c", "ć": "c", "š": "s", "ž": "z", "đ": "dj"})


def norm(s: str) -> str:
    """Lowercase, Bulgarian Cyrillic -> Latin, Serbian diacritics stripped, no (feat ...)/[...]/punctuation."""
    import re
    import unicodedata
    s = unicodedata.normalize("NFKC", s or "").lower().translate(_LAT)
    s = "".join(_BG.get(c, c) for c in s)
    s = re.sub(r"\(.*?\)|\[.*?\]|feat\..*|ft\..*", "", s)
    return re.sub(r"[\W_]+", "", s)


def song_key(t: dict) -> str:
    """Same song across versions/spellings ("S men da varvish" == "С мен да вървиш"): normalised title."""
    return norm((t.get("t") or "").split(" - ")[0]) or str(t.get("i"))


def load_library() -> list[dict]:
    """Library with data/tiers.json overlaid: real-popularity p (1-10), tier S/A/B/C/R/X/F, foreign flag.
    tiers.json is built by scripts/build_tiers.py from research + YouTube play counts."""
    tracks = load_library_raw()
    tiers = read_json(TIERS, {}) or {}
    fix = read_json(DATA / "bpm_fix.json", {}) or {}   # beat_this tempo (scripts/bpm_fix.py): librosa's "b" is
    for t in tracks:                                    # 4/3 or 3/4 off on ~60% of chalga songs
        x = tiers.get(str(t["i"]))
        if x:
            t["p"], t["tier"], t["foreign"] = x["p"], x["tier"], x.get("foreign", False)
            t["views"] = x.get("views")
        f = fix.get(str(t["i"]))
        if f and f.get("b"):
            t["b_lib"], t["b"] = t.get("b"), f["b"]
            if f.get("g") is not None:
                t["g"] = f["g"]
    if os.environ.get("AIDJ_TAG_OVERRIDES") == "1" or (DATA / "tag_overrides_on").exists():
        apply_tag_overrides(tracks)
    return tracks


TAG_OVERRIDES = DATA / "tag_overrides.json"
_OVERRIDE_FIELDS = {"y": {"1980s", "1990s", "2000s", "2010s", "2020s"}, "m": set(BUCKETS), "foreign": {True, False}}


def apply_tag_overrides(tracks: list[dict]) -> int:
    """Evidence-backed tag fixes from scripts/web_tags.py v2 (data/tag_overrides.json {id: {field: value, why}}).
    Only y / m / foreign with valid values; never v (kyuchek feel is a rhythm property, not a web fact).
    Called by load_library only with env AIDJ_TAG_OVERRIDES=1 or the file data/tag_overrides_on. t['_was'] = {field: [old, new]};
    save_library writes the old values back, so an override never ends up in library.json (tag_library re-saves
    load_library() output)."""
    ov = read_json(TAG_OVERRIDES, {}) or {}
    n = 0
    for t in tracks:
        o = ov.get(str(t.get("i")))
        if not isinstance(o, dict):
            continue
        for k, ok in _OVERRIDE_FIELDS.items():
            if k in o and type(o[k]) is type(next(iter(ok))) and o[k] in ok and t.get(k) != o[k]:
                t.setdefault("_was", {})[k] = [t.get(k), o[k]]
                t[k] = o[k]
                n += 1
    return n


def _without_overrides(t: dict) -> dict:
    was = t.get("_was")
    if not isinstance(was, dict):
        return t
    t = {k: v for k, v in t.items() if k != "_was"}
    for k, (old, new) in was.items():
        if t.get(k) == new:
            if old is None:
                t.pop(k, None)
            else:
                t[k] = old
    return t


def save_library(tracks: list[dict]) -> None:
    tracks = sorted((_without_overrides(t) for t in tracks), key=lambda t: t["i"])
    lines = [json.dumps(t, ensure_ascii=False, separators=(",", ":")) for t in tracks]
    legend = ("i=id a=artist t=title f=file b=bpm k=camelot e=energy0-1 d=drop_s(hotcue1) "
              "o=outro_s(hotcue2) l=len_s g=firstbeat_s m=bucket p=pop1-10 y=era v=feel(4|k)")
    body = (
        "{\n\"legend\":" + json.dumps(legend) + ",\n\"buckets\":"
        + json.dumps(BUCKETS, separators=(",", ":")) + ",\n\"tracks\":[\n"
        + ",\n".join(lines) + "\n]}\n"
    )
    # temp name per process (review: two writers sharing one temp name could leave a truncated library.json,
    # which loads as [] and stops the music)
    tmp = LIBRARY.with_suffix(f".json.{os.getpid()}.tmp")
    LIBRARY.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(LIBRARY):
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, LIBRARY)


LIBRARY_EDIT = DATA / "library_edit"   # file_lock(LIBRARY_EDIT, timeout=900): whole read-modify-save of the
                                       # library by tag_library / upgrade_lowq2 (one at a time)


def search_token(track_id: int) -> str:
    """Unique token written into each file's comment tag; Mixxx search finds it."""
    return f"aidj{track_id:05d}"


def feed(msg: str, kind: str = "ai") -> None:
    FEED.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"ts": time.strftime("%H:%M:%S"), "k": kind, "m": msg}, ensure_ascii=False)
    with open(FEED, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def tail_feed(n: int = 40) -> list[dict]:
    try:
        with open(FEED, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except FileNotFoundError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    return out


def load_env_file() -> None:
    """Load C:\\AI-DJ\\.env (KEY=VALUE lines) into os.environ if not already set."""
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"'))
