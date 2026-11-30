"""Popularity tiers for every library track -> data/tiers.json (overlaid on library.json by djcore).

Why: the `p` score from tag_library was an LLM guess (Spotify gave no popularity; correlation with real
YouTube plays only 0.45). Tiers here come from the research report
(C:\\Users\\stefa\\reports\\Chalga autopilot DJ research.md, Nov 2026): YouTube views, Spotify BG chart
longevity, Planeta awards / classics lists, and 25 real DJ tracklists - plus the per-track YouTube Music
play counts from fetch_popularity.py (data/popularity.json).

Tiers: S mega-anthem · A anthem · B proven current hit · C fresh chart hit · R retro canon ·
       X Balkan import (Serbian/Romanian/...) · F filler (no evidence).  p = 1..10 for the planner.

  python build_tiers.py          (re-run after new downloads or fetch_popularity.py)
"""
from __future__ import annotations

import json
from difflib import SequenceMatcher
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from djcore import DATA, load_library_raw  # noqa: E402
from djcore import norm  # noqa: E402

OUT = DATA / "tiers.json"

# (tier, artists separated by "/", titles separated by "|")  - from the report's merged anchor list
ANCHORS = [
    ("S", "Азис/Azis", "Сен Тропе|Sen Trope"), ("S", "Азис/Azis", "Хабиби|Habibi"),
    ("S", "Азис/Azis", "Мотел|Motel"), ("S", "Фики/Fiki/Преслава/Preslava", "Горе-долу|Gore dolu"),
    ("S", "Емилия/Emilia/Florin Salam/Costi", "Турбуленция|Turbulentsia|Turbulence"),
    ("S", "Галин/Galin/Джена/Djena", "С мен да вървиш|S men da varvish"),
    ("S", "Галена/Galena/Деси Слава/Desi Slava", "В твоите очи|V tvoite ochi"),
    ("S", "Фики/Fiki/Азис/Azis", "Блокиран|Blokiran"), ("S", "DJ Damyan/Емануела/Emanuela", "Окадар|Okadar"),
    ("S", "Глория/Gloria/Азис/Azis", "Не сме безгрешни|Ne sme bezgreshni"),
    ("S", "Галена/Galena/Фики/Fiki", "Кой|Koy"),
    ("S", "Емануела/Emanuela/Константин/Konstantin", "Не ме заслужаваш|Ne me zasluzhavash"),
    ("S", "Преслава/Preslava", "Не се изтриваш|Ne se iztrivash"),
    ("S", "Преслава/Preslava", "Дяволско желание|Dyavolsko zhelanie"),
    ("A", "Галена/Galena/Азис/Azis", "А+Г=ВНЛ|A+G=VNL"), ("A", "Галена/Galena/Азис/Azis", "Пей, сърце|Pey sartse"),
    ("A", "Мария/Maria/Азис/Azis", "Чуй ме|Chuy me"), ("A", "Анелия/Anelia", "Дай ми още|Day mi oshte"),
    ("A", "Анелия/Anelia", "Гот ми е|Got mi e"), ("A", "Андреа/Andrea/Азис/Azis", "Пробвай се|Probvay se|Probvai Se"),
    ("A", "Джена/Djena", "Да те бях ранила|Da te byah ranila"),
    ("A", "Наско Ментата/Nasko Mentata", "За приятели на маса|Za priyateli na masa"),
    ("A", "Азис/Azis", "Жено, бягай|Zheno byagay|Jeno Biagai"), ("A", "Галена/Galena/Азис/Azis", "По, по, по|Po po po"),
    ("A", "Андреа/Andrea/Кости/Costi", "Употребена|Upotrebena"), ("A", "Емилия/Emilia", "Джеале|Djeale"),
    ("A", "Азис/Azis", "Евала|Evala"), ("A", "Азис/Azis", "ММА|MMA"),
    ("A", "Наско Ментата/Nasko Mentata", "Жулиета|Zhulieta"), ("A", "Галена/Galena/Фики/Fiki", "Боже, прости|Bozhe prosti"),
    ("A", "Емануела/Emanuela", "Нотариално заверен|Notarialno zaveren"),
    ("A", "Преслава/Preslava", "Моето слабо място|Moeto slabo myasto"), ("A", "Емануела/Emanuela", "Виновна|Vinovna"),
    ("A", "Галена/Galena", "Хавана Тропикана|Havana Tropikana"),
    ("A", "Константин/Konstantin/Софи Маринова/Sofi Marinova", "Проблем|Problem"),
    ("A", "DJ Damyan/Азис/Azis", "Airport"), ("A", "Фики/Fiki", "Чупки в кръста|Chupki v krasta"),
    ("A", "Яница/Yanitsa", "Мома Яница|Moma Yanitsa"), ("A", "Галена/Galena", "Феноменален|Fenomenalen"),
    ("A", "Галин/Galin/Яница/Yanitsa", "Роклята ти пада|Roklyata ti pada"),
    ("A", "Емануела/Emanuela", "Без чувства|Bez chuvstva"), ("A", "Галин/Galin", "Парата, ако хвана|Parata ako hvana"),
    ("A", "Галин/Galin/Азис/Azis", "Тази дискотека|Tazi diskoteka"), ("A", "Андреа/Andrea", "Хайде опа|Haide Opa|Hayde opa"),
    ("B", "Десита/Dessita", "Ми амор|Mi Amor"), ("B", "Джордан/Djordan", "К'ъв съм як|Kav sam yak"),
    ("B", "Симона/SIMONA", "Катинара|Katinara"), ("B", "Мирела/Mirela/Лидия/Lidia", "Целувка с Tequila|Tseluvka s Tequila"),
    ("B", "Лидия/Lidia/Константин/Konstantin", "Грешници|Greshnitsi"),
    ("B", "Емануела/Emanuela/Теди Александрова/Tedi Aleksandrova", "Дъното копай|Danoto kopay"),
    ("B", "Андреа/Andrea", "Лоша|Losha"), ("B", "Емануела/Emanuela", "Мазаляк|Mazalyak"),
    ("B", "Силвър/Silver", "Амстердам|Amsterdam"), ("B", "Галена/Galena", "Играй|Igray"),
    ("B", "Джена/Djena", "Пияни нощи|Piyani noshti"), ("B", "Софи Маринова/Sofi Marinova/DJ Damyan", "Капучина|Kapuchina"),
    ("B", "Меди/Medi/Азис/Azis", "Пистолет|Pistolet"), ("B", "Меди/Medi", "Рана|Rana"),
    ("B", "Селина/Selina", "Трафик|Trafik"), ("B", "Джордан/Djordan", "Ку-ку|Ku ku"), ("B", "Лидия/Lidia", "Охрана|Ohrana"),
    ("B", "Емануела/Emanuela", "Свекървище|Svekarvishte"), ("B", "Галена/Galena", "100 живота|100 zhivota"),
    ("B", "Меди/Medi", "Дум так|Dum tak"), ("B", "DJ Damyan", "Балканска двойка|Balkanska dvoyka"),
    ("B", "Цветелина Янева/Tsvetelina Yaneva", "Драскай клечката|Draskay klechkata"),
    ("B", "DJ Damyan/Biser King", "Банкомат|Bankomat"),
    ("C", "Ayshenur/Monkey", "Бонбонче|Bonbonche"), ("C", "Diona/Silver", "Воайор|Voayor"),
    ("C", "KSIOR/SISS", "Открадни ме|Otkradni me"), ("C", "Emanuela", "Изневяра|Iznevyara"),
    ("C", "VAYA", "Козируваш или хвърчиш|Koziruvash ili hvarchish"), ("C", "SIMONA", "Прахосмукачка|Prahosmukachka"),
    ("C", "Djordan", "Скъсаняк|Skasanyak"), ("C", "Galin/KSIOR", "На пожар|Na pozhar"),
    ("C", "Galin/Dessita/Mirela", "Върколакът|Varkolakat"), ("C", "Selina", "Кеш, кеш|Kesh kesh"),
    ("R", "Ивана/Ivana", "Като на 17|Kato na 17"), ("R", "Слави Трифонов/Slavi Trifonov", "Пружината|Pruzhinata"),
    ("R", "Жоро Любимеца/Zhoro Lyubimetsa", "Дар от съдбата|Dar ot sadbata"), ("R", "Попа/Popa", "Тигре, тигре|Tigre tigre"),
    ("R", "Валдес/Valdes", "Жега|Zhega"), ("R", "Мая/Maya/Тошко Тодоров", "Радка пиратка|Radka piratka"),
    ("R", "Трио БИК/Trio BIK", "Палатка|Palatka"), ("R", "Камелия/Kamelia", "Защо повярвах|Zashto povyarvah"),
    ("R", "Азис/Azis", "Хайде на морето|Hayde na moreto"), ("R", "Имериал", "6 без 10|6 bez 10"),
    ("R", "Варненци", "Тез червени домати|Tez cherveni domati"), ("R", "Лолуги", "Сандокан|Sandokan"),
    ("R", "Кристали", "Телефони|Telefoni"), ("R", "Мая/Магапаса", "Катаджийска|Katadzhiyska"),
    ("R", "Ивана/Ivana", "100 патрона|100 patrona"), ("R", "Цветелина", "100 мерцедеса|100 mertsedesa"),
    ("R", "Петра/Petra", "Хищна хиена|Hishtna hiena"), ("R", "Нелина/Nelina", "Бял мерцедес|Byal mertsedes"),
    ("R", "Сашка Васева", "Левовете в марки|Levovete v marki"), ("R", "Преслава/Preslava", "Нямаш сърце|Nyamash sartse"),
    ("R", "Метин/Metin", "Помпа|Pompa"), ("R", "Руси Русев", "Кама сутра|Kama sutra"),
    ("R", "DJ Damyan/DJ Spirit", "Dubai kuchek|Дубай кючек"), ("R", "Анди/DJ Stancho", "Кой ще кара влака|Koy shte kara vlaka"),
    ("R", "Илиян/Ilian", "Честит рожден ден|Chestit rozhden den"),
    ("X", "Dragana Mirkovic", "Plači zemljo|Plachi zemlyo"), ("X", "Ceca", "Trepni|Pile"),
    ("X", "Florin Salam", "Fata mea"), ("X", "Галена/Galena/Mile Kitic", "Добре ли си|Dobre li si"),
    ("X", "Stoja", "Bela ciganka"), ("X", "Saban Saulic", "Cveta"), ("X", "Mile Kitic", "Kilo dole"),
    ("X", "MC Yankoo", "Moje zlato"),
]
TIER_P = {"S": 10, "A": 9, "R": 8, "B": 7, "C": 7, "X": 6}

# lead artists that make a track a Balkan import (Serbian / Romanian / Macedonian ...): Serbian block material
FOREIGN = {norm(a) for a in [
    "Breskvica", "Ceca", "Cvija", "Florin Salam", "Keba", "MC Stojan", "Mile Kitic", "Milica Todorovic",
    "Nedeljko Bajic Baja", "Sasa Kovacevic", "Sasa Matic", "Seka Aleksić", "Sinan Sakic", "Tea Tairovic",
    "Tijana eM", "Toše Proeski", "Susanu", "Denorecords", "Gabrijela Pejcev", "Rohony", "Dragana Mirkovic",
    "Stoja", "Saban Saulic", "MC Yankoo", "Jelena Karleusa", "Aca Lukas"]}

PARSED = [(tier, {norm(a) for a in arts.split("/")}, {norm(t) for t in titles.split("|")})
          for tier, arts, titles in ANCHORS]


def anchor_matches(t: dict, anchor: tuple) -> bool:
    """Does library track t (a='A, B', t=title) match one parsed anchor (tier, artists, titles)?"""
    _, aa, tt = anchor
    artists = {norm(a) for a in t.get("a", "").split(",")}
    title = norm(t.get("t", "").split(" - ")[0])
    def same(x: str) -> bool:  # ъ is spelled a/u/y in Latin, so allow near-identical titles too
        return bool(x) and (x == title or (len(x) >= 5 and title.startswith(x))
                            or (len(x) >= 6 and SequenceMatcher(None, x, title[:len(x) + 2]).ratio() >= 0.86))
    return any(same(x) for x in tt) and any(a in artists or any(a and a in b for b in artists) for a in aa)


def anchor_tier(t: dict) -> str | None:
    """Highest research tier whose anchor entry matches t, or None."""
    tier = None
    for anc in PARSED:
        if anchor_matches(t, anc) and (tier is None or "SABRCX".index(anc[0]) < "SABRCX".index(tier)):
            tier = anc[0]
    return tier


def views_p(views: int | None, foreign: bool) -> int:
    v = views or 0
    steps = [(35e6, 8), (15e6, 7), (7e6, 6), (3e6, 5), (1e6, 4)] if not foreign else \
            [(100e6, 6), (30e6, 5), (5e6, 4)]  # whole-Balkans views overstate what a Bulgarian crowd knows
    return next((p for lim, p in steps if v >= lim), 3)


def pop_p(views: int | None) -> int:  # WhiteGirl / international pop: global views
    v = views or 0
    return next((p for lim, p in [(1e9, 9), (500e6, 8), (200e6, 7), (80e6, 6), (20e6, 5)] if v >= lim), 4)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    lib = load_library_raw()
    pop = json.loads((DATA / "popularity.json").read_text(encoding="utf-8")) if (DATA / "popularity.json").exists() else {}
    vid = json.loads((DATA / "video_views.json").read_text(encoding="utf-8")) if (DATA / "video_views.json").exists() else {}
    out, hits = {}, {}
    for t in lib:
        lead = norm(t.get("a", "").split(",")[0])
        v_ytm = (pop.get(str(t["i"])) or {}).get("views")
        v_vid = (vid.get(str(t["i"])) or {}).get("views")
        # YT Music "song" plays undercount ~1/3 of songs (separate art-track upload): take the official video too
        views = max(v_ytm or 0, v_vid or 0) or None
        foreign = lead in FOREIGN
        tier = anchor_tier(t)
        if t.get("m") == "P":
            out[t["i"]] = {"tier": "P", "p": pop_p(views), "views": views, "foreign": False}
            continue
        if tier:
            p = TIER_P[tier]
            hits[tier] = hits.get(tier, 0) + 1
        else:
            tier = "X" if foreign else ("A" if (views or 0) >= 35e6 else "F" if (views or 0) < 3e6 else "-")
            p = views_p(views, foreign)
        out[t["i"]] = {"tier": tier, "p": p, "views": views, "views_ytm": v_ytm, "views_video": v_vid,
                       "foreign": foreign}
    OUT.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print("anchor-list matches:", dict(sorted(hits.items())))
    print("tiers:", dict(Counter(v["tier"] for v in out.values())))
    print("p:", dict(sorted(Counter(v["p"] for v in out.values()).items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
