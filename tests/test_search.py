"""Guest search: Cyrillic, Latin and shlyokavitsa spellings find the same songs (prints the hits)."""
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import server as S
from djcore import load_library
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
lib = load_library()
for q in ["sartze", "sartse", "sarce", "сърце", "galena sartze", "galena sarce", "surtse", "tropicana", "tropikana",
          "cigani", "цигани", "4erno", "preslava pozdravi", "azis hop", "kuchek", "razkaji", "tsvetelina", "cvetelina"]:
    hits = S.search_lib(lib, q, 3)
    print(f"{q:18s} -> " + (" | ".join(f"{t.get('a','')[:14]} - {t.get('t','')[:22]}" for t in hits) or "NOTHING"))
