"""Screenshots of the booth and the guest page for the README, from DEMO data only.

The real pages are fetched from the running server, but every /api/* call is answered by a fake fetch() with the
made-up data below. So no guest names, chat, requests or the booth code can end up in a public image.
Uses Microsoft Edge headless (no extra installs).

  python make_screenshots.py            # needs the server running -> docs/img/booth.png, docs/img/guest.png
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE = "http://127.0.0.1:8000"

STATE = {
    "state": {"ts": "23:41:07", "active": 1, "mode": "render-ahead", "mood": "auto", "bucket": "C", "block": "Peak 2",
              "cur_block": "Peak 2", "wave_i": 6, "wave_left": 9, "since_anchor": 1, "n_played": 64, "underruns": 0,
              "late": 0, "history": [], "tx": [],
              "decks": {"1": {"id": 260, "title": "Preslava – Пак ли", "pos": 96.4, "dur": 214.0, "bpm": 128.0,
                              "play": True, "m": "C", "outro": None},
                        "2": {"id": 486, "title": "Fiki, Preslava – Горе-долу", "pos": 0, "dur": 210.6, "bpm": 128.0,
                              "play": True, "m": "C", "outro": None}},
              "next": {"id": 486, "title": "Fiki, Preslava – Горе-долу", "kind": "drum_handover",
                       "why": "Peak 2 · anchor · mega-anthem · enters on the hook · leaves after the chorus line"}},
    "age": 0.4,
    "control": {"mood": "auto", "paused": False, "skip": False, "auto_requests": True, "skip_next": False},
    "queue": {"up_next": [{"i": 905, "title": "Galena – Кой", "by": "Maria", "votes": 2, "src": "guest"}],
              "soon": [], "cooldown": []},
    "next_by": [],
    "forecast": {"ts": "23:41:00", "items": [
        {"i": 701, "title": "Azis – Хоп", "why": "Peak 2 · fresh hit · keeps the energy up", "bpm": 128, "tier": "C",
         "era": "2010s", "energy": 0.71, "src": "ai"},
        {"i": 702, "title": "Andrea – Блясък", "why": "Peak 2 · club anthem", "bpm": 127, "tier": "C", "era": "2010s",
         "energy": 0.74, "src": "ai"},
        {"i": 703, "title": "Djordan – Ку-ку", "why": "Peak 2 · kyuchek spice", "bpm": 126, "tier": "K",
         "era": "2020s", "energy": 0.78, "src": "ai"}]},
    "requests": [
        {"id": "d1", "q": "galena koi", "name": "Maria", "ts": "23:38", "status": "queued", "title": "Galena – Кой",
         "msg": "in the queue"},
        {"id": "d2", "q": "ivana", "name": "Niki", "ts": "23:30", "status": "played", "title": "Ivana – Разбий ме",
         "msg": "played 23:36"}],
    "feed": [{"ts": "23:40:52", "k": "ai", "m": "next: Fiki, Preslava – Горе-долу · drum handover rendered + checked"},
             {"ts": "23:38:10", "k": "ai", "m": "▶ Preslava – Пак ли (intro_under_line)"}],
    "lib": 1209,
    "brief": {"rules": [{"id": "r1", "text": "more retro until 00:30", "src": "chat"}],
              "chat": [{"ts": "23:20", "q": "more retro for an hour", "a": "Retro singalongs woven in until 00:30.",
                        "done": ["rule added"]}]},
    "volume": {"level": 72, "muted": False, "device": "Speakers"},
}
NOW = {"now": "Preslava – Пак ли", "next": "Fiki, Preslava – Горе-долу", "block": "Peak 2", "mode": "render-ahead",
       "pos": 96.4, "dur": 214.0, "offline": False, "line": [],
       "mine": [{"id": "d1", "status": "queued", "title": "Galena – Кой", "msg": "in the queue · about 2 songs"}],
       "forecast": ["Azis – Хоп", "Andrea – Блясък", "Djordan – Ку-ку"]}

MOCK = """<script>
(()=>{const S=%s,N=%s;
 try{localStorage.setItem('dj_mine',JSON.stringify(['d1']))}catch(e){}
 const ok=b=>Promise.resolve(new Response(JSON.stringify(b),{status:200,headers:{'Content-Type':'application/json'}}));
 window.fetch=(u)=>{u=String(u);
  if(u.includes('/api/state'))return ok(S);
  if(u.includes('/api/now'))return ok(N);
  if(u.includes('search'))return ok({items:[]});
  return ok({ok:true});};})();
</script>"""


def shoot(path: str, name: str, height: int) -> None:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        html = r.read().decode("utf-8")
    tag = '<meta charset="utf-8">'               # the pages have no <head> tag
    html = html.replace(tag, tag + MOCK % (json.dumps(STATE, ensure_ascii=False),
                                                       json.dumps(NOW, ensure_ascii=False)), 1)
    mocked = MOCK[:20] in html
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:   # Edge keeps a profile file open
        page = Path(td) / f"{name}.html"
        page.write_text(html, encoding="utf-8")
        png = OUT / f"{name}.png"
        png.unlink(missing_ok=True)
        subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                        f"--window-size=500,{height}", "--virtual-time-budget=5000", f"--user-data-dir={td}\\prof",
                        f"--screenshot={png}", page.as_uri()], capture_output=True, timeout=90)
        for _ in range(60):          # msedge.exe returns at once; the headless child writes the file later
            if png.exists() and png.stat().st_size > 0:
                time.sleep(1)
                break
            time.sleep(0.5)
        print(f"{png} {'ok' if png.exists() and mocked else 'FAILED'}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    OUT.mkdir(parents=True, exist_ok=True)
    key = (ROOT / "data" / "booth_key.txt").read_text(encoding="utf-8").strip()   # only to load the page HTML
    shoot(f"/booth?k={key}", "booth", 1350)
    shoot("/", "guest", 750)
    return 0


if __name__ == "__main__":
    sys.exit(main())
