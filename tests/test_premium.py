"""premium_version finds the 256k YouTube Music upload for a fan re-upload (network: YouTube)."""
import sys, time
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app"))
import server as S
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# a few plain-YouTube video results (music videos / uploads) for known songs
for q in ["Preslava Pozdravi ya", "Azis Hop", "Galena Havana Tropicana"]:
    out = S._yt(["--flat-playlist", "--playlist-items", "1:3", "--print", "%(id)s\t%(title)s", f"ytsearch3:{q}"], timeout=60)
    for ln in out.stdout.splitlines()[:2]:
        vid, title = ln.split("\t", 1)
        t0 = time.time()
        own = S._probe(f"https://music.youtube.com/watch?v={vid}")["fmts"] & S.PREMIUM
        alt = None if own else S.premium_version(vid)
        print(f"{title[:55]:55s} own 256k: {bool(own)!s:5s} -> {'own' if own else alt or 'none found'}  ({time.time()-t0:.0f}s)")
# the mashup: nothing better exists, must stay itself
print("mashup ->", S.premium_version("pGZ83DDQsa0"))
