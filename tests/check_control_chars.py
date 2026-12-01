"""Find stray control characters in code and docs (a shell-mangled backslash once became a backspace byte)."""
from pathlib import Path
R = Path(__file__).resolve().parents[1]
files = sorted((R / "scripts").glob("*.py")) + [R / "app" / "server.py", R / "CLAUDE.md", R / "SETUP.md",
                                                R / "start_party.ps1", R / ".claude" / "skills" / "dj-ops" / "SKILL.md"]
ok_bytes = {9, 10, 13}
bad = 0
for p in files:
    b = p.read_bytes()
    cc = sorted({c for c in b if c < 32 and c not in ok_bytes})
    if cc:
        bad += 1
        for n, line in enumerate(b.split(b"\n"), 1):
            if any(c in line for c in cc):
                print(p.name, n, repr(line[:120]))
print(len(files), "files scanned,", bad, "with control characters")
