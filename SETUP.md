# AI DJ – setup and library refresh

State 2026-11-30: everything below is already done on this laptop. The library has about 1,200 songs, all with stems and analysis. Use this file for a fresh install, or when adding songs.

## 0. Install (fresh machine)
Windows, Python 3.12, ffmpeg on PATH, Git.
```
git clone https://github.com/Stefan-Atanasov/ai-dj C:\AI-DJ
cd C:\AI-DJ
git config core.hooksPath .githooks          # pre-push check: no secrets, booth code, emails or lyrics
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
py -3.12 -m venv .venv-gpu                   # optional: local GPU analysis (AMD / DirectML)
.venv-gpu\Scripts\python.exe -m pip install -r requirements-gpu.txt
.venv\Scripts\python.exe tests\run_all.py    # needs a library: the tests use real songs
```
Not in git (rebuild with §4): the music, `data\stems`, `data\analysis` (lyrics), renders, and the secrets in §1.
Day-to-day operation, health checks and known failure modes: `.claude\skills\dj-ops\SKILL.md`.

## 1. Keys → `C:\AI-DJ\.env` (never print or share this file)
| Key | Used for |
|---|---|
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | The **spotify** app on developer.spotify.com. Reading single tracks for requests with Spotify links. Own Dev-Mode keys **can't list playlists you don't own** (Feb 2026 rule), so playlist syncs use spotdl's shared keys. |
| `DEEPSEEK_API_KEY` | The player's taste calls (`chooser.py`, DeepSeek Flash, low reasoning effort; a few cents a night). |
| `YT_COOKIES` | `data\ytm_cookies.txt`, YouTube Music **Premium** cookies for 256 kbps downloads (Opus 774 / AAC 141, no re-encode). Export them in a **private** window with "Get cookies.txt LOCALLY", then close the window without logging out. The account can get rate-limited, so downloads are paced. |
| `HF_TOKEN` | Hugging Face model downloads for analysis. |
| `DJ_LAN_IP` | Optional: force the IP shown in the QR code. |

Mood tagging (`tag_library.py`) uses the Claude subscription via `claude -p` (Sonnet) by default; `--llm deepseek` uses the API key instead.

## 2. Network (once)
- **Firewall:** `powershell -ExecutionPolicy Bypass -File C:\AI-DJ\setup_admin.ps1` in an **admin** PowerShell adds the firewall rule for TCP 8000 on Private networks. The party Wi-Fi must be a *Private* network.
- **NordVPN:** enable **"Allow LAN / local network discovery"**, or disconnect during the party. Otherwise the tablet and phones can't reach the laptop.

## 3. Sound
- **Output:** the player plays through WASAPI. It uses the device named **"USB-C…"** (the 3.5 mm adapter to the speaker's AUX, which sounds better than Bluetooth) if present, otherwise the **Windows default output**.
  - For the Soundcore Boom 2 Plus over Bluetooth: pair it, unplug the USB-C adapter, and make the Boom the Windows default.
  - Or run `player.py --device N`; list the devices with `C:\AI-DJ\.venv\Scripts\python.exe -m sounddevice`.
- **Levels:** Windows volume 100%; set loudness on the speaker. Settings → Sound → device → **Audio enhancements: Off**. BassUp on the speaker is fine; add no extra bass boost.
- **Loudness (2026-11-30):** songs play at **-8 LUFS**, about as loud as the chalga masters and Spotify with normalisation off. Before, they played at -14, about 6 dB quieter. Each song's gain comes from `data/loudness.json` (`loudness_scan.py`, whole-file LUFS + peak) and is shared by bodies and renders, so no level jumps at joins. A look-ahead limiter (ceiling 0.97, at most 3 dB) catches the peaks; bodies use the chunked `StreamLimiter`, identical to the whole-signal one. `AIDJ_TARGET_LUFS` overrides the target.
- **Check what actually comes out:** `python scripts\measure_output.py usb-c 180` (LUFS, peaks, clipping, silent gaps; works with the PC locked).
- **Power:** keep the laptop on the charger with sleep disabled: `powercfg /change standby-timeout-ac 0`. Locking the PC is fine.

## 4. Getting songs in (run from `C:\AI-DJ\scripts` with `C:\AI-DJ\.venv\Scripts\python.exe`)
| Step | Command | Notes |
|---|---|---|
| 1. Download | `sync_playlist.py` | Spotify playlist → `C:\Music\Chalga`. It calls `fast_sync.py` (global Python 3.12 with spotdl). It reads the playlist once, then takes the best premium stream per song; resumable. |
| 2. Tag | `tag_library.py` | BPM, key, energy, cue points, mood bucket (Claude). Writes `data\library.json` and the `aidjNNNNN` comment tokens. |
| 3. Popularity | `fetch_popularity.py`, then `build_tiers.py` | YT Music plays (no login) → tiers S/A/B/C/R/X/F → `data\tiers.json`. |
| 4. Stems + analysis | Colab (see 5) | Demucs stems, beat_this beats, LRCLIB / Whisper lyrics. |
| 5. Finish analysis | `vad_pass.py`, `bpm_fix.py`, `song_feats.py` | Voice map and lyric realignment, real tempos, energy/exits/intro. The conveyor runs `vad_pass` and `song_feats` itself; **run `bpm_fix.py` yourself** after new Colab songs land. |
| 6. Most-replayed | `fetch_heatmap.py` | YouTube replay curves → `data\heatmap.json`. Slow on purpose (11 s per song, rate limits); resumable. |
| 7. Live-recording scan | `C:\AI-DJ\.venv-gpu\Scripts\python.exe scan_live.py` | Lists concert/live uploads. Add the confirmed ones to `data\blocklist.json` (`{"ids": [...], "why": {...}, "review": [...]}`) by hand. |

The player picks up newly ready songs at its next planning moment. Changes to `bpm_fix.json`, `library.json` or `tiers.json` need a player restart; that's safe and resumes the song (see the skill for when not to restart).

## 5. Colab analysis conveyor (Demucs on a GPU, not the laptop CPU)
- Notebook: `C:\AI-DJ\colab\AI-DJ-split.ipynb` (runs `colab\split.py`) on a Colab GPU runtime, signed in with **one** Google account.
- Songs travel through Google Drive for desktop: `H:\My Drive\AI-DJ-colab\music\<id><ext>`. Finished parts come back the same way.
- On the laptop: `python colab_pull.py`, or `start_party.ps1 -Conveyor` during a party. It runs at idle priority, about 5 s per song, and every 5 minutes it uploads library songs Colab hasn't seen (new requests). It also adds their artist and title to Drive `meta.json`; the notebook re-reads that file for unknown ids, so they get LRCLIB lyrics too.
- The notebook stops after 20 idle cycles once `ALL_UPLOADED` exists in the Drive folder. During a party it is renamed `ALL_UPLOADED.off`, so a running notebook keeps waiting for requests.
- Requests are analysed **locally on the GPU** by default (`AIDJ_LOCAL_ANALYSIS=gpu`: `.venv-gpu`, torch-directml, AMD RX 6700S 8 GB). Demucs takes ~25 s for a 2:25 song, the whole chain ~1.5 min, with 0 underruns next to the player. `=1` is CPU Demucs, which ran the laptop out of RAM on 2026-11-29; `=0` is Colab only. The Colab conveyor is then optional: it only adds beat_this beats and Whisper lyrics.

## 6. Party
```
powershell -ExecutionPolicy Bypass -File C:\AI-DJ\start_party.ps1 [-Conveyor]
```
It closes Mixxx, starts the request server in its own window, and prints:
- the **guest URL**;
- `/qr` (show it on a screen or print it);
- the **booth URL** `/dj` (open it on the phone or Xiaomi Pad and enter the code from `data\booth_key.txt` once).

Then it runs `player.py` in a restart loop (a restart resumes the song) and starts `scripts\watchdog.py` hidden. The watchdog restarts the player when the MUSIC stops: speaker position frozen for 4 s or no status for 6 s, which catches hangs that keep the process alive. It also restarts the request server when that stops answering. Log: `data\watchdog.log` and the booth feed (🛟).
End the party with **Ctrl+C** in that window or `powershell -File C:\AI-DJ\stop_party.ps1 [-All]`. Both write `data\party_off`, so the watchdog doesn't bring the DJ back.
Test without guests: `python player.py --dry --n 4` renders and checks 4 transitions into `data\renders\`, with no audio.

## Appendix: Mixxx fallback mode (`start_party.ps1 -Mixxx`)
The old live mode: `autopilot.py` drives stock Mixxx 2.5 over a loopMIDI port with the `mixxx\AI-DJ.js` mapping. It's weaker than the player (Mixxx grids and sync, no stems). Already configured on this laptop (2026-11-29):
- **loopMIDI:** port `AI-DJ`. Scripted: the string value `AI-DJ` = `AI-DJ` under `HKCU\Software\Tobias Erichsen\loopMIDI\Ports`; add loopMIDI to Windows startup.
- **`%LOCALAPPDATA%\Mixxx\mixxx.cfg`:**
  - `[Controller] AI-DJ 1`
  - `[ControllerPreset] AI-DJ <path to AI-DJ.midi.xml>`
  - `[Library] RescanOnStartup 1` and `SyncTrackMetadata 1`
  - `[ReplayGain] ReplayGainEnabled 1` with `InitialReplayGainBoost 3` (measured: -14.8 LUFS, peaks -2.8 dBFS)
  - `[Config] show_menubar_hint 0`
- **Mapping files:** copy `mixxx\AI-DJ.midi.xml` and `mixxx\AI-DJ.js` to `%LOCALAPPDATA%\Mixxx\controllers\`. The XML needs its `<control>` on status 0xF0, or Mixxx never hands SysEx to `AIDJ.incomingData`.
- **`effects.xml`:** Effect Unit 1 = the "Echo" chain, with `send_amount` unlinked from the super knob (otherwise the echo is silent).
- **Output:** `python scripts\mixxx_output.py boom` (or `usb-c`; no argument lists the devices). Close Mixxx first.
- **Self-test:** `python scripts\mixxx_link.py` should print `ok` and then a crossfader value.
- **Test run:** `python scripts\autopilot.py --test`. Afterwards, move `data\state.json` and `data\feed.jsonl` away, otherwise the test plays count as "recently played".
