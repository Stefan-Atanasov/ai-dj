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
- Restarting player.py mid-song is safe (resume from state.json if < 60 s old). Use `scripts\restart_server.py` for the server; for the player see MAINTAINING.md. **But not during a transition**: the audio thread runs up to ~20 s ahead of the speakers (8 s buffer + 12 s clip lead), so restart only when state.json deck 1 is > 20 s into the song and the next exit is > 40 s away (wait for the `▶ <song>` feed line, then the `next:` line). Restarting inside the lead window cut a song near its end and opened with a fresh pick (2026-11-29 22:05). Since 2026-11-30 the player publishes committed transitions in state.json `tx` [{a, h, id, b_at}] and a restart within 15 s of (or after) the transition point resumes the NEXT song at its post-transition position. Killing the player also killed its child request analysis and left `data\analysis\<id>.lock` (retries skip it for 15 min); request analysis now runs detached. Restarting autopilot.py is safe only when `state.json` `armed_at` is null.

## Health check (in this order)
0. `C:\AI-DJ\dj health` does steps 1, 2 and 4 in one go (plus feed warnings, stale analysis locks, disk, switches); exit 0 OK, 1 warning, 2 down.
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
- **Variety rule forced cuts**: "never 3 of a kind" removed every smooth option, leaving only phrase_cut. Variety is now a 0.6 tie-breaker and never forces a cut ("never 3 of a kind" switches type only when the best other type is within 2.5 points, 12-01); the player tries up to 8 other songs (fast picks, no DeepSeek) before accepting a cut-only pair (requests excepted).
- **Held notes / ad-libs after a line hid the best exits** (voice continues 0.3 s after the lyric line → exit refused, the 15 s break after it never tried). `plan.exits` now slides the exit past short voice tails that stop before the next line: 187/197 songs have a break/outro exit.
- **Player flutter**: emit() crossfaded every 0.5 s stream chunk (not just segment joins) → 20 ms lost twice a second, wobbly and ~4% fast. Crossfade only with `join=True` (first chunk of a body, rendered clips). Test: a sine streamed through emit() must come out sample-identical.
- **B's intro hidden by VAD padding** (fixed 2026-11-30): `entries()` checked for singing 0.1 s before the lyric timestamp, but VAD starts a line a few tenths early, so pre-roll came out 0.1 s and only phrase cuts were possible (47% of random pairs). `plan.line_onset` treats a VAD segment starting <= 1.5 s before the line as the line. Tempo-matched pairs with a smooth option: 44 -> 61 of 80. Test chain: data/renders/t_onset*.
- Popularity: `popularity.json` (YT Music song plays) matches the official video views (checked 2026-11-30 with title-matched search; an unmatched top-3 check falsely suggested 3-40x undercounts). `video_views.json` / `fetch_video_views.py` exist but add nothing; `build_tiers.py` takes max(ytm, video). Booth/LLM show 'hit · 28M views' (`autopilot.pop_label`), not 'tier -'.
- **Song-start entries** (2026-11-30, user: "the starting part is really good and you skipped it"): `plan.entries` adds kind `start` for songs with >= 8 s before the first line: B's first downbeat lands at the handover, A's instrumental tail fades, B's whole intro plays. +1.6 score; intro dips < 6 dB not penalised. Test chains: data/renders/t_start2*, t_prompt2*.
- **LLM prompts** (`chooser.py`): one `HOUSE_RULES` list (the host's own feedback, dated) feeds both the transition prompt (`SYSTEM`, structured candidates via `_cand`: type in words, A_leaves, B_enters incl. seconds skipped, overlap, dip, beatmatch) and the next-song prompt (`ORDER_SYSTEM`). Ranked priorities; candidate 1 = planner pick, keep unless clearly better; reasons must be musical (no 'planner'/numbers). Add new user feedback to HOUSE_RULES.
- **YouTube Most-replayed** (`fetch_heatmap.py` -> `data/heatmap.json`, `plan.replay`): per-song replay curve (first 5 s clipped: video-start artefact). Scoring: entry skipping B's first peak -1.0, start entry with a loved intro (intro/median >= 1.25) +0.8, A exit before A's first peak + 8 s -1.5; DeepSeek sees plays/SKIPS B's most-replayed part. YouTube rate-limits metadata after ~330 videos at 1.5 s spacing: fetch uses 4 s and stops after 8 errors in a row (re-run resumes and retries errors).
- Request statuses are derived on read in server.py (`derive_status`: now/next/queue/history); nothing writes "played" into requests.json.
- Python stdout to a pipe is block-buffered: always `PYTHONUNBUFFERED=1` for logs you want to read live.
- Bash heredocs break patches: mixed quotes fail, and `\\` becomes `\` (a backspace byte landed in start_party.ps1 on 11-30). Write files with the Write/Edit tools; then `python tests\check_control_chars.py`.

- Guest requests not in the library: `server.find_on_youtube` does a flat search of YouTube Music songs (then plain YouTube, 6 results, 90–480 s) with `data\ytm_cookies.txt` (Premium). It only accepts a title match: `match_score` >= 0.75, artist words removed, bracket text dropped, "A / B" title halves scored separately, transliteration-aware via `_loose`. Otherwise it fails with "send a link"; before 11-30 it took the first hit and downloaded wrong songs. Format order 774 (Opus 256) / 141 (AAC 256, both Premium) / 251 (Opus ~128-160) / 140, no re-encode, ~45 s request to queue. **Pasted links** (any youtube/m./youtu.be/shorts) go to the music.youtube.com page. If the video has no 256k stream (fan re-upload), `premium_version` finds the same recording as a YT Music song: every song-title word is in the upload title, length within 5 s, has 774/141. Fan-only uploads (mashups) stay as they are; 128k is all YouTube has for them. yt-dlp output is read as utf-8 (`_yt`): cp1252 crashed on Cyrillic titles. Tests: `tests\test_match.py`.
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
C:\AI-DJ\.venv-gpu\Scripts\python.exe scan_style.py --limit 250   # new songs: style fingerprint (style_on); repeat until "0 songs to scan"
```
Full pipeline for a fresh install: `SETUP.md` §4.
The player picks up newly ready songs at its next planning moment (no restart needed); `bpm_fix.json` and `library.json` changes need a player restart (safe, resumes).

## Testing without disturbing the party
- `python tests\run_all.py` (offline, ~1 min, below-normal priority; `--net` adds the DeepSeek / YouTube tests). Run it before every player restart.
- `python player.py --dry --n 4`: plan + render + check 4 transitions → `data\renders\p NN …wav`, no audio.
- `python render_chain.py --n 8 --tag t1`: chain of top-hit transitions → `data\renders\t1 …mp3` (send to the user's phone).
- `python eval_thinking.py --n 20`: DeepSeek thinking-level comparison (result 2026-11-29: low is best; LLM is a tie-breaker, judges agree barely above chance).

## Rules
- Don't restart reaped/background tasks unless asked; don't print secrets; the user's email is private.
- One Google account for Colab (no multi-account GPU stacking); no Claude account rotation for automated LLM calls (use an API key if Sonnet is ever wanted).
- Before changing transition logic, render a test chain and let the user listen; live bugs are only found on the speakers.

## Where to look (current subsystems; the why and the dates are in docs/HISTORY.md, grep it)
- **Song choice:** `autopilot.Planner` (BLOCKS, `flow()`, anchors), `autopilot.mood_fits` (the one mood predicate), `style_bonus` / `stylesim.py` (sound-alike score, `data\style_on` ON since 12-01; new songs need `scan_style.py` in .venv-gpu, `--limit 250` chunks: DirectML leaks RAM), `muffled_ids`, `song_lang`; `player.pick` / `_fits` / `mood_pool` / `_quick_pick` / `mood_replan`.
- **AI queue:** `player.forecaster` → data/forecast.json; `_requeue_fc` puts tried-but-unused songs back.
- **Host instructions:** `dj_brief.py` (booth chat → rules with expiry; ✕ learning `learn_from_veto`, `_veto_blocked`, `drop_style_rules_for`).
- **Transitions:** `plan.exits` / `entries` / `candidates`, `render_mix.render_plan`, `player.check` (local level hole, clipping, silence, vocal overlap). v2 blends are ON through `data\tx2_on` (host asked; A/B MP3s not heard yet). The late-entry fix is ON through `data\reach_on` (12-01, host liked the A/B): no entry into B that leaves B without a clean exit, never a blend traded for a cut. Off: `AIDJ_RECIPES` (fx, rejected by the host), `data\blendmap_on` (unfinished) and `data\crowd_on` (applause penalty, `scan_crowd.py`). Open work: `docs/NEXT.md`.
- **Requests:** `server.find_on_youtube` / `match_score` / `premium_version`; limits `REQ_MAX_WAITING`, `REQ_EVERY`, `REPLAY_SONGS`; `player.analyser` (GPU analysis chain).
- **Safety:** `watchdog.py`, `djcore.file_lock`, `djcore.set_priority`, the `late` / `underruns` counters, the named mutex.
- **Audio quality:** `quality_scan.py` → data/quality_scan.json; `upgrade_lowq2.py`.
- **Tags:** `tag_library.py` (DeepSeek), `lang_tag.py` (English check for P), `web_tags.py` (web-search proposals). Live only through `data\tag_overrides.json` (era fixes), ON through `data\tag_overrides_on`.

## Rules for changing things
See `docs/MAINTAINING.md`: tests, feature flags, restarts, commits, and where each kind of note goes.
