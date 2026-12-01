# Maintaining the AI DJ

How to change things without breaking a party, and how to keep the docs useful and cheap to read.

## Which doc holds what
| File | Read when | Holds |
|---|---|---|
| `CLAUDE.md` | **auto-loaded in every Claude session** | What the DJ does now, commands, house rules, live-work rules. Keep it under ~16 KB: every byte is paid for in every session. |
| `.claude/skills/dj-ops/SKILL.md` | loaded on demand (ops, debugging) | Architecture, start/stop, health check, known failure modes, where to look. |
| `docs/NEXT.md` | **first, in every new session** | Handoff: running or unfinished work, the host's wishes, switches, open items. |
| `docs/HISTORY.md` | **grep, never read whole** | Dated "what changed and why", with the host's feedback and test results. |
| `PLAN_transitions.md` | before transition work | Transition design and the listening-test rules. |
| `docs/SCRIPTS.md` | finding a script | Generated one-line index (`python scripts/gen_scripts_index.py`). |
| `SETUP.md` | fresh install, adding songs | Install, keys, network, sound, the song pipeline, Colab. |
| `README.md` | GitHub visitors | What it is, screenshots, links. |

**When you change behaviour:** in the same commit, (1) fix the lines in CLAUDE.md / the skill that describe it, so they are never stale; (2) add a dated entry at the end of `docs/HISTORY.md` (why, the host's words, how it was tested); (3) update or remove the item in `docs/NEXT.md`.

## Token-cheap habits (for Claude sessions)
- Status: `C:\AI-DJ\dj status`, `dj ai`, `dj feed 10`. Don't open state.json.
- Never Read library.json, state.json, heatmap.json, forecast.json, web_tags.json or rhythm.json whole: use a 3-line Python snippet.
- Logs: `tail -40`, or grep for a song / a time. Logs aren't in git.
- History: `grep -n <name> docs/HISTORY.md`.
- Hand long research or builds to one subagent with a clear brief and the hard rules below. Its report isn't the host's approval.

## Changing code safely
1. **Small fix:** edit with the Write/Edit tools (not shell heredocs: `\\` turns into `\`), run `python tests\run_all.py`, then commit.
2. **Anything the host will hear** (transitions, levels, song choice style): build it behind an `AIDJ_*` flag that defaults to off. Render A/B MP3s (`render_chain.py`, `ab_*.py`), send them, and switch it on only after the host approves by ear.
3. **djcore.py** is shared by the player, server and watchdog: `python -c "import player"` and `import server` after every edit.
4. **Restarts:** say "restarting the player now" first. Server: `python scripts\restart_server.py` (~2 s, music unaffected). Player: kill the `scripts\player.py` processes; the watchdog restarts it within ~5 s and it resumes the song. Check with `dj status` and `dj feed 5` that the next song gets planned. A restart with < 75 s left in a song gives a quick plan (normal).
5. Add a test to `tests/` for every bug fixed live (temp copies of queue/control/state, never the live files). Put a one-line docstring at the top.

## Feature flags (environment variables, some also as a file)
A switch file in `data\` does the same as its env var, survives watchdog restarts and isn't in git. Current state: `docs/NEXT.md`. Changes need a player restart (tag overrides: the server too).

| Flag | Default | What |
|---|---|---|
| `AIDJ_TX2=1` or `data\tx2_on` | off in code, **on at the party PC since 11-30** (host asked; A/B MP3s not heard yet) | Transitions v2: longer blends, drift cap, key-aware melody swap, vocal-out blend. |
| `AIDJ_BLENDMAP=1` or `data\blendmap_on` | off | Unfinished, unreviewed and uncommitted: blend-aware song choice (docs/NEXT.md, item 2). |
| `AIDJ_REACH=1` or `data\reach_on` | **on** (12-01, host liked the A/B) | Uncommitted: drop entries into B that leave B no usable exit of its own (late entry -> quick plan -> cut/crossfade); never turns a blend into a cut. `tests/test_reach.py`. |
| `AIDJ_CROWD=1` or `data\crowd_on` | off | Uncommitted (12-01): a transition that leaves A right after applause / crowd noise, or enters B on it, costs 2.0 (`data\crowd_map.json` from `scan_crowd.py`). `tests/test_crowd.py`. |
| `AIDJ_STYLE=1` or `data\style_on` | **on** (12-01, host: "on better") | Uncommitted (12-01): the next song gets up to +-3 points for sounding like (or unlike) the current one (`stylesim.py`, AST fingerprint `data\style_emb.npz` from `scan_style.py`); DeepSeek's shortlist says "sounds close to / different from". `tests/test_style.py`. |
| `AIDJ_ENERGY2=1` or `data\energy2_on` | **on** (12-01, host by ear: "more accurate") | `song_feats.finalize` energy = E2: drums 0.3, loudness 0.3, 'other' stem articulation 0.2, vocal articulation 0.1, groove 0.1, no tempo term (`texture.py`, stored per song as `tex`). v1 and E2 are both kept (`energy_v1`, `energy_e2`); flipping the switch needs `python song_feats.py`. `tests/test_energy2.py`. |
| `AIDJ_RECIPES` | off | fx recipes (echo_out, roll, loop_out). Rejected by the host on 11-30: "forced". |
| `AIDJ_TAG_OVERRIDES=1` or `data\tag_overrides_on` | off in code, **on at the party PC since 11-30** | Apply data/tag_overrides.json (web-checked era fixes) in `load_library`. |
| `AIDJ_LOCAL_ANALYSIS` | `gpu` | How request songs are analysed: `gpu` (DirectML), `1` (CPU, runs out of RAM), `0` (off). |
| `AIDJ_PRIORITY` | normal | `idle` for background analysis jobs. |

## Git (public repo, MIT)
- https://github.com/Stefan-Atanasov/ai-dj. Commits are under the host's name and GitHub noreply email (repo-local `git config`), **with no Claude co-author lines** (the host's rule).
- One-time per clone: `git config core.hooksPath .githooks`. The pre-push hook runs `tests/check_repo.py`, which blocks secrets, the booth code, `.env` values, email addresses, lyrics (`data/analysis/`), audio, guest data, and files over 10 MB.
- Commit small, one topic each, with an imperative subject ("Booth: song search above the DJ chat").
- `main` is what the party runs. Big experiments go on a branch; merge after the A/B approval.
- After a good party, tag it: `git tag party-YYYY-MM-DD && git push --tags`. That gives a known-good state to go back to.
- Library data (library.json, tiers, bpm_fix, heatmap, quality_scan…) is in git, so library changes show up as diffs. Live state (state/queue/control/requests/feed/brief) is not.

## LLMs for offline jobs
- **Bulk jobs (per-song lookups, tagging, checks): M365 Copilot `gpt-6.1-sol`** via `scripts/copilot_llm.py` (host 12-01). The proxy lives outside the repo (`C:\Users\stefa\src\m365-copilot-proxy`, `start-proxy.ps1`, signed in with the host's work account). It paces itself: the account allows ~100 turns, refilled ~1.6/min, and overrunning it blocks the account for ~1 h. `claude-sonnet-5` is the unmetered backup; never gpt-6.2-sol / Sonnet 5.5 / Opus in bulk (small daily quotas).
- Answers can drift to another song by the same artist: make the model echo the title and compare. Discogs is blocked. Web sites say "поп-фолк / чалга" for nearly everything: no style or kyuchek tags from the web.
- DeepSeek: live playing only (small balance).

## Dependencies
`requirements.txt` (.venv) and `requirements-gpu.txt` (.venv-gpu) pin the top-level packages. Refresh both after installing or upgrading anything: `python -m pip list --not-required --format=freeze`. yt-dlp needs updating every few weeks (`pip install -U yt-dlp`) when YouTube changes; run `tests\run_all.py --net` afterwards.

## Screenshots
`python scripts\make_screenshots.py` (server running) re-renders `docs/img/*.png` from made-up demo data, never live guest data. Redo them after visible UI changes.
