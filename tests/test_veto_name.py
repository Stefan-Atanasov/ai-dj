"""✕ learning (12-01 review, verified): the 2nd veto of the same lead artist bans that artist for the night. For a
credit like 'Azis & Galena' the rule was for 'Azis & Galena' (split on ',' only), which matched no song. And a chat
mood clears the avoid/ban rules against its own style, as the booth's mood menu does. Temp brief file only."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dj_brief  # noqa: E402

tmp = Path(tempfile.mkdtemp()) / "dj_brief.json"
dj_brief.BRIEF = tmp
dj_brief.feed = lambda *a, **k: None
tmp.write_text(json.dumps(dj_brief.DEFAULT), encoding="utf-8")
for title in ("Song one", "Song two"):
    r = dj_brief.learn_from_veto({"i": 1, "a": "Azis & Galena", "t": title, "m": "C", "y": "2010s"}, use_llm=False)
assert r and r["value"].strip().lower() == "azis", r
assert dj_brief.banned({"a": "Azis", "t": "Other song"}), "the ban must hit a plain Azis song"
assert dj_brief.banned({"a": "Desi Slava, Азис", "t": "Duet"}), "and Azis as a featured artist (any script)"
assert not dj_brief.banned({"a": "Galena", "t": "Solo"}), "Galena was not the lead"

dj_brief.add_rule("avoid", "style", "K", 60, "less kyuchek", "chat")
dj_brief.drop_style_rules_for("K")
assert not [x for x in dj_brief.active() if x.get("kind") == "avoid"], "kyuchek mood must clear 'less kyuchek'"
src = (ROOT / "app" / "server.py").read_text(encoding="utf-8")
k = src.index("def _chat_mood")
assert "drop_style_rules_for(v)" in src[k:k + 1200], "_chat_mood doesn't clear style rules"
print("ok: 'Azis & Galena' vetoes ban Azis; chat mood clears rules against its style")
