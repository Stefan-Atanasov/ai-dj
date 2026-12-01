"""chooser.choose has ONE time budget for its LLM chain (12-01 review, verified: a hanging network cost 20 + 20 + 40 s
= 80 s inside the planning thread). Fake LLMs that hang until their timeout; the budget is shortened to 6 s here."""
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
import chooser  # noqa: E402

calls = []


def hang(prompt, n, timeout=20.0, system=None):
    calls.append(timeout)
    time.sleep(timeout)
    return None


chooser.ask_deepseek = hang
chooser.ask_sonnet = hang
chooser._prompt = lambda *a, **k: "prompt"
chooser.CHOOSE_BUDGET = 6.0
cands = [{"type": "intro_under_line", "score": 5.0}, {"type": "drum_handover", "score": 4.0}]
t0 = time.time()
c, why, src = chooser.choose({}, {}, cands, {})
dt = time.time() - t0
assert c is cands[0] and src == "score", (why, src)
assert len(calls) == 1 and dt < 6.5, f"choose took {dt:.1f}s with a 6 s budget (calls {calls})"
print(f"ok: gave up after {dt:.1f}s (LLM timeouts {[round(x, 1) for x in calls]}), planner's top pick")
