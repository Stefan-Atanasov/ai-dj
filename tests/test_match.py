"""find_on_youtube title matching on real request cases: only the right song is accepted (no network)."""
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import server as S

cases = [  # (query, result title, should match)
    ("Preslava - Pozdravi ya", "Дишай", False),
    ("Preslava - Pozdravi ya", "PRESLAVA - BEDEN V SARTSETO / Преслава - Беден в сърцето, 2020", False),
    ("Preslava - Pozdravi ya", "PRESLAVA - PISMO /  Преслава - Писмо, 2024", False),
    ("Preslava - Pozdravi ya", "DESSITA - RAZKAJI I | ДЕСИТА - РАЗКАЖИ Ѝ [OFFICIAL 4K VIDEO 2025]", False),
    ("Preslava - Pozdravi ya", "Поздрави я", True),
    ("Preslava - Pozdravi ya", "PRESLAVA - POZDRAVI YA / Преслава - Поздрави я, 2012", True),
    ("azis mrazish", "Мразиш", True),
    ("azis mrazish", "AZIS - MRAZISH / Азис - Мразиш (Official Video)", True),
    ("fiki chupki v krusta", "Chupki v krusta (Skibidi Dop Dop)", True),
    ("fiki chupki v krasta", "FIKI - CHUPKI V KRASTA / Фики - Чупки в кръста | Official Video 4K", True),
    ("фики чупки в кръста", "Fiki - Chupki v krusta", True),
    ("galena havana", "Havana Tropicana", True),
    ("galena havana", "Galena - Fenomenalen", False),
    ("tedi aleksandrova aj", "Tedi Aleksandrova - AJ / Теди Александрова - AJ | Official Video 2026", True),
    ("konstantin chalgata", "Konstantin - Ti si moyat chovek", False),
    ("Dessita - Razkaji i", "DESSITA - RAZKAJI I | ДЕСИТА - РАЗКАЖИ Ѝ [OFFICIAL 4K VIDEO 2025]", True),
    ("Dessita - Razkaji i", "Разкажи ѝ", True),
    ("десита разкажи", "DESSITA - RAZKAJI I | ДЕСИТА - РАЗКАЖИ Ѝ [OFFICIAL 4K VIDEO 2025]", True),
    ("Dessita - Razkaji i", "DESSITA - BEZ TEB / ДЕСИТА - БЕЗ ТЕБ", False),
    ("Dessita - Razkaji i", "VAYA x KIARA x ILIYAN BOYD - BIVSHITE KONTAKTI / ВАЯ х КИАРА х ИЛИЯН БОЙД - БИВШИТЕ КОНТАКТИ", False),
]
bad = 0
for q, title, want in cases:
    s = S.match_score(q, title)
    ok = (s >= 0.75) == want
    bad += not ok
    print(f"{'ok ' if ok else 'BAD'} {s:.2f} want={'match' if want else 'no   '}  {q!r:28} vs {title[:60]!r}")
print("failures:", bad)
assert bad == 0, f"{bad} title-match cases wrong"   # 12-01 review: it used to exit 0 on failures
