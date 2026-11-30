"""Run `colab new` with a pipe for stdin: prints the sign-in URL, waits for code.txt, feeds the code."""
import subprocess, sys, time, threading
from pathlib import Path
code = Path(r"C:\AI-DJ\colab\code.txt"); code.unlink(missing_ok=True)
p = subprocess.Popen([r"C:\AI-DJ\.venv-colab\Scripts\colab.exe", *sys.argv[1:]], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
threading.Thread(target=lambda: [print(l, end="", flush=True) for l in p.stdout], daemon=True).start()
while p.poll() is None and not code.exists():
    time.sleep(1)
if code.exists():
    time.sleep(0.5); p.stdin.write(code.read_text().strip() + "\n"); p.stdin.flush(); code.unlink()
p.wait(); time.sleep(1); print("\nexit", p.returncode, flush=True)
