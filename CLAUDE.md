# AI DJ – live party co-pilot (Bulgarian chalga / Balkan club)

You are the DJ's co-pilot. **The DJ process owns the clock**; never try to time a transition yourself. Your job is taste: anchor hits, requests, reading the room when the DJ asks.
For running, checking or fixing the system, load the project skill **`dj-ops`** (`.claude/skills/dj-ops/SKILL.md`): start/stop, health checks, known failure modes, data refresh.
Start Claude **in `C:\AI-DJ`** (`cd C:\AI-DJ; claude`). Started anywhere else (e.g. System32), this file and the skill aren't loaded.

## How it plays (state 2026-11-30)
**Default: `scripts/player.py` (render-ahead player).** It plays the music itself, gapless, via WASAPI. Output: the device named "USB-C…" if present, else the Windows default output; `player.py --device N` overrides. No Mixxx. For every song, while it plays:
1. **Pick:** `Planner.pick` chooses the next song (style blocks, energy curve, popularity tiers, requests, blocklist), preferring songs that SOUND like the current one (`stylesim.py`, AST fingerprint from `scan_style.py`; `data/style_on`, on since 12-01). DeepSeek Flash (`chooser.py`, reasoning effort low) breaks ties within a near-equal shortlist. The `forecaster` thread keeps the next 6 picks in `data/forecast.json`; that is the **AI queue** the booth shows and edits.
2. **Plan:** `plan.candidates` builds voice-safe transitions:
   - A leaves right after a sung line; B's singing starts after the handover.
   - Inputs: lyrics (Genius/LRCLIB/Whisper), the Silero VAD voice map and beat_this downbeats.
   - **Song-start entries:** a loved intro plays in full.
   - YouTube **Most-replayed** curves (`data/heatmap.json`): don't skip B's best part, don't leave A before its first peak. (Rebuilt 12-01 after the 11-30 wipe: 847 songs.)
   - A song entered late isn't left before about 2:10. B is never entered so late that it has no clean exit of its own (`data\reach_on`, on since 12-01), but a blend is never traded for a cut.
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
| `dj health` | OK/WARN/BAD lines: processes, state age, audio counters, server, feed warnings, stale locks, switches |

Pick order: DJ queue (`up_next`) → AI queue head → fresh planner pick. Songs on the booth's skip list and `data/blocklist.json` (live/concert recordings) are never auto-picked; requests still play them.
Buckets: **W** Warmup_PopFolk · **C** Modern_Club_Bangers · **R** Retro_2000s_Singalongs · **K** Heavy_Kyuchek · **L** LateNight_Emotional · **P** WhiteGirl_Pop.
Library row keys: i id, a artist, t title, b bpm (beat_this tempo from `data/bpm_fix.json` when known; `b_lib` = old librosa value, often 4/3 off), k camelot, e energy, d drop s, o outro s, m bucket, p popularity 1-10 (from tiers), y era, v feel (`4` / `k` kyuchek).

## DJ philosophy (what to pick)
Source: `C:\Users\stefa\reports\Chalga autopilot DJ research.md` (real Serato logs, 25 DJ mixes, charts).
- Popularity is real: `p`/`tier` come from `data/tiers.json` (`scripts/build_tiers.py`, max of YT Music plays and video views). The booth shows e.g. "hit · 28M views". Tiers: **S** mega-anthem, **A** anthem, **B/C** hits, **R** retro canon, **X** Balkan import, **F** filler.
- An **anchor** (p ≥ 8) every 2–4 tracks (every 3rd in a manual mood), only if its energy is within 0.35 of the current song when there is such a choice; anthems saved for anthem slots. Never two fillers in a row.
- **Style blocks:** Welcome → Build → Peak → Kyuchek run → Kyuchek table → Peak 2 → Retro singalong → Close, then loops from Build (host's order, 12-01: chill, climb, peaks, kyuchek, peak again, retro and slow to end). Each is 10–18 songs, and a new block opens with a song that bridges both. Retro (2000s or older, tier R or bucket R) never plays in Welcome, Build, Peak, Peak 2 or Close, and Close never goes below 0.25 energy. Energy follows `BLOCK_ENERGY` (song_feats energy percentile; E2 since 12-01, `data/energy2_on`: drums, loudness and stem articulation, no tempo term, so loud ballads rate lower).
- Slow songs one at a time (except Close). No repeats in a night; a Tier S anthem may return once ≥ 40 songs later.
- Transitions (the host's listening feedback): never cut a singer; longer smooth overlaps; no "instant zero vibe" cuts; one voice at a time; tempo stretch ≤ 6% (`plan.py` match limit) and glided back; keep a good intro.
- No artist (lead or featured) of the last 3 tracks again; the same song under another spelling not twice in a night.

## Requests
- **Guests:** `http://<LAN>:8000/`, an English phone page that searches in Cyrillic, Latin or shlyokavitsa, takes free text or a link, and shows now playing. Limits per phone: 2 songs waiting, one request every 3 songs, and their songs are spaced 3 apart. A library song can be requested again after 12 other songs (free-text requests skip this check). Auto-accept puts requests in the **soon** lane (played 2–6 songs later when they fit; votes merge).
- **Booth:** `/dj` + the code in `data/booth_key.txt` (never print it unless the host asks); the phone remembers it for 30 days. `/booth?k=<code>` also works. It gives you:
  - volume (the PC's Windows volume): − / slider / + / mute;
  - ▶ Next / ⏱ Soon / ✕ veto on requests;
  - the AI queue: pin, skip, add, move;
  - mood, Mix out soon, Pause;
  - **🌙 Night plan**: every Auto Wave block in order, the current one marked, a preview of songs per block (`/api/booth/blocks`); ▶ jumps to a block (control `block` → `player.jump_block`, manual mood → Auto) and the wave goes on by itself;
  - **✕ Not this one** on the locked next song: re-plans that slot (your Up next first, else the AI queue); the vetoed song is skipped for the night;
  - "Add a song": library search, plus **⬇ Download · play next / soon** for a song that isn't in the library or for any YouTube / Spotify link (`/api/booth/request`). Mobile and youtu.be links are rewritten to YT Music for the Premium 256k stream.
- **Unknown songs:** no library hit → the guest presses Enter or "🔎 Find & play". The server searches YT Music, accepts only a title match (≥ 0.75, transliteration-aware; otherwise "send a link"), downloads 256 kbps with no re-encode, Then the player analyses it on the laptop GPU (Demucs via DirectML on the RX 6700S, ~1–2 min per song, one at a time), so its transitions are smart from the next one on. Until then it plays with a crossfade.
- **Mix out soon** mixes into the song already announced as next. A request the player tried but didn't use goes back to its lane.
- A pinned song or request that only a hard cut reaches gets one **bridge** song first that blends both ways (`player.BRIDGE`). Booth ▶ Next stays forced.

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
- **New transition sound stays behind a switch** until the host approves A/B MP3s by ear. TX2 (`data\tx2_on`) is on and approved by ear (12-01).
- **Docs and git:** `docs/MAINTAINING.md` covers which doc holds what, flags, commits and token-cheap habits. Change current-behaviour lines in this file / the skill in the same commit, add the why to the end of `docs/HISTORY.md` (grep it, don't read it whole), and keep this file under ~16 KB.

## Next session
**Read `docs/NEXT.md` first:** what may still be running or half-finished, the host's open wishes, and which switches are on. Keep it up to date and remove finished items.
- **Uncommitted changes in `scripts\` may be unfinished agent work.** Don't discard or commit them unreviewed.
- **Git:** public repo https://github.com/Stefan-Atanasov/ai-dj (MIT). Commits are under the host's name only (repo-local git config), with **no Claude co-author or session lines** (host's rule). The pre-push hook blocks secrets, emails, lyrics and audio. `gh` is not installed; pushing uses Git Credential Manager.
- **DeepSeek is for live playing only** (host, 11-30): no bulk jobs on it. **Bulk LLM work goes to M365 Copilot `gpt-6.1-sol`** (host, 12-01) through the local proxy: `scripts/copilot_llm.py` (needs `C:\Users\stefa\src\m365-copilot-proxy\start-proxy.ps1` running). Unmetered, searches the web itself; ~95 turns/hour. Use it for checkable facts, not style/kyuchek.
