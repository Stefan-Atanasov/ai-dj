# AI DJ: transition engine plan (voice and lyrics aware)

Written 2026-11-29, after the listening tests. Sources:
- `C:\Users\stefa\reports\Chalga autopilot DJ research.md`;
- open-source auto-DJs (valu-03/auto-dj-mix, ai-remixmate, djMixer, AnasYasin/AI-DJ, DJtransGAN);
- Spotify Automix behaviour;
- measurements on our own library.

## 1. What went wrong, and the rules that fix it

| Listening test | Cause | Rule |
|---|---|---|
| The loop roll and echo sounded cheap | EDM effects on vocal pop-folk | No gimmicks by default. Effects are rare spice that the planner picks deliberately. |
| A singer was cut off mid-line ("he just started singing and you fade him out") | The mix-out came from a chorus *guess* and never checked the voice | **One voice at a time.** Switch only after a line has finished, on the next bar line. The next singer starts on a fresh phrase. |
| Energy holes | Quiet breaks or outros blended into a quiet intro | The next song comes in under the old song's last loud line, or enters at its first *loud* phrase. A level rider fills any dip that remains. |
| "Too fast" | A 9-second blend while stretching the next song 9% | Beat-match only up to 6%. Stretch only the incoming song, and glide back over 16 bars. Above 6%, the two beats never play together. |
| "Live is meh, Spotify is better" | Live Mixxx has only 3-band EQ and volume: no stems, timing at the mercy of Mixxx's beat events | Render every transition ahead of time, then play the rendered audio. This is what every open-source auto-DJ does. |
| "Don't always do the same" | One transition type for everything | A repertoire of transition types, chosen per pair (rules plus an LLM for taste), with a variety penalty. |

The non-negotiables in every transition:
1. No sung line is cut.
2. No two lead vocals overlap.
3. No two basslines; the bass is handed over on a bar line.
4. No energy hole deeper than 3 dB.
5. The switch is phrase- and bar-aligned.
6. The two songs are loudness-matched (EBU R128).

## 2. Architecture

```
offline analysis (per song, once)        transition planner (per pair, ~1 min ahead)        player (live)
  Demucs stems --> vocal map              candidates (exit x entry x type)                    plays rendered segments
  beat_this    --> downbeats/bars   ==>   deterministic scoring + simulation         ==>      gapless, 1-2 s buffer
  lyrics: LRCLIB or Whisper --> lines     LLM chooser (DeepSeek Flash / Sonnet)               skip / requests / pause
  sections, loudness curve, key           renderer (stems, Rubber Band, EQ, level rider)      writes state.json / feed
```

### 2.1 Offline analysis (`analyze_song.py`, results in `data/analysis/<id>.json`, stems cached as Opus)
- **Stems:** Demucs htdemucs splits each song into vocals, drums, bass and other.
  - Cost: about 60–75 s of CPU per song on this Ryzen.
  - Cache: about 15 GB of Opus stems for the whole library; the disk has 453 GB free.
  - With cached stems, a render takes about 5 s instead of 90 s.
- **Vocal map:** where each song has singing (`vocal_map.py`, already built), with breaths, line ends and instrumental stretches.
- **Downbeats and bars:** beat_this (MIT licence, runs on CPU), replacing librosa's guessed downbeat phase. Without the DBN step, it can also flag 9/8 kyuchek bars.
- **Lyrics:**
  - First choice is LRCLIB synced lyrics: free, and 3 of 4 hits tested had them, with timings within 0.15 s of our vocal map.
  - Otherwise faster-whisper (Bulgarian, word timestamps) runs on the vocal stem.
  - Result: lines with text and start/end times. Repeated lines mark the chorus, which is more reliable than chroma guessing. The hook line is the most repeated one.
- **Sections:** intro, verse, chorus, break and outro per bar, combining lyric repetition, self-similarity, energy and the vocal map.
- **Loudness curve:** 0.5 s resolution, plus integrated LUFS and key.
- **Rollout:** the 400 most popular songs first (about 8 h, overnight, low CPU priority), then the rest. New downloads and requests are analysed on arrival (about 2 min).

### 2.2 Transition repertoire (all voice-safe)

| Type | When | How |
|---|---|---|
| **Intro under last line** (default) | Tempo gap ≤ 6% | The next song's instrumental rises under the old song's last line. Handover on the bar after the last word. The old band fades over 1–2 bars, and the bass swaps on the bar. |
| **Outro → intro** (Spotify-style, long) | Both songs have ≥ 8 instrumental bars (an outro and an intro) | 16–32 bar beat-matched blend, equal-power, with the bass swap in the middle. |
| **Phrase cut** | Block changes, tempo gap > 6%, kyuchek ↔ 4/4, or high energy | Clean cut on the bar at a line end, straight into the next song's loud phrase (a chorus or drop). Chalga DJs' most common move. |
| **Drum handover** | Unmatched tempos where the next intro is melodic | The old drums leave on the bar, the next song's melody rises, then its drums come in. The two beats never overlap. |
| **Vocal tail** (rare spice, at most 1 in 10) | The old song ends on a held note or shout | A short echo on just the vocal stem's last word while the next song starts. |
| **Mash moment** (rare, the LLM decides) | Compatible keys, the next song has an a-cappella or vocal intro | The next singer's first line over the old song's instrumental break. |

### 2.3 Planner (`plan.py`)
1. **Candidates:**
   - exit points: line ends at bar lines, within the song's play-length window (retro 1:25–2:25, anthems 3:00–3:45, filler 1:45–2:30, others 2:20–3:10, Close 3:10–4:00), never before the end of the first chorus;
   - entry points: the next song's intro, its first loud phrase, or its chorus start (only for phrase cuts);
   - the types above.
2. **Scoring:** a quick simulation using the stems' loudness and vocal curves; no full render needed. Penalties for:
   - vocal overlap (in seconds);
   - energy dip (in dB);
   - two basslines at once;
   - tempo stretch above 4%;
   - Camelot key clash;
   - phrase misalignment;
   - play length off target;
   - skipping an anthem's first chorus;
   - repeating the same type as either of the last two transitions.
3. **Audition:** render the top 3 for real (5 s each with cached stems) and measure their faults the way valu-03 does: holes, low-mid mud, vocal overlap, peaks.
4. **LLM chooser** (below), otherwise the best score.

### 2.4 The LLM agent: taste, not timing
- **Model:** DeepSeek V4 Flash by default (about 1 s per call, about 130 calls a night, costing cents), with Sonnet as fallback (`claude -p`, which uses the subscription).
- **Input:** compact JSON with the top 4–5 audited candidates, described in words. For example: "A leaves after chorus line '...' at 2:49, instrumental break follows; B enters on verse line '...', 0 s vocal overlap, 2 dB dip, beat-matched 5%". It also gets the night context: block, energy, the last 3 transition types, requests, and the lyrics of the exit and entry lines.
- **Output:** `{"choice": n, "reason": "..."}`. The reason shows up in the booth feed.
- **Validation:** the choice must be one of the candidates. On a timeout (8 s) or a bad answer, the deterministic best is used.
- **Planning only:** it runs about 2 minutes ahead and never controls timing.
- **Optional uses:**
  - lyrical continuity when ordering songs (theme, answer songs, not two breakup ballads in a row);
  - spotting moments such as a birthday song;
  - an announcement line for the booth.

### 2.5 Renderer (`render_mix.py`, partly built)
- **Mixing:** stem-level gain envelopes for each type: equal-power curves, the bass handed over on the bar, and the old song's vocals kept until the line has finished.
- **Tempo:** Rubber Band R3 (ffmpeg) on the next song only, with an eased glide back over 16 bars. Beats are fine-aligned by onset cross-correlation (±70 ms).
- **Level:** a level rider (+6 dB at most, gain only goes up), LUFS matching to -14, and a soft limiter (ceiling -0.6 dBFS).
- **Output:** a segment = the blend into song B, then B's body up to the start of its exit.

### 2.6 Player (`player.py`): replaces Mixxx playback during the party
- **Playback:**
  - one continuous audio stream: segment k is followed immediately by segment k+1, sample-exact;
  - WASAPI shared mode via sounddevice, 1–2 s buffer, high-priority process;
  - the renderer runs in a separate low-priority process, always at least one song ahead.
- **Output device:** the WASAPI device named "USB-C…" (the 3.5 mm adapter to AUX) if present, else the Windows default output; `--device N` overrides. For the Boom over Bluetooth, unplug the adapter and make the Boom the default. Bluetooth latency doesn't matter because nothing is mixed live.
- **Live controls:**
  - **skip:** a phrase cut at the next line end within about 8 s, rendered in about 3 s from cached stems;
  - **"play next" request:** re-plans the next exit;
  - **pause/resume:** fades out and back in;
  - **volume, mood and blocks:** unchanged.
- **Booth and tablet:** unchanged, because the player writes the same `state.json` / `feed.jsonl`. The feed adds lines like "leaving after the chorus at 2:49, next song comes in under Galin's last line".
- **Safety:** if a render fails or is late, the player falls back to a precomputed safe equal-power crossfade, never silence. Mixxx stays installed for manual takeover ("dj takeover" stops the player).
- **Bonus:** this removes the Mixxx automation hacks: library-row loading, rescans, hotcues, window focus and the locked-PC limits. A request can be played straight from its downloaded file.

## 3. Phases

| Phase | What | Time |
|---|---|---|
| P0 (done) | Vocal maps, one-voice blend v3, demos | 2026-11-29 |
| P1 (done) | Colab `split.py` (Demucs, beat_this, LRCLIB, Whisper) + `colab_pull.py` conveyor; `vad_pass.py` (Silero voice map, lyric realignment); `genius.py` sections; `bpm_fix.py` real tempos | 2026-11-29 |
| P2 (done) | `plan.py` candidates/scoring, `chooser.py` (DeepSeek Flash low; eval: `eval_thinking.py`), `render_chain.py` listening sets | 2026-11-29 |
| P3 (live, v1) | `player.py`: render-ahead + checks, gapless playback, requests (fallback crossfade + Colab analysis later), skip, pause, resume after restart (also across a committed transition: state.json `tx`), booth state | 2026-11-29 21:08 first live set |
| P3.1 (done) | Flutter fix (crossfade only at joins); AI queue (`forecast.json`, 6 picks, booth pin/skip/add/move); song-start entries (a loved intro plays in full); `line_onset` fix for VAD padding (smooth options 44 → 61 of 80 pairs); YouTube Most-replayed scoring (`heatmap.json`, 833/1166 usable); late-entered songs not left before ~2:10; LLM prompts with `HOUSE_RULES`; real popularity tiers (YT Music plays + video views); live-recording blocklist | 2026-11-30 |
| P4 | Party prep. Done: whole library analysed (1,206/1,206 with stems), `start_party.ps1` (player default, `-Conveyor`, `-Mixxx` fallback). **Still to do:** 3-hour soak test with loopback measurement (`measure_output.py`); drift check of the body/clip joins; skip latency (~15–30 s, not instant); Boom over Bluetooth (latency is irrelevant with no live sync, but pick the device: see SETUP §3) | before the party |

### Tried 2026-11-30 evening: measured, no gain, both switched OFF
- **Low-end swap** (`AIDJ_LOWSWAP=1`, render_mix; `ab_lowswap.py`): no change on 6 real picks. Two kicks overlapping is not our problem, because the planner mostly picks drum handovers, which don't overlap.
- **Stem-aware simulation** (`AIDJ_BEATSIM=1`, plan.simulate + `data/rhythm.json` from `rhythm_curves.py`; `ab_beatsim.py`, 30 random pairs):
  - It changed 4 picks, 2 of them into phrase cuts, so it was worse by the host's taste.
  - Measured holes: median 4.0 → 4.3 dB.
- **Real finding:** the planner's predicted dip barely tracks the rendered hole (r = 0.28; it underestimates by 3.5 dB). Example: predicted 0.1 dB, measured 14 dB.
- **Next idea:** stop trusting the prediction. Judge candidates on the actual render, measuring only the transition window and not B's own quiet parts later in the clip.
- **Bug in the A/B script:** its `beat_gap` measure always reads ~0 (the "back" test fires at once). Fix it before reusing.

## 4. How we know it's good
- **Automatic checks on every transition:**
  - vocal overlap under 0.3 s;
  - no dip deeper than 3 dB;
  - zero bass-overlap bars;
  - beat alignment within 20 ms;
  - peaks at or below -0.6 dBFS.
- **Listening:** you rate each listening-set transition 1–5, compared against Spotify Automix on the same pairs where possible. Your notes feed back into the scoring weights.

## 5. Risks
- **Demucs bleed:** clarinet or zurna can register as "vocals". Tune the threshold per song from the lyric line timings when lyrics exist.
- **Lyrics:** LRCLIB versions can be offset from our files. Align them by cross-correlating with the vocal map, and fall back to Whisper.
- **CPU:** analysis runs at low priority, the player at high priority, with a large audio buffer.
- **Disk:** about 15–20 GB for stems; 453 GB is free.
