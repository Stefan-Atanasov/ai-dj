"""Restart the request server at once (the watchdog would only notice after 5 failed checks, 10-15 s of
'unreachable' on every phone). Same launch as watchdog.start()."""
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
old = subprocess.run(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*app?server.py' } | "
                      "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }"],
                     capture_output=True, text=True).stdout.split()
print(f"stopped {len(old)} server process(es)")
t1 = time.time()
while time.time() - t1 < 5:                        # wait until the port is free
    try:
        urllib.request.urlopen("http://127.0.0.1:8000/api/now", timeout=0.5)
        time.sleep(0.2)
    except Exception:  # noqa: BLE001
        break
env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
data = ROOT / "data"
subprocess.Popen([PY, str(ROOT / "app" / "server.py")], cwd=str(ROOT / "app"), env=env,
                 creationflags=0x08000000 | 0x00000008,      # no window, detached
                 stdout=open(data / "server_live.log", "a", encoding="utf-8"),
                 stderr=open(data / "server_live.err", "a", encoding="utf-8"))
t0 = time.time()
while time.time() - t0 < 30:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/api/now", timeout=2) as x:
            if x.status == 200:
                print(f"server back after {time.time() - t0:.1f} s")
                sys.exit(0)
    except Exception:  # noqa: BLE001
        time.sleep(0.3)
print("server NOT back after 30 s")
sys.exit(1)
