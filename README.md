# AI DJ for Bulgarian chalga house parties

An automatic DJ that plays a whole party on its own: it picks the songs, mixes them like a DJ would, and takes requests from guests' phones.

## What it does
- **Plays gapless and mixes with stems.** Every song is split into vocals, drums, bass and other (Demucs). Transitions are rendered ahead of time: beat-matched, one bassline at a time, and never two singers at once. The outgoing song leaves right after a sung line.
- **Picks songs like a party DJ.** Style blocks (warm-up, club, kyuchek, retro singalongs, late night) follow an energy curve. Big hits come at the right moments, with no repeats. DeepSeek breaks ties between near-equal choices.
- **Guest requests from phones.** Guests scan a QR code and get a request page that searches in Cyrillic or Latin. Songs that aren't in the library are downloaded and analysed on the spot.
- **DJ booth on the host's phone.** Now playing, the planned next song, the AI queue, moods, volume, "not this one", and a chat to steer the DJ ("more retro for 20 min", "no Azis tonight").

| DJ booth (host's phone) | Guest request page |
|---|---|
| <img src="docs/img/booth.png" width="330" alt="DJ booth: now playing, locked next song, up-next queue with AI picks, song search, chat with the DJ"> | <img src="docs/img/guest.png" width="330" alt="Guest page: now playing, request search, your requests, coming up"> |

<sub>Screenshots use made-up demo data (`scripts/make_screenshots.py`).</sub>

## How it works
| Part | File |
|---|---|
| Render-ahead player (plays the audio, plans and checks each transition) | `scripts/player.py` |
| Song choice (style blocks, energy, popularity, requests, host rules) | `scripts/autopilot.py`, `scripts/dj_brief.py` |
| Transition candidates (exits after a sung line, entries, overlaps) | `scripts/plan.py` |
| Transition renderer (stems, time-stretch, bass swap, limiter) | `scripts/render_mix.py` |
| Guest page, booth and request pipeline (FastAPI) | `app/server.py` |
| Analysis: stems, beats, lyrics timing, voice map, energy | `scripts/analyze_song.py`, `beats_local.py`, `vad_pass.py`, `song_feats.py` |
| Watchdog (restarts a stuck player or server) | `scripts/watchdog.py` |

More docs:
- [CLAUDE.md](CLAUDE.md): how it plays now, commands, house rules.
- [dj-ops skill](.claude/skills/dj-ops/SKILL.md): operations and known failure modes.
- [docs/MAINTAINING.md](docs/MAINTAINING.md): how to change things safely.
- [docs/SCRIPTS.md](docs/SCRIPTS.md): every script in one line.
- [docs/HISTORY.md](docs/HISTORY.md): what changed and why.
- [PLAN_transitions.md](PLAN_transitions.md): transition design.

Tests: `python tests/run_all.py`.

## Setup
See [SETUP.md](SETUP.md). The project targets Windows with an AMD GPU (Demucs via DirectML); Colab can do the analysis instead. You need your own music library, a DeepSeek API key and optional Spotify / YouTube Music credentials in `.env`.

**Not included:** the music, the stems, and the per-song analysis (`data/analysis/` holds lyrics, which are copyrighted). Rebuild them for your own library with the scripts above.

## License
MIT, see [LICENSE](LICENSE).
