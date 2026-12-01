# "Most popular" vibe: research (2026-12-01, nothing built)

The host wants a manual vibe like W/C/R/K/L/P, maybe "most popular". This is the research and the choices for the host. Data: `data\wip_tools\charts_bg_2026-11-30.json` (charts matched to the library; scripts `chart_cover*.py` next to it).

## Sources checked (Bulgaria)
| source | free, no login | updates | what it is | in our library* |
|---|---|---|---|---|
| **kworb.net Spotify daily BG** (`kworb.net/spotify/country/bg_daily.html`) | yes, static page | daily (2026/11/29 when checked) | top 200 by streams | 65 of 86 non-Christmas top 100 |
| **kworb.net Apple Music BG** (`kworb.net/charts/apple_s/bg.html`) | yes | daily, no date shown | top 200 | 78 of 94 |
| kworb.net Deezer BG (`/charts/deezer/bg.html`) | yes | no date shown | top 100, more foreign / Christmas / GTA VI | not measured |
| kworb.net Shazam BG (`/charts/shazam/bg.html`) | page exists, not read | | what people try to identify (rising songs) | not measured |
| kworb.net YouTube BG weekly (`/youtube/insights/bg.html`) | yes | weekly, **a month old** (week ending 10/29) | 20 rows | not measured (other layout) |
| **kworb.net YouTube BG all-time** (`/youtube/insights/bg_stats.html`) | yes | weekly | total streams of every song on the YouTube BG chart since 2014 | 68 of 100 |
| charts.spotify.com | login needed for country charts (third-party claim) | | | |
| Prophon / BAMP | yearly airplay top 10 only (radio, BMAT data) | yearly | radio pop, little chalga | |
| Online chalga mixes | tracklists rarely published, no structured source | | | |

\* Strict match: the artist and the title must both agree. `server.match_score` is **not** usable for this (it ignores artist words: 54 of 84 "hits" were wrong songs).

kworb has no terms page; its FAQ says "feel free to use the data", and asks nothing about scraping. One page fetch per day is polite use. Spotify / Apple / YouTube's own chart sites have terms that forbid scraping or need a login.

## What the numbers say
- **The current charts are mostly chalga:** about 70-80 % Bulgarian pop-folk once the Christmas songs are taken out (late November: about 14 of Spotify's top 100 are Christmas songs). Foreign songs on them are GTA VI soundtrack, Hugel, Tate McRae: club / radio songs, not WhiteGirl party pop.
- **We already have most of them:** 65 of 86 (Spotify), 78 of 94 (Apple). Missing ones include new releases: Preslava "Кафе", KSIOR "ЗВЪНЯ", "Bolnitsa", "FRIZBI", Bandata Na Ruba "BEGESTAN" / "OT STAROTO", Icegergert "Не виновен", Emanuela "Podvodnitsa".
- **Our popularity score doesn't see what's hot now.** `p` comes from all-time YouTube plays. Of the 65 current Spotify chart songs we have, only 8 are anchors (p >= 8) and 27 are p <= 6, which the planner treats as near-filler. All-time chart songs (YouTube since 2014) are where our anchors are: 15 of 68 at p >= 8, only 6 at p <= 6.
- So "most popular" can mean two different playlists: **hot now** (charts this month: new, mostly Build/Peak energy) and **all-time anthems** (what we already call tier S/A: singalongs, often older).

## Recommendation
A manual mood **"Hot" (H)**: songs on this week's BG charts (Spotify daily + Apple, Christmas filtered out), ordered as usual by the planner (energy flow, blends, same-artist spacing). Plus a small fix that helps Auto too: a chart song gets an anchor boost while it's on the chart, so new hits aren't treated as filler.
- Refresh: one kworb fetch per day for 2 pages, on startup of the server (cached in `data\charts.json`), no DeepSeek.
- Pool size today: about 70-80 songs, enough for 3-4 hours without repeats.
- All-time anthems are already served by the anchors in Auto; a separate "anthems" mood would just be a stricter filter (p >= 9), cheap to add if the host wants it.

## Choices for the host
1. **Hot now, all-time anthems, or a mix?** (recommended: Hot now as the mood; anthems already come from Auto)
2. **Chalga only, or foreign chart songs too?** The foreign chart songs aren't party songs (GTA soundtrack, Christmas). Recommended: chalga only, plus WhiteGirl stays its own mood.
3. **Download the missing chart songs?** About 20 now, each through the normal request download (256k, then GPU analysis ~1.5 min per song). Recommended: yes, once, after you've seen the list.
4. **Should chart songs get the anchor boost in Auto too?** Recommended: yes, behind a switch, with A/B nights simulated first.

Still to check before building: era flow (charts are all 2025-26, so no retro problem), energy spread of the pool, and how many chart songs blend with each other (blend map).
