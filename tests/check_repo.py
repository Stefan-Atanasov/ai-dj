"""Public-repo safety check (run by the pre-push hook and run_all.py). Exits 1 and names the file, never the secret.

Fails when a tracked file:
- is a secret / private file (.env, cookies, booth key) or copyrighted lyrics (data/analysis/, lrclib, genius);
- contains the booth code, any value from .env, or an email address that isn't a GitHub noreply address;
- is over 10 MB.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BAD_PATH = re.compile(r"(^|/)\.env$|cookies|booth_key|^data/analysis/|^data/genius/|lrclib|lrc_test|^data/requests\.json$"
                      r"|^data/state\.json$|^data/dj_brief\.json$|\.(opus|mp3|wav|m4a|flac)$")
EMAIL = re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
OK_EMAIL = re.compile(rb"noreply|example\.|@users\.|@anthropic\.com$|@localhost")


def secrets() -> list[bytes]:
    out = []
    key = ROOT / "data" / "booth_key.txt"
    if key.exists():
        out.append(key.read_text(encoding="utf-8").strip().encode())
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                v = line.split("=", 1)[1].strip().strip("\"'")
                if len(v) >= 8:
                    out.append(v.encode())
    return [s for s in out if s]


def main() -> int:
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True).stdout.decode().split("\0")
    files = [f for f in files if f]
    sec, problems = secrets(), []
    for f in files:
        p = ROOT / f
        if BAD_PATH.search(f):
            problems.append(f"{f}: private / copyrighted file is tracked")
            continue
        if not p.exists():
            continue
        if p.stat().st_size > 10_000_000:
            problems.append(f"{f}: over 10 MB")
            continue
        b = p.read_bytes()
        if any(s in b for s in sec):
            problems.append(f"{f}: contains the booth code or a .env value")
        for m in EMAIL.findall(b):
            if not OK_EMAIL.search(m) and b"\0" not in b[:1024]:
                problems.append(f"{f}: contains an email address")
                break
    for x in problems:
        print("  ! " + x)
    print(f"repo check: {len(files)} tracked files, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
