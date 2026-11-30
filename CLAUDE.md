# AI DJ – live party co-pilot (Bulgarian chalga / Balkan club)

You are the DJ's co-pilot. **The DJ process owns the clock**; never try to time a transition yourself. Your job is taste: anchor hits, requests, reading the room when the DJ asks.
For running, checking or fixing the system, load the project skill **`dj-ops`** (`.claude/skills/dj-ops/SKILL.md`): start/stop, health checks, known failure modes, data refresh.
Start Claude **in `C:\AI-DJ`** (`cd C:\AI-DJ; claude`). Started anywhere else (e.g. System32), this file and the skill aren't loaded.

## How it plays (state 2026-11-30)
**Default: `scripts/player.py` (render-ahead player).** It plays the music itself, gapless, via WASAPI. Output: the device named "USB-C…" if present, else the Windows default output; `player.py --device N` overrides. No Mixxx. For every song, while it plays:
1. **Pick:** `Planner.pick` chooses the next song (style blocks, energy curve, popularity tiers, requests, blocklist). DeepSeek Flash (`chooser.py`, reasoning effort low) breaks ties within a near-equal shortlist. The `forecaster` thread keeps the next 6 picks in `data/forecast.json`; that is the **AI queue** the booth shows and edits.
2. **Plan:** `plan.candidates` builds voice-safe transitions:
   - A leaves right after a sung line; B's singing starts after the handover.
   - Inputs: lyrics (Genius/LRCLIB/Whisper), the Silero VAD voice map and beat_this downbeats.
   - **Song-start entries:** a loved intro plays in full.
   - YouTube **Most-replayed** curves (`data/heatmap.json`): don't skip B's best part, don't leave A before its first peak.
   - A song entered late isn't left before about 2:10.
   - `chooser.choose` picks one, preferring smooth overlaps and using cuts only when clearly better. The host's feedback lives in `chooser.HOUSE_RULES`.
3. **Render:** `render_mix.render_plan` renders the transition from Demucs stems in 2–8 s: Rubber Band stretch, bass handover, one voice at a time.
4. **Check:** `player.check` rejects renders with dropouts, clipping, a level hole around the mix or vocal overlap, then tries the next candidate or the next song.
5. **Play:** song body (the original file), then the rendered transition, then the next body, with 20 ms crossfades at the joins.

**Host steering:** the booth's "💬 Tell the DJ" chat and ✕ "Not this one" write timed rules (ban / avoid / prefer an artist, style or era, timed mood, notes) into `data/dj_brief.json` (`scripts/dj_brief.py`). `Planner.pick` obeys them for AI picks, and DeepSeek's next-song prompt sees them. Requests are never filtered. ✕ learning never goes against the current mood or block, never re-learns a rule the host removed tonight, and needs at least two ✕ for a style rule. Picking a mood removes avoid/ban rules against that style.

**House rules for AI picks:** Bulgarian songs only, unless the host asks in the chat ("play some Serbian"). WhiteGirl Pop (P) = English pop, only in mood P. One predicate, `autopilot.mood_fits`, decides what fits a mood. Muffled files (`data/quality_scan.json`, cut < 14.5 kHz) are not picked. Guest requests and the host's own picks always play.

Songs without stems (new requests) get a plain voice-safe crossfade until the player's GPU analyser (`AIDJ_LOCAL_ANALYSIS`, default `gpu`) has finished them.
Fallback mode: `start_party.ps1 -Mixxx` runs the old `autopilot.py`, which drives Mixxx over loopMIDI. Its live blends are weaker (Mixxx grids and sync).

## Token rules (multiple Pro accounts, long night)
- Use only `C:\AI-DJ\dj <cmd>` (below) for live work. **Never** `Read` `data/library.json` (~1,200 lines), `state.json`, `heatmap.json` or `forecast.json`. `dj status` / `dj ai` / `dj find` / `dj bucket` return the rows you need.
- One action per turn, replies one or two lines. Don't poll: `dj status` only when asked, or once before you act.
- Don't edit code during the party unless the DJ asks.

## Commands  (`C:\AI-DJ\dj <cmd>`, e.g. `C:\AI-DJ\dj status`)
| cmd | effect |
|---|---|
| `dj status` | now / next (+ transition type) / block / mood / DJ queue / AI queue ids (one line) |
| `dj ai` | the AI queue: next 6 planned picks with the reason for each |
| `dj find <text>` | `id\|artist\|title\|bucket\|bpm\|camelot\|pop` |
| `dj bucket K 10` | top unplayed tracks in a bucket by popularity |
| `dj next <id>` | put first in the DJ queue (played after the song already rendered as next) |
| `dj queue <id>` | append to the DJ queue |
| `dj mood auto\|W\|C\|R\|K\|L\|P` | override the wave; it stays until changed. The AI queue is rebuilt in seconds, and NEXT is swapped if it doesn't fit and ≥ 20 s are left. `P` = WhiteGirl Pop (English). Back with `dj mood auto` |
| `dj skip` / `pause` / `resume` | mix out at the earliest clean exit (~15–30 s) / stop planning new songs / continue |
| `dj feed 10` | last decisions |

Pick order: DJ queue (`up_next`) → AI queue head → fresh planner pick. Songs on the booth's skip list and `data/blocklist.json` (live/concert recordings) are never auto-picked; requests still play them.
Buckets: **W** Warmup_PopFolk · **C** Modern_Club_Bangers · **R** Retro_2000s_Singalongs · **K** Heavy_Kyuchek · **L** LateNight_Emotional · **P** WhiteGirl_Pop.
Library row keys: i id, a artist, t title, b bpm (beat_this tempo from `data/bpm_fix.json` when known; `b_lib` = old librosa value, often 4/3 off), k camelot, e energy, d drop s, o outro s, m bucket, p popularity 1-10 (from tiers), y era, v feel (`4` / `k` kyuchek).

## DJ philosophy (what to pick)
Source: `C:\Users\stefa\reports\Chalga autopilot DJ research.md` (real Serato logs, 25 DJ mixes, charts).
- Popularity is real: `p`/`tier` come from `data/tiers.json` (`scripts/build_tiers.py`, max of YT Music plays and video views). The booth shows e.g. "hit · 28M views". Tiers: **S** mega-anthem, **A** anthem, **B/C** hits, **R** retro canon, **X** Balkan import, **F** filler.
- An **anchor** (p ≥ 8) every 2–4 tracks (every 3rd in a manual mood), only if its energy is within 0.35 of the current song when there is such a choice; anthems saved for anthem slots. Never two fillers in a row.
- **Style blocks:** Welcome → Build → Peak → Kyuchek run → Retro singalong → Kyuchek table → Peak 2 → Close, then loops from Build. Each is 10–18 songs, and a new block opens with a song that bridges both. Retro (2000s or older, tier R or bucket R) never plays in Build, Peak, Peak 2 or Close, and Close never goes below 0.25 energy. Energy follows `BLOCK_ENERGY` (song_feats energy percentile).
- Slow songs one at a time (except Close). No repeats in a night; a Tier S anthem may return once ≥ 40 songs later.
- Transitions (the host's listening feedback): never cut a singer; longer smooth overlaps; no "instant zero vibe" cuts; one voice at a time; tempo stretch ≤ 4% and glided back; keep a good intro.
- Same lead artist not within 3 tracks.

## Requests
- **Guests:** `http://<LAN>:8000/`, an English phone page that searches in Cyrillic, Latin or shlyokavitsa, takes free text or a link, and shows now playing. Limits per phone: 2 songs waiting, one request every 3 songs, and their songs are spaced 3 apart. A library song can be requested again after 12 other songs (free-text requests skip this check). Auto-accept puts requests in the **soon** lane (played 2–6 songs later when they fit; votes merge).
- **Booth:** `/dj` + the code in `data/booth_key.txt` (never print it unless the host asks); the phone remembers it for 30 days. `/booth?k=<code>` also works. It gives you:
  - volume (the PC's Windows volume): − / slider / + / mute;
  - ▶ Next / ⏱ Soon / ✕ veto on requests;
  - the AI queue: pin, skip, add, move;
  - mood, Mix out soon, Pause;
  - **✕ Not this one** on the locked next song: re-plans that slot (your Up next first, else the AI queue); the vetoed song is skipped for the night;
  - "Add a song": library search, plus **⬇ Download · play next / soon** for a song that isn't in the library or for any YouTube / Spotify link (`/api/booth/request`). Mobile and youtu.be links are rewritten to YT Music for the Premium 256k stream.
- **Unknown songs:** no library hit → the guest presses Enter or "🔎 Find & play". The server searches YT Music, accepts only a title match (≥ 0.75, transliteration-aware; otherwise "send a link"), downloads 256 kbps with no re-encode, Then the player analyses it on the laptop GPU (Demucs via DirectML on the RX 6700S, ~1–2 min per song, one at a time), so its transitions are smart from the next one on. Until then it plays with a crossfade.
- **Mix out soon** mixes into the song already announced as next. A request the player tried but didn't use goes back to its lane.

If the DJ asks you for a song: `dj find`, then `dj queue` or `dj next`. Not in the library → tell them to submit it on the request page.

## If something breaks
Load the `dj-ops` skill. Quick check: if `dj status` is stale (the booth shows "AUTOPILOT OFFLINE"), the DJ process died. `start_party.ps1`'s loop restarts it, and the player resumes the same song (or the next one, if the restart lands in a transition).

## Working on the live system (lessons from 2026-11-30)
- **Announce every player restart** ("restarting the player now"); the host can't tell it from a crash. Restart = kill `scripts\player.py`; the watchdog starts it within ~5 s and it resumes the song. Server: `python scripts\restart_server.py` (~2 s; waiting for the watchdog alone takes 10-15 s).
- **Write patches as files with the Write/Edit tools**, not as Bash heredocs: the Bash tool turns `\\` into `\`, so `data\booth_key.txt` became a backspace byte. Afterwards, `python tests\check_control_chars.py`.
- **After editing `djcore.py`, import-test it** (`python -c "import player"`): it is shared by the player, server and watchdog, and py_compile misses a missing import.
- **Process priority:** use `djcore.set_priority()`. A plain `windll` SetPriorityClass call fails silently on 64-bit. Verify with `(Get-Process -Id <pid>).PriorityClass`.
- **Trust the host's ears over counters.** `underruns` only sees an empty buffer, `late` only sees late callbacks, and neither sees USB / Bluetooth faults. Test UI changes the way a phone uses them: flaky Wi-Fi, double taps.
- **Tests:** `python tests\run_all.py` before every player restart (offline, ~1 min, below-normal priority, temp copies of queue/control/state; `--net` adds the DeepSeek / YouTube tests). Add a test for every bug fixed live.
- **New transition sound stays behind `AIDJ_TX2`** (default off) until the host approves A/B MP3s by ear.
- **Docs and git:** `docs/MAINTAINING.md` covers which doc holds what, flags, commits and token-cheap habits. Change current-behaviour lines in this file / the skill in the same commit, add the why to the end of `docs/HISTORY.md` (grep it, don't read it whole), and keep this file under ~16 KB.

## Open items (handoff 2026-11-30 ~22:15)
1. **Transitions v2 is ON since 2026-11-30 23:0x** (host: "switch it on"), via the file `data\tx2_on` (or env `AIDJ_TX2=1`). Delete the file + restart the player = off. Longer start-entry blends, beat-grid fit, clean drum handovers, key-aware melody swaps, vocal-out blend for songs without a break, level rider ≤ 3 dB. An Opus review found no timing bug; its 3 fixes are in (stretch cap 6 %, skip clash+unsynced+quiet-intro, fine_align limit). Still open: the host hasn't listened to the A/B MP3s (`data\renders\tx2 NN before|after …`); quiet intros in clashing keys leave bigger level dips (pairs 01/05); the 2-bar pre-roll cap can skip a loved intro's first bars.
2. **`data\web_tags.json`** (`scripts\web_tags.py`, DeepSeek web search): proposed year / style / language per song. Run `python scripts\web_tags.py --report`. Apply years carefully. Never apply `kyuchek_feel` (it can't hear the beat), and check style and language by hand: the pilot called "6 bez 10" not kyuchek and "Djeale" Spanish. Nothing live reads this file yet.
3. **WhiteGirl Pop:** the playlist sync (`whitegirl_job.sh` in the old session's scratchpad) runs `import_folder.py` after the download. That tags with DeepSeek, analyses on the GPU, runs `lang_tag.py` and `quality_scan.py --ids`. Check that non-English songs (Gasolina, Danza Kuduro, Ai Se Eu Te Pego…) end up as non-`en` in `data\lang.json`.
4. **Audio quality:**
   - Still bad: "Бял мерцедес" and "Dubai kuchek" are muffled with no better upload; "Bomba si" is clipped.
   - Listen to the `replace` swaps (matched by title/length, not audio): Hangover, "Ще те хапят комари", "6 bez 10". Originals are in `data\lowq_backup`.
5. **Stutter at ~21:58 ("Starships"):** cause not found. Watch `late` in state.json and "! … audio stutter" in `player_live.log`.
6. **Song choice, not done yet:**
   - `lead()` misses featured artists (Fiki after "Galena, Fiki").
   - Duplicate songs under two spellings.
   - Free-text guest requests skip the 12-song replay rule.
   - ~20 phantom history entries from before the 11-30 fix.
7. **Booth, not done yet:** the player could write `replanning` + `mood` into state/forecast, so the booth knows exactly when a mood switch has landed (now it uses a 15-25 s timer).
8. **Unfinished helpers:** `scripts\restart_player.py` and `dj health` (stutter counters, priorities, background CPU, recent restarts) were planned but not written.
9. **GitHub:** **public** repo https://github.com/Stefan-Atanasov/ai-dj (MIT).
   - Commits are under the host's name only: `Stefan Atanasov <243114191+Stefan-Atanasov@users.noreply.github.com>` (repo-local git config) and **no Claude co-author lines** (host's rule).
   - The pre-push hook (`.githooks`, `tests/check_repo.py`) blocks secrets, the booth code, emails, lyrics and audio. `gh` is not installed; pushing works through Git Credential Manager.
   - GitHub's web-made "Initial commit" carries the host's Gmail. Rewriting it needs a force-push: only if the host says so.
10. **Year corrections are ON** since 23:06 (file `data/tag_overrides_on`, or env `AIDJ_TAG_OVERRIDES=1`; delete the file + restart player and server = off). 296 era fixes in `data/tag_overrides.json`, see docs/HISTORY.md. DeepSeek is for live playing only (host, 11-30: balance topped up with 5 EUR): no bulk tagging on it.
11. **Blend-aware song choice:** an Opus agent is reviewing the root causes of cuts and building `scripts/blend_map.py` (which songs mix well, precomputed) behind `data/blendmap_on` / `AIDJ_BLENDMAP` (off). It also checks the 3x popularity weight in anchor slots, era jumps and energy crashes. Review its report and before/after MP3s (`data/renders/bm NN ...`) with the host before switching it on.
12. **Party clock (host, 11-30 23:2x), NOT built yet:** WhiteGirl Pop from about 20:00-21:00, chalga from 22:30-23:00, party hard until about 03:00, then calmer but still a party. Auto only counts songs today. Plan: let the clock choose the phase in Auto; a manual mood always wins; no Close before 03:00, and after it a calmer phase without energy crashes. Build it after the blend-map agent is done with autopilot.py, test it with simulated nights, and show the host before switching it on.
13. **Category check (11-30), nothing changed yet:** bucket `m` and kyuchek feel `v` come from an LLM (artist, title, bpm / energy hints), never from listening, and there is no trusted style truth set. Measured energy: C median 0.52 vs W 0.53 (no real difference); 52 C songs < 0.15 and 14 L songs > 0.7; in 18 of these 66 the web check also gives another style (suspects, not proof). Not usable as truth: DeepSeek's web style (it says C for 84 % of the non-P songs, incl. 224 of 250 K) and iTunes / Deezer genres (20-song pilot: nearly all "Pop"). Next: a local listening model (MERT / CLAP embeddings) plus songs labelled by the host, scored on held-out labels, after the party and the import (GPU, CPU and a model download). Uploading audio to any service needs the host's OK. Also: WhiteGirl songs without a language tag count as English (91 of 123 at 23:30), and `lang_tag.py` only runs at the end of the import.
