# Next session: start here (updated 2026-11-30 23:48)

Remove finished items. The reasons behind past changes are in docs/HISTORY.md (grep it, don't read it whole).

## First: check what is still running
`C:\AI-DJ\dj status`, `git status --short`, then list the running python processes (music, watchdog and server run on their own). **If the old Claude session is still open, its WhiteGirl import may still be running: don't start a second copy.** The blend-map agent finished at 23:46 with an incomplete report, and none of its jobs are running.

**0. Rebuild two lost data files, after the party.** At 21:27 on 11-30 a bug wiped `data\heatmap.json` (YouTube Most replayed, 833 songs) and `data\structure.json` (chorus ends). No older copy was found in the project, git, Temp, OneDrive, Documents, Desktop or the Drive folder. The bug is fixed and both files are `{}` now.
- **heatmap.json:** the live player has had no Most-replayed scoring (where to enter and leave a song) since its 21:31 restart. How much that hurt the transitions is unmeasured. Rebuild from `scripts\`: `..\.venv\Scripts\python.exe fetch_heatmap.py` (about 3.7 h at 11 s per song, resumable). **Not during a party:** if YouTube rate-limits the laptop, guest song downloads could fail. Then restart the player (it reads the file once, after it starts) and check that `plan.replay` returns data for roughly 830 songs.
- **structure.json:** only the old Mixxx mode and an offline render tool use it. Rebuild: `structure.py --workers 2` (the last full run did about 1 song per second; uses the CPU).
- **Then** rebuild the blend map and repeat its key simulations (item 2): they were made without this data.

**1. WhiteGirl import.** It may have stopped with the old session (39 of 91 done at 23:43, about 100 s per song). Progress: `data\import_folder.log`.
- Only if no `import_folder.py` process is running, start it from `scripts\` in the background. It resumes by itself:
  `..\.venv\Scripts\python.exe import_folder.py --dir C:\Music\Chalga\WhiteGirl --llm deepseek`
- Songs without a language tag count as English (91 of 123 at 23:30). A re-run tags them first (`lang_tag.py`: a few small DeepSeek calls). An import started before 23:40 only does it at the end.
- Then check that non-English songs (Gasolina, Danza Kuduro, Ai Se Eu Te Pego...) are not `en` in `data\lang.json`. The resume logic has only been dry-run.

**2. Blend-aware song choice (WIP, OFF).** The agent has stopped and its work is incomplete; keep the switch off.
- Read `data\wip_blend\HANDOFF.md` first (root causes with numbers, every change, remaining steps). At 23:44 the blend map was complete (1,233 songs; 14 new and 1 changed song need an update run). `prove_off.py` and `sim.py off` were stopped at 23:45 after about 7 min without output: **not run**. The draft `test_blendmap.py` and `late.py` have no results either. There are no MP3s or tuned weights yet, and the code hasn't been reviewed. The full test suite passed at 23:38 and about 23:41 with this code on disk and the switch off; `blend_map.py` was edited around then, and the switched-on path is untested. Its scripts (sim, proofs, tests) are in `data\wip_blend\`. `uncommitted.patch` there (tracked files) and `blend_map.snapshot.py` are snapshots from about 23:45; the files on disk may be newer.
- Its uncommitted work: `scripts\autopilot.py`, `player.py`, `plan.py`, `blend_map.py`, `data\blend_map.json`. **Don't discard or commit it unreviewed.** The live player started at 23:22:19: it runs the agent's `plan.py` edit (switch off), but not its later `player.py` edit (23:24) or its `autopilot.py` edits. **The next player restart, including an automatic one after a crash, loads them**, with the switch off. That path isn't proven identical yet, so **do this first:** run `prove_off.py`, or take the agent's edits out until it has been run. To take them out, first save a fresh `git diff` of the three files, then restore them from `data/{autopilot,plan,player}.py.bak-blend` (the agent says these match commit b1b9974; check with git). Changing `plan.py` forces a full map rebuild (about 20 min). The watchdog loads whatever is on disk, so check `python -c "import player"` first.
- **Strongest findings so far (offline, without heatmap data):** 24 % of first picks couldn't blend (79 of 327: 17 % drum handover, 6 % cut, 1 % nothing); tempo or feel mismatch explains 82 % of those. Second lead, **not tested** (`late.py`): a late entry into a song can leave it no usable exit, so the next plan is a rushed "quick plan" that accepts cuts. DeepSeek's influence on song choice and the 3x anchor weight are unmeasured.
- Goal: know up front which songs mix well, so the song choice and Up next favour them. It also covers the 3x popularity weight in anchor slots, era jumps and energy crashes.
- Before switching on (`data\blendmap_on`): prove off = identical to now, simulate nights (cuts, hits, variety, era jumps, energy crashes), run all tests, get an independent review, rebuild the map once the heatmap is back (the agent says that since 23:42 each song's key includes its heatmap data, so the normal build command redoes the changed songs; check this), and let the host hear the before/after MP3s (`data\renders\bm NN ...`).

## Host wishes
**3. Research a "Most popular" vibe (not started).** The host wants to change the vibe by hand, with the same kind of options as now, and is considering a "most popular" category. They asked for research first.
- Sources to compare: Spotify Top 50 Bulgaria and other Top 50 lists, Apple Music / YouTube / Shazam charts for Bulgaria, and the tracklists of popular online chalga mixes. Check for each: is it still available, free, usable without a login, allowed by its terms, how often it updates, and how much of it is in our library?
- We already have: `data\popularity.json` (YouTube Music plays), `data\video_views.json`, `build_tiers.py`, `data\heatmap.json`. Popular now and all-time hits are different things.
- Bring the host a short recommendation and these choices: chalga only or foreign hits too (today foreign songs play only on request and WhiteGirl only in its own mood)? Current charts, all-time hits or a mix? Download missing chart songs? It still has to mix well and keep the energy and era flow.
- **No clock schedule** (dropped by the host: "Mby i do it myself changing vibe"). A typical night, for context only: WhiteGirl from 20:00-21:00, chalga from 22:30-23:00, party hard until about 03:00, then calmer but still a party.
- **Open question: Close in Auto.** The wind-down block comes every 94 songs (about 4 h), next at about 03:10 tonight if Auto keeps running. A manual mood pauses that countdown (`Planner.advance`). After Close's 10 songs, Auto goes back to Build, so the energy rises again. The host hasn't decided whether to take Close out of Auto.
- The manual L mood (LateNight) doesn't have Close's retro and minimum-energy limits.

**4. Category check (nothing changed yet).** Bucket `m` and kyuchek feel `v` come from an LLM (artist, title, bpm / energy hints), never from listening. There is no trusted style truth set.
- Measured energy: C median 0.52 vs W 0.53, so it doesn't support that split. 66 suspects: 52 C songs < 0.15 and 14 L songs > 0.7; for 18 of them the web check also gives another style. That isn't proof: the energy score can be wrong too. Script: `data\wip_tools\cat_check.py`.
- Not usable as truth: DeepSeek's web style (C for 84 % of the non-P songs, incl. 224 of 250 K) and iTunes / Deezer genres (20-song pilot: nearly all "Pop"). Gemini: the pricing page lists free input for two Flash-Lite models (audio not tested), free-plan data is used to improve Google's products, and the daily limits only show in the account. **Uploading audio anywhere needs the host's OK.**
- Proposal, waiting for the host's OK: a local listening model (MERT / CLAP embeddings) plus about 60 songs labelled by the host on a simple page, scored on held-out labels. Only after the party and the import (GPU, CPU, model download).

**5. Still to be judged by ear:** transitions v2 (A/B MP3s `data\renders\tx2 NN before|after ...`; pairs 01 / 05 have bigger level dips; the 2-bar pre-roll cap can skip a loved intro's first bars), and the swapped files Hangover, "Ще те хапят комари" and "6 bez 10" (matched by title / length, not by sound; originals in `data\lowq_backup`).

## Switches on now (files in `data\`, not in git)
- `tx2_on`: transitions v2. Off = delete the file and restart the player.
- `tag_overrides_on`: 296 web-checked era fixes. Off = delete the file and restart the player and the server. `python scripts\web_tags.py --report` lists more proposals; never use its style or kyuchek answers.
- New transition sound still needs the host's OK. They asked for TX2 to be switched on before hearing the A/B MP3s, and those were made before the 3 review fixes (not sent yet: re-render the "after" files or say so).
- Off: `blendmap_on` (WIP) and `AIDJ_RECIPES` (effects, rejected by the host).

## Smaller open items
- **DeepSeek is for live playing only** (host, 11-30, small balance): no bulk tagging, and check the balance before any job that uses it. The import's few small calls are the exception.
- **Stutter at ~21:58:** cause not found. Watch `late` in state.json and "audio stutter" in `player_live.log`.
- **Song choice:**
  - `lead()` misses featured artists; duplicate songs under two spellings.
  - Free-text requests skip the 12-song replay rule; ~20 phantom history entries from before 11-30.
  - Welcome and the kyuchek blocks can still pick 2000s songs.
- **Guest limits:** possible bug, requests left from an earlier night can make the songs-since count negative and block a phone.
- **Muffled or clipped, no better upload found:** "Бял мерцедес", "Dubai kuchek"; "Bomba si" and "Бели нощи" are clipped.
- **Tags:** 188 songs weren't finished in the v2 web check and keep their current tags (don't finish them with DeepSeek). About 234 of the year fixes (2010s vs 2020s) weren't double-checked.
- **Docs:** regenerate `docs/SCRIPTS.md` (`python scripts/gen_scripts_index.py`) once the agent's files are reviewed.
- **Booth:** it guesses when a mood switch has landed (15-25 s timer); the player could publish it.
- **Not written yet:** `scripts\restart_player.py` and `dj health`.
- **GitHub:** the first commit (made on the website) shows the host's private email. Fixing it needs a force-push: only if the host says so.
