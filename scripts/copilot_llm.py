"""Bulk LLM calls through the host's M365 Copilot proxy (host 12-01: "if there is any bulk stuff like this and
calls we can just call copilot 6.1"). DeepSeek stays for live playing only.

The proxy: C:\\Users\\stefa\\src\\m365-copilot-proxy\\start-proxy.ps1 (OpenAI-compatible, 127.0.0.1:4143, signed in
with the host's work account; it paces itself against the account's throttle: ~100 turns, refilled ~1.6/min, so
a 1,300-song job takes ~14 h). gpt-6.1-sol and claude-sonnet-5 are unmetered and search the web (Bing) on their
own in one turn. Never use gpt-6.2-sol / claude-sonnet-5.5 / claude-opus for bulk: small daily quotas.

Checked 12-01: answers can drift to ANOTHER song by the same artist (asked about 'Мерцедес', quoted 'Ку Ку'), Discogs
pages are blocked, and web sites call almost everything 'поп-фолк / чалга' (never use them for kyuchek/style).
So ask for checkable facts, make the model echo the title it answered about, and compare it with the request.

  from copilot_llm import ask, up
  if up(): text = ask("Search the web: ... Answer as JSON ...")"""
from __future__ import annotations

import json
import urllib.request

URL = "http://127.0.0.1:4143/v1"
MODEL = "gpt-6.1-sol"


def up(timeout: float = 3.0) -> bool:
    """Is the proxy running (and signed in)?"""
    try:
        with urllib.request.urlopen(f"{URL}/models", timeout=timeout) as r:
            return r.status == 200
    except OSError:
        return False


def ask(prompt: str, model: str = MODEL, system: str | None = None, timeout: float = 900.0) -> str:
    """One turn. The timeout is long because the proxy may hold a request while the throttle budget refills."""
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    req = urllib.request.Request(f"{URL}/chat/completions", data=json.dumps({"model": model, "messages": msgs}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d["choices"][0]["message"]["content"]


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print("proxy up" if up() else "proxy DOWN: start C:\\Users\\stefa\\src\\m365-copilot-proxy\\start-proxy.ps1")
    if len(sys.argv) > 1 and up():
        print(ask(" ".join(sys.argv[1:])))
