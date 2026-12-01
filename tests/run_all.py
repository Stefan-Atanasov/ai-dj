"""Run all regression tests. Safe during a party: temp copies of queue/control/state, below-normal priority
(child processes inherit it), nothing live is restarted.

  python tests\\run_all.py          # offline tests (~1-2 min)
  python tests\\run_all.py --net    # + tests that call DeepSeek / YouTube (cost a few cents, slower)
  python tests\\run_all.py review   # only tests whose name contains "review"
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
NET = {"test_brief", "test_foreign", "test_premium"}          # real API calls
ALWAYS = ["check_control_chars.py", "check_repo.py"]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, str(ROOT / "scripts"))
    from djcore import set_priority
    set_priority(0x4000)                                         # BELOW_NORMAL: the music keeps the CPU
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    net = "--net" in sys.argv
    tests = sorted(p for p in HERE.glob("test_*.py") if (net or p.stem not in NET)
                   and (not args or any(a in p.stem for a in args)))
    tests += [HERE / n for n in ALWAYS if not args]
    tests += sorted(p for p in HERE.glob("test_*.ps1") if not args or any(a in p.stem for a in args))   # start_party
    failed = []
    for p in tests:
        t0 = time.time()
        cmd = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(p)] if p.suffix == ".ps1"
               else [PY, str(p)])
        r = subprocess.run(cmd, cwd=str(ROOT / "scripts"), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600,
                           env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
        ok = r.returncode == 0
        print(f"{'ok  ' if ok else 'FAIL'} {p.stem:<22} {time.time() - t0:5.1f}s")
        if not ok:
            failed.append(p.stem)
            tail = (r.stdout + r.stderr).strip().splitlines()[-12:]
            print("     " + "\n     ".join(line[:200] for line in tail))
    print(f"\n{len(tests) - len(failed)}/{len(tests)} passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
