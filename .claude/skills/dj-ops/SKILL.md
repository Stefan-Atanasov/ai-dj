---
name: dj-ops
description: Run, health-check, debug and maintain the AI DJ in C:\AI-DJ (render-ahead player, request server, booth, Colab analysis conveyor, library data refresh). Use when starting/stopping the party, when music stops or sounds wrong, when the booth looks frozen, after new songs are downloaded or analysed, or before changing DJ code.
---

# AI DJ operations

Everything lives in `C:\AI-DJ`. Python: `C:\AI-DJ\.venv\Scripts\python.exe` (run scripts from `C:\AI-DJ\scripts`,
with `PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1`). Never print `.env`, cookies, or `data\booth_key.txt` contents.

## Architecture (one line each)
- `scripts\player.py`: **the DJ** (default). Plans the next song + transition while the current one plays, renders the transition from stems, checks it, plays gaplessly to the USB-C output (sounddevice WASAPI). Writes `data\state.json` every 1 s and `data\feed.jsonl`.
- `app\server.py`: guest request page `:8000/`, `/qr`, booth `/dj` (code once, then a cookie; `/booth?k=<key>` also works); writes `data\queue.json`, `data\control.json`, `data\requests.json`.
- AI queue: player's `forecaster` thread keeps 6 simulated picks in `data\forecast.json` (same planner + DeepSeek; `dj ai` lists them, `dj status` shows their ids). Booth edits: `/api/queue/add|move`, `/api/forecast/pin|skip` (skip -> `queue.json` skip list, never picked). `pick()` order: DJ `up_next` -> forecast head -> fresh planner pick.
- Booth "Mix out soon" = `skip_now` -> `plan_next(earliest=True)`: first voice-safe exit after now+3 s (+ ~15 s render/buffer), not instant.
- `scripts\autopilot.py`: old Mixxx mode (`start_party.ps1 -Mixxx`). Its `Planner` class is also the player's song picker.
- Analysis: Colab `colab\split.py` (Demucs stems, beat_this beats, LRCLIB, Whisper) → `scripts\colab_pull.py` (laptop conveyor: stems → `analyze_song.py` → `vad_pass.py` → `song_feats.py`).
- Per-song data: `data\stems\<id>\{vocals,drums,bass,other}.opus, beats.json, lrclib.json`, `data\analysis\<id>.json` (lyrics, voice map), `data\genius\<id>.json`, `data\song_feats.json`, `data\bpm_fix.json`.

## Start / stop
- Party: `powershell -ExecutionPolicy Bypass -File C:\AI-DJ\start_party.ps1 [-Conveyor]`. It closes Mixxx, starts the server window, prints guest/booth links, runs `player.py` in a restart loop (a restart resumes the same song).
- Only one DJ process at a time (player.py **or** autopilot.py); both writing state.json = chaos.
- Switch from Mixxx mode live: stop autopilot, fade Mixxx decks out (`mixxx_link.MixxxLink().ramp('[ChannelN]','volume',0,3000)`), then start player.py.
- Restarting player.py mid-song is safe (resume from state.json if < 20 s old). **But not during a transition**: the audio thread runs up to ~20 s ahead of the speakers (8 s buffer + 12 s clip lead), so restart only when state.json deck 1 is > 20 s into the song and the next exit is > 40 s away (wait for the `▶ <song>` feed line, then the `next:` line). Restarting inside the lead window cut a song near its end and opened with a fresh pick (2026-11-29 22:05). Since 2026-11-30 the player publishes committed transitions in state.json `tx` [{a, h, id, b_at}] and a restart within 15 s of (or after) the transition point resumes the NEXT song at its post-transition position. Killing the player also killed its child request analysis and left `data\analysis\<id>.lock` (retries skip it for 15 min); request analysis now runs detached. Restarting autopilot.py is safe only when `state.json` `armed_at` is null.

## Health check (in this order)
1. `C:\AI-DJ\dj status` (shows `UNDERRUNS n` when > 0) or: state.json `ts` within 2 s of now; `underruns` 0 **and `late` 0** (`underruns` = empty buffer only; `late` = PortAudio underflow flags; neither sees USB / Bluetooth faults, so 0 does not prove there was no stutter); feed shows `next: … rendered + checked in Ns` for each song. `dj ai` = the 6 planned picks.
2. Process alive: `Get-CimInstance Win32_Process -Filter "Name='python.exe'"` → `player.py`, `server.py`.
3. Stuck process → stack dump: `C:\AI-DJ\.venv\Scripts\py-spy.exe dump --pid <pid>` (use the Python312 child pid, not the venv launcher).
4. Booth banner "AUTOPILOT OFFLINE" = state.json not updated > 8 s → DJ process dead or stuck.
5. Logs: `data\player_live.log` (render checks per candidate), `data\autopilot_live.log`, `data\colab_pull.log`.

## Known failure modes (all hit live on 2026-11-29; fixed, don't reintroduce)
- **Mixxx `set_cues` seeks the deck** to place hotcues: never call it on a playing deck (made songs jump to their exit → safety cut).
- **Exit too close to the song end** (2 s) → blend runs out of audio → safety cut. Exits need ≥ 12 s after them.
- **Library BPM `b_lib` (librosa) is 4/3 or 3/4 off on ~60% of chalga songs.** `djcore.load_library` overlays `data\bpm_fix.json` (beat_this). Re-run `scripts\bpm_fix.py` after new Colab songs land.
- **LRCLIB lyrics aligned on the old stem-energy map** got offset −10 s and hid instrumental breaks → no exits. `vad_pass.py` realigns on Silero VAD (`lyrics.aligned == "vad"`). New songs get it automatically via the conveyor.
- **Mixxx window freezes** (100% CPU, not responding): decks play on, library loading dies. autopilot has a watchdog; the player doesn't need Mixxx at all.
- Mixxx sync with grids in different tempo families shifts tempo 15%; blended songs stayed at the synced tempo. (Mixxx mode only.)
- Safety cut left bass EQ at 0 (Mixxx mode only; fixed).
- **Variety rule forced cuts**: "never 3 of a kind" removed every smooth option, leaving only phrase_cut. Variety is now a 0.6 tie-breaker and never forces a cut; the player tries up to 3 other songs before accepting a cut-only pair (requests excepted).
- **Held notes / ad-libs after a line hid the best exits** (voice continues 0.3 s after the lyric line → exit refused, the 15 s break after it never tried). `plan.exits` now slides the exit past short voice tails that stop before the next line: 187/197 songs have a break/outro exit.
- **Player flutter**: emit() crossfaded every 0.5 s stream chunk (not just segment joins) → 20 ms lost twice a second, wobbly and ~4% fast. Crossfade only with `join=True` (first chunk of a body, rendered clips). Test: a sine streamed through emit() must come out sample-identical.
- **B's intro hidden by VAD padding** (fixed 2026-11-30): `entries()` checked for singing 0.1 s before the lyric timestamp, but VAD starts a line a few tenths early, so pre-roll came out 0.1 s and only phrase cuts were possible (47% of random pairs). `plan.line_onset` treats a VAD segment starting <= 1.5 s before the line as the line. Tempo-matched pairs with a smooth option: 44 -> 61 of 80. Test chain: data/renders/t_onset*.
- Popularity: `popularity.json` (YT Music song plays) matches the official video views (checked 2026-11-30 with title-matched search; an unmatched top-3 check falsely suggested 3-40x undercounts). `video_views.json` / `fetch_video_views.py` exist but add nothing; `build_tiers.py` takes max(ytm, video). Booth/LLM show 'hit · 28M views' (`autopilot.pop_label`), not 'tier -'.
- **Song-start entries** (2026-11-30, user: "the starting part is really good and you skipped it"): `plan.entries` adds kind `start` for songs with >= 8 s before the first line: B's first downbeat lands at the handover, A's instrumental tail fades, B's whole intro plays. +1.6 score; intro dips < 6 dB not penalised. Test chains: data/renders/t_start2*, t_prompt2*.
- **LLM prompts** (`chooser.py`): one `HOUSE_RULES` list (the host's own feedback, dated) feeds both the transition prompt (`SYSTEM`, structured candidates via `_cand`: type in words, A_leaves, B_enters incl. seconds skipped, overlap, dip, beatmatch) and the next-song prompt (`ORDER_SYSTEM`). Ranked priorities; candidate 1 = planner pick, keep unless clearly better; reasons must be musical (no 'planner'/numbers). Add new user feedback to HOUSE_RULES.
- **YouTube Most-replayed** (`fetch_heatmap.py` -> `data/heatmap.json`, `plan.replay`): per-song replay curve (first 5 s clipped: video-start artefact). Scoring: entry skipping B's first peak -1.0, start entry with a loved intro (intro/median >= 1.25) +0.8, A exit before A's first peak + 8 s -1.5; DeepSeek sees plays/SKIPS B's most-replayed part. YouTube rate-limits metadata after ~330 videos at 1.5 s spacing: fetch uses 4 s and stops after 8 errors in a row (re-run resumes and retries errors).
- Request statuses are derived on read in server.py (`derive_status`: now/next/queue/history); nothing writes "played" into requests.json.
- Python stdout to a pipe is block-buffered: always `PYTHONUNBUFFERED=1` for logs you want to read live.
- Bash heredocs with mixed quotes break on long patches: write patch scripts to the scratchpad and run them.

- Guest requests not in the library: `server.find_on_youtube` does a flat search of YouTube Music songs (then plain YouTube, 6 results, 90–480 s) with `data\ytm_cookies.txt` (Premium). It only accepts a title match: `match_score` >= 0.75, artist words removed, bracket text dropped, "A / B" title halves scored separately, transliteration-aware via `_loose`. Otherwise it fails with "send a link"; before 11-30 it took the first hit and downloaded wrong songs. Format order 774 (Opus 256) / 141 (AAC 256, both Premium) / 251 (Opus ~128-160) / 140, no re-encode, ~45 s request to queue. **Pasted links** (any youtube/m./youtu.be/shorts) go to the music.youtube.com page. If the video has no 256k stream (fan re-upload), `premium_version` finds the same recording as a YT Music song: every song-title word is in the upload title, length within 5 s, has 774/141. Fan-only uploads (mashups) stay as they are; 128k is all YouTube has for them. yt-dlp output is read as utf-8 (`_yt`): cp1252 crashed on Cyrillic titles. Tests: 20 cases in the session scratchpad `test_match.py`.
- **Mix out soon / skip** (`player.skip_now`) re-plans into the ALREADY ANNOUNCED next song (`prefer`). `plan_next` snapshots queue.json, and any request it tried but didn't use goes back to its lane (`restore_queue`). Before 11-30 evening, two guest requests vanished when the DJ skipped. Unanalysed requests (queued, playing or next) are analysed by `player.analyser`, ONE at a time: `.venv-gpu` `analyze_song.py --gpu` (DirectML, RX 6700S), then vad_pass + song_feats. Default `AIDJ_LOCAL_ANALYSIS=gpu`; log in `data/request_analysis.log`. CPU Demucs (`=1`) ran the laptop out of RAM on 11-29. Unanalysed songs play with a 6 s crossfade; Mix out soon on them fades within ~15 s.
- colab_pull (quiet mode): ONE analyze_song process, 2 threads, IDLE priority (`AIDJ_PRIORITY=idle`), ~5 s/song. Each loop it also re-finishes orphans (4 stems here, no analysis json, lock > 15 min old) and every 5 min copies library songs Colab has never seen (new guest requests) into `H:/My Drive/AI-DJ-colab/music/<id><ext>`. It also writes their artist and title into Drive `meta.json`, which split.py re-reads for unknown ids so LRCLIB works. `ALL_UPLOADED` is renamed `ALL_UPLOADED.off` while requests may still come; otherwise the notebook quits after 20 idle cycles.

- `data/blocklist.json` {ids, why, review}: songs the AI never picks (live/concert recordings from `scan_live.py`, AST AudioSet crowd tags in 4 windows + Spotify length; .venv-gpu, `AIDJ_THREADS=1` for a quiet laptop, ~9-15 s/song). Crowd in 2+ windows = live; crowd only at start/end = video intro/outro -> 'review', not blocked. Requests still play blocked songs.

## After new songs are analysed / downloaded
```
cd C:\AI-DJ\scripts
python vad_pass.py          # voice map + lyric realignment (incremental)
python bpm_fix.py           # real tempos from beat_this
python song_feats.py        # energy percentile, exits, intro
python fetch_popularity.py  # only after new downloads: YT Music plays (resumable)
python build_tiers.py       # only after new downloads (popularity tiers)
python fetch_heatmap.py     # only after new downloads: Most-replayed curves (slow, 11 s/song, resumable)
C:\AI-DJ\.venv-gpu\Scripts\python.exe scan_live.py   # new downloads: live/concert suspects -> add confirmed ids to data\blocklist.json by hand
```
Full pipeline for a fresh install: `SETUP.md` §4.
The player picks up newly ready songs at its next planning moment (no restart needed); `bpm_fix.json` and `library.json` changes need a player restart (safe, resumes).

## Testing without disturbing the party
- `python player.py --dry --n 4`: plan + render + check 4 transitions → `data\renders\p NN …wav`, no audio.
- `python render_chain.py --n 8 --tag t1`: chain of top-hit transitions → `data\renders\t1 …mp3` (send to the user's phone).
- `python eval_thinking.py --n 20`: DeepSeek thinking-level comparison (result 2026-11-29: low is best; LLM is a tie-breaker, judges agree barely above chance).

## Rules
- Don't restart reaped/background tasks unless asked; don't print secrets; the user's email is private.
- One Google account for Colab (no multi-account GPU stacking); no Claude account rotation for automated LLM calls (use an API key if Sonnet is ever wanted).
- Before changing transition logic, render a test chain and let the user listen; live bugs are only found on the speakers.

- 2026-11-30 afternoon: heatmap.json complete (833/1166 usable; 241 no graph, 92 video length differs). fetch_heatmap.py spaces requests 11 s (YouTube rate-limits after ~320 at 4 s). plan.candidates adds `-0.05 * max(0, 130 - play)`: a song entered late is not left before ~2:10 (6 -> 4 of 80 test pairs). Test mix: data/renders/t_replay ALL 8 transitions.mp3.
- 2026-11-30 evening: level is now -8 LUFS (was -14, 6 dB below the masters). `render_mix.song_gain` is the only gain (cache `data/loudness.json`; missing songs are measured on the fly); look-ahead `limiter` / `StreamLimiter`, ceiling 0.97, gain capped at peak + 3 dB. `check()` clipping threshold is 0.99. The old tanh soft clipper would have distorted at this level.
- 2026-11-30 18:38 outage: `stream_body` got a look-ahead buffer and hung at a planned exit. keep rounded to 0 samples, pos stayed < 1 sample short of end+XF, and buf was never drained, so position froze and underruns climbed. Fixed with a break on an empty y. `player.py --dry` does NOT run `stream_body`: after changing it, watch one real handover (underruns must not rise).
- 2026-11-30 evening, party safety + booth:
  - `watchdog.py` (psutil, ~30 MB) is started by start_party. Player frozen 4 s / state stale 6 s → kill; the loop restarts it, or the watchdog does after 4 s. Resume window is now 60 s (was 20). Server dead 5 s → restart. `data/party_off` = stand down.
  - Booth "✕ Not this one" → control `skip_next` → `player.skip_next` → `plan_next(avoid=...)` and adds the song to the queue skip list.
  - `djcore.file_lock`: timeout 45 s (was 5). A lock older than 10 s is broken ONLY if unlink succeeds; on Windows a live holder → PermissionError → wait. The player holds queue.json during Planner.pick (DeepSeek, 10–20 s), and the old code crashed booth actions.
  - Request analysis chain (`player.analyser`): GPU Demucs → `beats_local.py` (beat_this on CPU, ~10 s, .venv-gpu) → vad_pass → bpm_fix → song_feats. Whisper is Colab-only; it's only needed when LRCLIB has no lyrics, since the voice map already keeps transitions voice-safe.
  - Announce every player restart to the host before doing it: they listen live and can't tell a restart from a crash.
- 2026-11-30 late, code review fixes (tests: session scratchpad `test_review.py`, 14 checks):
  - `player.pick` runs `Planner.pick` (DeepSeek) on a COPY of queue.json outside its file lock, then commits only the removals (`pick_lock` serialises the player's own picks). Before, booth/guest edits froze for up to 30 s and the watchdog could kill the server. Server POST handlers are now sync-in-threadpool (`server.json_body`).
  - Booth skips go through `_run_skip`: one at a time; `_too_late()` refuses while the speakers are still on the old song but `self.cur` is already the next one (the handover window: Mix out soon planned B -> B before). A skip that cancelled the background plan and failed restarts `_plan_bg`.
  - Any rendered plan that won't play goes through `_discard`, which puts its request back (`self.taken`). At startup `_reconcile_requests` re-queues requests that say queued/next but are in no lane and weren't played (restart mid-planning).
  - Emergency path (no transition in time) uses `_quick_pick`: up_next head / AI queue head / random ready, no DeepSeek, no lock wait. `fade_plan` returns None rather than an exit in the past or silence from a stale length.
  - `render_mix.render_plan`: the rest of B now continues from `b_start + (L - shift/SR) * tempo_b`. fine_align's ±70 ms shift made B jump 23-70 ms at the seam after EVERY beat-matched blend; now 0.0 ms.
  - Library writes: `save_library` uses a per-process temp name inside the lock. tag_library and upgrade_lowq2 hold `file_lock(LIBRARY_EDIT)` for the whole read-modify-save: two requests at once got the same id. `tag_library --only` writes tags only to its own files and ranks energy against the whole cache (requests always got e = 0.0). The player ignores a library.json with < 80% of its songs.
  - Loudness and gain caches are keyed by file path: a swapped (256k) file is re-measured. `stream_body` re-reads the library if the file vanished.
  - Single live player: named mutex `Local\AIDJ_player_live`. ABOVE_NORMAL process priority (ffmpeg children stay normal; it silently failed until the 11-30 22:00 fix, see the stutter note). GPU analyses (player requests and upgrade_lowq2) take `file_lock(data/gpu_analysis)`.
  - upgrade_lowq2 checks busy again right before the swap (decks, next, AI queue head, up_next). Drop-in only within 10 ms. A shift over 3 s needs a match of 5. After a swap it runs `refresh_tags` (tag_library --only --no-llm + heatmap shift). `lowq_fixup.py` did this for the 11-30 run.
- Transition recipes (`render_mix.RECIPES_*`, `apply_recipe`, `sweep`): classic / filter / drums_first / staggered / long. `player.pick_recipe` rotates them (never one of the last 2) behind `AIDJ_RECIPES=1`, OFF until the host approves the A/B set `data/renders/rx NN *.mp3` (+ rx.txt; `ab_recipes.py [--drum]`). A recipe that fails `check()` falls back to classic.
- **DJ brief** (2026-11-30, `scripts/dj_brief.py`, `data/dj_brief.json`): the host's live instructions, with expiry.
  - **Booth "💬 Tell the DJ"** (`POST /api/booth/chat {text}`) → DeepSeek (`dj_brief.CHAT_SYSTEM`, same settings as chooser, ~1-3 s) → actions run by server.py:
    - queue songs (`_chat_queue`: artist → that artist's best-fitting songs not played tonight; ready > popular > close tempo; respects bans and the blocklist);
    - ban / avoid / prefer an artist, song, style (C W K R L P) or era for N minutes;
    - a timed mood change (`kind: mood` with `prev`; `dj_brief.tick()` in player.forecaster switches back unless the DJ changed the mood by hand; the booth mood select drops timed moods);
    - clear rules; free-text notes.
    The reply lists what was actually done. Rules show as pills under the chat; ✕ on a pill → `/api/booth/brief/clear`.
  - **✕ learning** (`player.skip_next` → daemon thread `dj_brief.learn_from_veto`):
    - the same lead artist vetoed twice tonight → banned tonight (no LLM);
    - otherwise DeepSeek may propose a rule, but code caps the first veto at "avoid ≤ 30 min" and drops rules that don't describe the vetoed song. Booth feed: "✕ learned: …".
  - **Who obeys it:** `Planner.pick` (AI picks only; requests / up_next / soon never filtered). Bans filter the pool; avoid/prefer nudge the ranking −4/+3; `brief_lines()` go to the ORDER prompt as `night.dj_brief` ("follow it"). The forecaster re-plans the whole AI queue when the file changes. `player.pick` skips banned AI-queue items.
  - Tests: session scratchpad `test_brief.py` (31 checks, real DeepSeek, temp files).
- 2026-11-30 night, DJ moves (`render_mix`): `echo_out` and `roll` for phrase_cut and drum_handover; `loop_out` for blends. They're in the AIDJ_RECIPES rotation, which stays OFF until the host approves `data/renders/fxc*` / `fx*` (`ab_fx.py`: a realistic night from the planner, `--types`, `--only`).
  - `echo_out`: A's last beat goes into a 3/4-beat echo (1/2 above 120 bpm, 1 below 90), feedback 0.55, repeats darken. A's vocal is in the echo only if B doesn't sing during the tail.
  - `roll`: A's first bar after its line (drums + melody) rolls 1, 1, 1/2, 1/2, 1/4, 1/4 then 4×1/8 beat with a rising high-pass; B drops one bar later, and `pos` accounts for that delay.
  - `loop_out`: the first bar after A's line loops (2 bars when there's room) under B, thinning out with a high-pass.
  - Seams use 3–8 ms equal-power crossfades.
  - Loops and rolls never use A's vocal stem, which also carries shouts, reverb and clarinet/zurna after the line.
  - `player.check(local=RECIPES)` measures the level hole only around the transition, against min(A before, B after). The old whole-clip check rejected 6 of 40 good planner pairs for a quiet verse of B later on.
  - A realistic night is about 70% blends, 25% cuts and 5% drum handovers.
- 2026-11-30 ~20:40, host rules for song choice:
  - **Bulgarian only** for AI picks. Songs flagged `foreign` (Serbian/Balkan/Greek, 35) play only while a chat "prefer style F" rule is active ("play some Serbian" / "no more serbian"; `dj_brief.foreign_ok`), or as requests / DJ queue.
  - WhiteGirl Pop (bucket P, 32 English pop songs) plays only in that mood and never leaks out of it.
  - Auto Wave blocks are each at least 10 songs (~35 min). The Balkan block and the 5-song Kyuchek run / Peak hops are gone. `Planner.__init__` remaps `wave_i` by `cur_block` name after a BLOCKS edit.
  - Block changes open with a BRIDGE song: `flow()` keeps energy/tempo continuity at block changes (energy drop allowed down to the block target + 0.08, weight 16; tempo gap 10% free). Inside a run, a drop beyond 0.15 costs 8/unit (was 4 beyond 0.25). Over 3 simulated nights, energy drops > 0.2 went 85 -> 71, and at block changes 15/30 -> 9/30. A chooser HOUSE_RULES line covers the same ("Ko si ti" after a mashup).
  - Fallback picks (`mood_pool`: emergency `_quick_pick` and "planner failed") follow the booth mood / block. Before, a restart's emergency pick played a random 2000s kyuchek in Modern Club.
  - Hurry mode: when < 75 s of the song are left (resume after a restart near the end), plan without DeepSeek and accept cuts (~1 s instead of > 50 s → plain fade). A resumed song may be left after 4 s (was 25).
- 2026-11-30 ~21:00, host verdict on the fx set (echo_out / roll / loop_out): "kinda suck … cutting flow too fast, forced". They stay OFF (AIDJ_RECIPES unset). Changes since:
  - `render_mix.quiet_start`: a phrase_cut never starts B mid-word. "Грешна си" started 0.5 s into the singer's word because its LRCLIB timestamp was late. B now starts on the latest quiet moment ≤ 1 s before, or the candidate is rejected (ValueError → next candidate).
  - `render_mix.breath_bars` (`c["breath_bars"]`, unused live): extra instrumental bars between A's last line and B's first line. It rarely applies, because most blends are "start" entries whose whole intro already plays after A's line.
  - `player._plan_next`: before accepting a pair with no blend (only phrase_cut / drum_handover), it tries up to 8 songs (was 3, cuts only). Retries use fast picks without DeepSeek. As a fallback, a drum handover beats a cut. Simulated: 9/60 first picks can't blend, and 5 of them have a blendable alternative.
  - WhiteGirl Pop: the 11-29 sync was rate-limited after 33 of 160 songs. It is re-running with `--threads 1`, then `import_folder.py --dir C:\Music\Chalga\WhiteGirl` (tag with DeepSeek + local GPU analysis per song; the player picks the songs up live).
- 2026-11-30 ~21:15, booth fixes:
  - **"server unreachable" toast:** fired on ONE failed 1.5 s poll, so any phone Wi-Fi blip or tab wake-up triggered it, while the server answered in 20 ms. The `WinError 10054` lines in server_live.err are those phone-side drops and are harmless. Now: a 6 s fetch timeout, no overlapping polls, the toast only after 4 failures in a row (~6 s), "✓ back online" afterwards, a page JS error shown as "page error", and a re-poll when the tab wakes. Guest page: "няма връзка" only after 3 failures.
  - **Mood switch acts at once:** `refill_forecast` with `fc_full` (mood/brief change) picks without DeepSeek, ~0.2–4 s instead of ~90 s. `pick()` skips AI-queue items that don't fit a bucket mood. The publisher calls `mood_replan` ~2.5 s after a switch: if NEXT doesn't fit the new bucket and ≥ 20 s are left, it re-plans that slot (like "Not this one", but no veto or learning; requests / DJ picks stay).
  - **Volume:** the booth Now-playing card has − / slider / + / mute = the Windows master volume of the default output (pycaw in the server, `POST /api/booth/volume {level|delta|mute}`, booth key). `/api/state` carries `volume`. The player plays to the default device, so switching the Windows default speaker moves both.
- 2026-11-30 ~21:30, botched audio + requests:
  - `quality_scan.py [--ids …] [--dir …]` → data/quality_scan.json per id: `cut` = highest real frequency (good files 19–20 kHz; a muffled upload is a brick wall at 8–15 kHz), `wall`, `clip` (clipped runs/min), `kbps`. 11-30 full scan: 1158 clean, 10 below 15 kHz, 8 at 15–16. Two clipping outliers: "Bomba si" 16.7k/min and "Бели нощи" 6.2k/min (loud masters are ~1–3k).
  - `autopilot.muffled_ids()`: songs with cut < 14.5 kHz and wall ≥ 20 dB are not AI picks (requests / DJ picks still play). Re-read when quality_scan.json changes.
  - `upgrade_lowq2.py --ids` takes those songs at any bitrate. The new file must sound better (cut ≥ old + 1.5 kHz and ≥ 17 kHz, or a 256k with the same cut), and format 251 is allowed. For a muffled old file a different edit is a "replace": full re-analysis, and the heatmap/structure entries are dropped. Hangover (12 kHz, 3:52 edit) → official 4:05, 251k.
  - Guest requests: blocked only while the song is among the last `REPLAY_SONGS` = 12 plays (was 60). The guest sees "try again in N songs".
- 2026-11-30 ~22:00, booth/guest after the UI audit:
  - **Booth address:** `/dj` + code (data/booth_key.txt) → a 30-day `dj_key` cookie. `require_key` accepts the query, the header or the cookie. Startup prints `/dj`, never the code.
  - **Guest requests:** max 2 waiting per phone; one per `REQ_EVERY` = 3 songs; the same phone's queue items are ≥ 3 apart via `at` (`who` = ip).
  - **Booth JS:** POSTs abort after 8 s. Polls are not blocked by a stuck action and drop stale responses. The "📶 can't reach the laptop" banner is separate from "autopilot offline". ✕ / a mood switch show "⏳ re-planning…" and ✕ stays locked until state.next changes. The list is rebuilt only when it changed, taps within 400 ms of an action are ignored, and the volume slider has its own row.
  - **Guest JS:** a request clears the input only when accepted; network errors toast; the poll has a 5 s abort and no overlap.
  - **Server:** the pycaw endpoint is cached per thread (GetSpeakers 60–110 ms → 0.05 ms) with a 5 s volume cache. `load_library` is cached by the mtimes of library/tiers/bpm_fix. Search tokens are cached. Gzip is on (state 9.3 → 3.2 KB). `upgrade_lowq2` survives yt-dlp "null".
  - **Restart the server with `scripts/restart_server.py`:** kill + start at once, ~2 s. The watchdog alone needs 10–15 s.
- 2026-11-30 ~22:00, song-choice audit fixes. The server part is live; **the player part needs a player restart (pending at 22:05, until the AIDJ_TX2 builder is done)**:
  - `autopilot.mood_fits(t, mood)` is the one mood predicate for the planner, AI queue, `mood_replan`, `mood_pool` and `_quick_pick`. C = no kyuchek feel and no 1980s–2000s. P = English only (data/lang.json, `lang_tag.py`). In 40 simulated C picks: 0 off-mood.
  - Peak has no kyuchek feel; Peak 2 has no old or slow kyuchek. Moods use an anthem every 3rd song (was 2nd), and only if its energy is within 0.35 of the current song.
  - ✕ learning checks the mood at the veto, the mood now, and the Auto block. Picking a mood drops avoid/ban style rules against it (`drop_style_rules_for`).
  - `_requeue_fc`: AI-queue songs tried but not used go back to the front (dropped after 3 slots). `check()` is always local.
  - `import_folder.py` ends with `lang_tag.py` + `quality_scan.py --ids`.
- `web_tags.py`: DeepSeek built-in web search (`tools: [{"type": "deepseek_web_search"}]`, `deepseek-flash`; no `response_format`; searches free since 2026-11-18, tokens ~$0.0012 per song off-peak). It writes data/web_tags.json, PROPOSALS only. 8-song pilot: years and sources look useful. Style and language need care: it called "6 bez 10" not kyuchek and "Djeale" Spanish pop. Never take `kyuchek_feel` from it (it can't hear the beat).
- `restart_server.py` first matched ANY process mentioning app/server.py and killed the calling shell. It now matches only `python*` processes whose command line ends in `app\server.py`.
- Muffled songs: 8 of the 10 below 15 kHz now have better files. Still open: "Бял мерцедес" and "Dubai kuchek" (no better upload) and "Bomba si" (clipped; the only 256k version is a different recording). Hangover, "Ще те хапят комари" and "6 bez 10" were `replace` swaps, matched by title/length and NOT by audio: check them by ear. Originals are in data/lowq_backup.
- 2026-11-30 ~22:00, host heard a short stutter in "Starships" (mood P). **Cause not proven.**
  - Checked just after: CPU 10-18%, DPC / interrupts 0%, no audio / USB / Bluetooth errors in the System log, `underruns` 0. Around that time the web_tags job, the WhiteGirl download and the AIDJ_TX2 builder's offline tests were running.
  - **Priority bug:** `windll.kernel32.SetPriorityClass(GetCurrentProcess(), …)` fails silently on 64-bit (the untyped handle is cut to 32 bits). The player ran at NORMAL, and so did quality_scan and upgrade_lowq2, which were thought to be below normal. Use `djcore.set_priority()`, which prints failures. Verify from outside: `(Get-Process -Id <pid>).PriorityClass`.
  - The running player and jobs were corrected from outside, no restart. Like any restart, a watchdog restart loads the fixed code.
  - **Blind spot:** `Output._cb` ignored PortAudio's status, so a late callback with a full buffer (e.g. the GIL held by a render) was never counted. The new `late` in state.json plus "! HH:MM:SS audio stutter" in player_live.log start with the next player restart. Earlier "0 underruns" / "0 dropouts" results do not rule out stutter.
  - If it happens again: note the time, then check the log line, what was running and the output device (USB-C adapter / Bluetooth). Pause background jobs first.
- Any edit to `djcore.py` affects the player, server and watchdog at their next start: import-test it right away (`python -c "import player"`). py_compile misses a missing import (11-30: `sys`).
