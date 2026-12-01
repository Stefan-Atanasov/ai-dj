"""Party watchdog: restarts the player when the MUSIC stops, not only when the process dies.

Why (2026-11-30 18:38): player.py hung at a planned exit - the process stayed alive, the restart loop in
start_party.ps1 never fired, the speakers were silent until a manual restart. Checks every 1 s:
  * player frozen: not paused and the speaker position (state.json decks.1.pos) has not moved for 4 s,
    or state.json not written for 6 s (process dead / hung)  -> kill player.py; the start_party loop
    restarts it in 2 s and it resumes the same song where it was (state.json < 20 s old). If no player
    comes back within 4 s (no loop running), the watchdog starts one itself.
  * request server down: http://127.0.0.1:8000/api/now fails 5x in a row (5 s) -> restart server.py.
Stdlib + psutil only (~15 MB RAM), no audio, no numpy. Logs to data/watchdog.log + the booth feed.

  python watchdog.py            # start_party.ps1 starts it hidden
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import psutil

ROOT = Path(r"C:\AI-DJ")
DATA = ROOT / "data"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
STATE, CONTROL, FEED, LOG = DATA / "state.json", DATA / "control.json", DATA / "feed.jsonl", DATA / "watchdog.log"
OFF = DATA / "party_off"                          # written by stop_party.ps1 / Ctrl+C: don't bring the DJ back
FROZEN_S, STALE_S, GRACE_S = 4.0, 6.0, 40.0       # grace: a (re)started player needs time to load + plan
HIDDEN = 0x08000000                               # CREATE_NO_WINDOW


def log(msg: str, feed: bool = True):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if feed:
        try:
            with open(FEED, "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.strftime("%H:%M:%S"), "k": "warn", "m": f"🛟 watchdog: {msg}"},
                                   ensure_ascii=False) + "\n")
        except OSError:
            pass


def read(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def procs(script: str) -> list[psutil.Process]:
    out = []
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower().startswith("python") and any(script in (a or "") for a in p.info["cmdline"] or []):
                out.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return out


def kill(script: str):
    for p in procs(script):
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def start(script: Path, logname: str):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    # the child gets its own copies of the handles; close ours (12-01 review: the watchdog leaked 2 per restart)
    with (open(DATA / f"{logname}.log", "a", encoding="utf-8") as out,
          open(DATA / f"{logname}.err", "a", encoding="utf-8") as err):
        subprocess.Popen([PY, str(script)], cwd=str(script.parent), env=env, creationflags=HIDDEN,
                         stdout=out, stderr=err)


def server_ok() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/now", timeout=4) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    me = {os.getpid(), os.getppid()}       # a venv python.exe is a launcher + the real interpreter: 2 processes
    if any(p.pid not in me for p in procs("watchdog.py")):
        print("watchdog already running", flush=True)
        return 0
    log("watching the player and the request server", feed=False)
    last_key, last_move, grace_until, server_fails, restarts = None, time.time(), time.time() + GRACE_S, 0, 0
    last_st: dict = {"epoch": time.time()}
    while True:
        time.sleep(1)
        now = time.time()
        st = read(STATE)
        if not st.get("epoch"):
            # caught mid-rewrite (the player replaces state.json every second; on Windows a read at that
            # instant fails) - 2026-11-30 19:07 this read as "no update for 56 years" and restarted a healthy
            # player. Unreadable = unknown: keep the last good values; staleness still shows via last_epoch.
            st = last_st
        last_st = st
        paused = bool(read(CONTROL).get("paused"))
        d1 = (st.get("decks") or {}).get("1") or {}
        key = (d1.get("id"), d1.get("pos"))
        if key != last_key or paused:
            last_key, last_move = key, now
        age = now - float(st.get("epoch") or now)
        if OFF.exists():
            log("party ended (stop_party / Ctrl+C) - watchdog off", feed=False)
            return 0
        if now > grace_until:
            why = None
            if age > STALE_S:
                why = f"player not responding ({age:.0f} s without a status update)"
            elif now - last_move > FROZEN_S:
                why = f"music stopped ({now - last_move:.0f} s at {d1.get('title', '?')[:40]} {d1.get('pos')}s)"
            if why:
                restarts += 1
                log(f"{why} - restarting the player (#{restarts})")
                kill("player.py")
                for _ in range(4):                  # the start_party loop brings it back in ~2 s
                    time.sleep(1)
                    if procs("player.py"):
                        break
                else:
                    log("no restart loop running - starting the player myself", feed=False)
                    start(ROOT / "scripts" / "player.py", "player_live")
                grace_until, last_move, last_key = time.time() + GRACE_S, time.time(), None
        server_fails = 0 if server_ok() else server_fails + 1
        if server_fails >= 5:
            log("request server down - restarting it")
            kill("server.py")
            time.sleep(1)
            start(ROOT / "app" / "server.py", "server_live")
            server_fails = -10                       # ~20 s to come up before the next check counts


if __name__ == "__main__":
    sys.exit(main())
