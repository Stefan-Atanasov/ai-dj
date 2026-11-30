"""Score every config in results/ against truth.json -> eval_report.txt"""
import json, glob, os, sys, collections, statistics
sys.path.insert(0, r"C:\AI-DJ\scripts")
sys.stdout.reconfigure(encoding="utf-8")
import web_tags as W

S = r"C:\Users\stefa\AppData\Local\Temp\claude\9519414f725d5b3e\136848ae-ae91-4445-9ca3-768bf7bd3ede\scratchpad\webtags2"
truth = json.load(open(r"C:\AI-DJ\data\web_eval\truth.json", encoding="utf-8"))["songs"]
res = {}
for f in glob.glob(S + r"\results\*_r[12].json"):
    cfg, run = os.path.basename(f)[:-5].rsplit("_r", 1)
    res.setdefault(cfg, {})[run] = json.load(open(f, encoding="utf-8"))
# ens = search + api of the same run, combined by web_tags.grade_ens (no extra calls)
for run in ("1", "2"):
    if run in res.get("search", {}) and run in res.get("api", {}):
        s, a = res["search"][run], res["api"][run]
        res.setdefault("ens", {})[run] = {i: {"search": s[i], "api": a[i], "secs": max(s[i].get("secs", 0), a[i].get("secs", 0)),
                                              "use": W._add(s[i].get("use", {}), a[i].get("use", {}))}
                                          for i in s if i in a and "err" not in s[i] and "err" not in a[i]}


def pred(r):
    """-> dict(year, era_hi (bool: passes the config's own high bar), lang, style)"""
    if not r or "err" in r:
        return None
    if "search" in r:
        g = W.grade(r)
        return {"year": g["year"] if g["era_conf"] not in ("disagree",) else None, "hi": g["era_conf"] == "high",
                "one": g["era_conf"] in ("high", "one"), "lang": g["lang"] if g["foreign"] is not None else None,
                "lang_hi": g["lang_conf"] == "high", "foreign": g["foreign"], "style": g["style_hint"],
                "genre": g["genre"]}
    if "ans" in r:
        g = W.grade(r)
        a = r.get("pass2") or r["ans"]
        y = a.get("year") if isinstance(a.get("year"), int) else None
        return {"year": y, "hi": g["era_conf"] == "high", "one": g["era_conf"] in ("high", "one"),
                "lang": (a.get("language") or None), "lang_hi": g["lang_conf"] == "high", "foreign": g["foreign"],
                "style": g["style_hint"], "genre": g["genre"]}
    y = r.get("year") if isinstance(r.get("year"), int) else None
    return {"year": y, "hi": r.get("confidence") == "high", "one": r.get("confidence") == "high",
            "lang": r.get("language"), "lang_hi": r.get("confidence") == "high",
            "foreign": None if not r.get("language") else r.get("language") != "bg", "style": r.get("style"),
            "genre": None}


def cost(r):
    u = r.get("use", r)
    return W.usd(u.get("tok_in", 0) - u.get("tok_hit", 0), u.get("tok_hit", 0), u.get("tok_out", 0),
                 u.get("api_searches", 0))


lines = []
P = lines.append
P(f"truth: era {sum('era' in t for t in truth.values())}, lang {sum('lang' in t for t in truth.values())}, "
  f"style {sum('style' in t for t in truth.values())} of {len(truth)} songs")
P(f"{'config':8s} | {'era acc (answered)':18s} | {'abstain':7s} | {'HIGH bar: prec / cover':22s} | "
  f"{'lang acc':9s} | {'lang abst':9s} | {'bg/non-bg':9s} | {'style acc':9s} | {'cons era':8s} | {'cons lang':9s} | "
  f"{'$/song':7s} | {'s/song':6s}")
order = ["v1", "search", "think", "verify", "api", "ens"]
allspend = 0.0
for cfg in order + sorted(set(res) - set(order)):
    if cfg not in res or "1" not in res[cfg]:
        continue
    r1 = res[cfg]["1"]
    era_n = era_ok = era_abs = hi_n = hi_ok = 0
    ln = lok = labs = bok = 0
    sn = sok = 0
    for i, t in truth.items():
        p = pred(r1.get(i))
        if p is None:
            continue
        if "era" in t:
            if p["year"] is None:
                era_abs += 1
            else:
                era_n += 1
                era_ok += W.era(p["year"]) == t["era"]
                if p["hi"]:
                    hi_n += 1
                    hi_ok += W.era(p["year"]) == t["era"]
        if "lang" in t:
            if not p["lang"]:
                labs += 1
            else:
                ln += 1
                lok += p["lang"][:2] == t["lang"][:2]
                bok += (p["lang"][:2] == "bg") == (t["lang"][:2] == "bg")
        if "style" in t and p["style"]:
            sn += 1
            sok += p["style"] == t["style"]
    n_era = sum("era" in t for t in truth.values())
    n_lang = sum("lang" in t for t in truth.values())
    # consistency r1 vs r2
    ce = cl = cn = 0
    if "2" in res[cfg]:
        for i, r in res[cfg]["2"].items():
            a, b = pred(r1.get(i)), pred(r)
            if a is None or b is None:
                continue
            cn += 1
            ce += (W.era(a["year"]) if a["year"] else None) == (W.era(b["year"]) if b["year"] else None)
            cl += ((a["lang"] or "")[:2]) == ((b["lang"] or "")[:2])
    costs = [cost(r) for run in res[cfg].values() for r in run.values() if "err" not in r]
    allspend += sum(costs)
    secs = [r.get("secs", 0) for r in r1.values() if "err" not in r]
    errs = sum("err" in r for r in r1.values())
    P(f"{cfg:8s} | {era_ok}/{era_n} = {era_ok / max(1, era_n):.0%}{'':5s} | {era_abs / max(1, n_era):6.0%} | "
      f"{hi_ok}/{hi_n} = {hi_ok / max(1, hi_n):.0%} / {hi_n / max(1, n_era):.0%}{'':3s} | "
      f"{lok}/{ln}={lok / max(1, ln):.0%} | {labs / max(1, n_lang):8.0%} | {bok / max(1, ln):8.0%} | "
      f"{(f'{sok}/{sn}') if sn else '-':9s} | {(f'{ce}/{cn}') if cn else '-':8s} | {(f'{cl}/{cn}') if cn else '-':9s} | "
      f"{statistics.mean(costs):.4f} | {statistics.mean(secs):5.1f}" + (f"  ({errs} errors)" if errs else ""))
P(f"total spend on these results: ${allspend:.3f}")
P("")
P("per-song era (truth | config predictions; * = passes the config's HIGH bar):")
for i, t in truth.items():
    if "era" not in t:
        continue
    cells = []
    for cfg in order:
        if cfg in res and "1" in res[cfg]:
            p = pred(res[cfg]["1"].get(i))
            cells.append(f"{cfg}={'-' if not p or p['year'] is None else p['year']}{'*' if p and p['hi'] else ''}")
    P(f"  {i:>5} {t['a'][:20]:20s} {t['t'][:22]:22s} truth {t['era']} ({t.get('year', '?')}) | " + " ".join(cells))
open(S + r"\eval_report.txt", "w", encoding="utf-8").write("\n".join(lines))
print("\n".join(lines))
