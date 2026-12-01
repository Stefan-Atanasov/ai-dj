"""Render-ahead player (Phase 3): plays the night itself, gapless, without Mixxx.

For every song, while it plays:
  1. Planner (+ DeepSeek) picks the next song, among songs with stems + analysis.
  2. plan.candidates -> voice-safe transitions; chooser.choose picks one (DeepSeek, cuts only if clearly better).
  3. render_mix.render_plan renders it from the stems (real downbeats, Rubber Band stretch, one voice at a time).
  4. check() listens to the render: no dropouts, no clipping, no level hole, no vocal overlap -> else next
     candidate / next song.
  5. The audio thread plays: song body (original file) -> rendered transition -> next song body ...
     joined with 20 ms crossfades. Nothing is decided in the audio path; planning runs minutes ahead.

Booth/requests keep working: same state.json / feed / queue.json / control.json (mood, skip, requests).

  python player.py                 # live, on the USB-C output
  python player.py --dry --n 4     # plan + render + check 4 transitions, write them to data/renders/p*, no audio
"""
from __future__ import annotations

import argparse
import queue
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import autopilot as ap  # noqa: E402
import chooser  # noqa: E402
import dj_brief  # noqa: E402
import plan  # noqa: E402
import render_mix as rm  # noqa: E402
from djcore import (CONTROL, DATA, DEFAULT_CONTROL, DEFAULT_QUEUE, QUEUE, STATE, file_lock, load_library, read_json,  # noqa: E402
                    update_json, write_json)

SR = rm.SR
FORECAST = DATA / "forecast.json"
FORECAST_N = 6                 # AI queue length shown/edited on the booth
BRIDGE = True                  # a request only a hard cut reaches gets a bridge song first (host 12-01)
BRIDGE_TRIES = 14              # songs tried as the bridge: the AI queue, then block songs closest in tempo
BRIDGE_BUDGET = (20.0, 8.0)    # seconds of searching (normal, Mix out soon); one song costs ~1.5 s
XF = int(0.02 * SR)            # crossfade at every join (original file <-> stem render)
AHEAD_S = 8.0                  # audio decoded ahead of the speakers
GPU_PY = Path(r"C:\AI-DJ\.venv-gpu\Scripts\python.exe")
LOCAL_ANALYSIS = os.environ.get("AIDJ_LOCAL_ANALYSIS") or ("gpu" if GPU_PY.exists() else "0")
RECIPES = os.environ.get("AIDJ_RECIPES", "0") == "1"   # varied stem recipes per transition (render_mix.apply_recipe)
LEAD, TAIL = 12.0, 14.0        # render this much of A before / B after the transition


def ready(t: dict) -> bool:
    sd_ = DATA / "stems" / str(t["i"])
    return (DATA / "analysis" / f"{t['i']}.json").exists() and (sd_ / "vocals.opus").exists() \
        and (sd_ / "drums.opus").exists()


# ------------------------------------------------------------------ checks
DROP_DB, DROP_S = 20.0, 0.3   # check(): a run this long and this far under the music inside a transition = audible gap


def check(y: np.ndarray, info: dict, c: dict, local: bool | None = None) -> tuple[bool, str]:
    """Reject renders with NaN, clipping, dropouts, a level hole or vocal overlap. local (default: with
    AIDJ_RECIPES): the hole is measured only around the transition, against the LOWER of A's level before and
    B's level after it - the whole-clip version rejected good pairs for a quiet verse of B 10-30 s later."""
    if not np.isfinite(y).all():
        return False, "NaN in render"
    if len(y) < (LEAD + 4) * SR:
        return False, f"render too short ({len(y) / SR:.1f}s)"
    peak = float(np.abs(y).max())
    if peak > 0.99:          # the look-ahead limiter holds renders at rm.PEAK_CEIL (0.97)
        return False, f"clipping (peak {peak:.2f})"
    w = int(0.05 * SR)
    m = len(y) // w
    rms = np.sqrt((y[:m * w] ** 2).mean(axis=1).reshape(m, w).mean(axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    silent = float((db < -45).sum() * 0.05)
    if silent > 0.3:
        return False, f"{silent:.1f}s of silence/dropout"
    k = int(3.0 / 0.05)        # 3 s loudness
    st = np.convolve(db, np.ones(k) / k, mode="valid")
    ref = float(np.median(db[: int(LEAD / 0.05)]))
    if True if local is None else local:          # 11-30 audit: local always (whole-clip lost good exits)
        t0 = float(info.get("transition_at", LEAD))
        t1 = t0 + float(info.get("pre") or 0) + float(info.get("fade") or 0)
        a_lv = float(np.median(db[max(0, int((t0 - 8) / 0.05)):int(t0 / 0.05)]))
        b_lv = float(np.median(db[int(t1 / 0.05):int((t1 + 8) / 0.05)] if len(db) > int(t1 / 0.05) + 20 else db[-40:]))
        ref = min(a_lv, b_lv)
        w0, w1 = max(0, int((t0 - 1) / 0.05)), max(int((t0 - 1) / 0.05) + 1, int((t1 + 1) / 0.05) - k)
        hole = ref - float(st[w0:min(w1, len(st))].min())
        # a SHORT dropout in or just before the transition: the 3 s average above smooths it away and -45 dB is
        # absolute. 12-01 host: "st05on has silence" - Рана -> Не ме заслужаваш: Рана's OWN stop-time (189.2-189.85 s,
        # -40 dB) sat 0.4 s before the mix started (t0 = transition_at = the START of the mix, h - pre). Heard as a
        # hole in the transition, so the window deliberately starts 3 s before the mix (exits right after a stop).
        z0, z1 = max(0, int((t0 - 3.0) / 0.05)), min(len(db), int((t1 + 1) / 0.05))
        run = best = 0
        for v in db[z0:z1]:
            run = run + 1 if v < ref - DROP_DB else 0
            best = max(best, run)
        if best * 0.05 >= DROP_S:
            return False, f"{best * 0.05:.1f}s dropout ({DROP_DB:.0f}+ dB under the music) in the transition"
    else:
        hole = ref - float(st.min())
    if hole > 7:
        return False, f"level hole {hole:.1f} dB"
    if float(c.get("vocal_overlap_s") or 0) > 0.6:
        return False, f"vocal overlap {c['vocal_overlap_s']}s"
    return True, f"ok (peak {peak:.2f}, hole {hole:.1f} dB)"


# ------------------------------------------------------------------ audio out
class Output:
    """Gapless stereo stream fed by numpy chunks; counts samples actually played."""

    def __init__(self, device: int | None):
        import sounddevice as sd
        self.q: queue.Queue = queue.Queue()
        self.buf = np.zeros((0, 2), np.float32)
        self.played = 0
        self.queued = 0
        self.underruns = 0
        self.late = 0                      # PortAudio says the callback came too late = an audible stutter
        extra = None
        if device is not None and "WASAPI" in sd.query_hostapis(sd.query_devices(device)["hostapi"])["name"]:
            extra = sd.WasapiSettings(auto_convert=True)
        self.stream = sd.OutputStream(samplerate=SR, channels=2, dtype="float32", device=device, blocksize=2048,
                                      latency="high", callback=self._cb, extra_settings=extra)

    def _cb(self, out, frames, _t, status):
        if status and status.output_underflow and self.played > 0:
            self.late += 1                 # "underruns" only counts an empty buffer and missed these
        while len(self.buf) < frames:
            try:
                self.buf = np.concatenate([self.buf, self.q.get_nowait()])
            except queue.Empty:
                break
        n = min(frames, len(self.buf))
        out[:n] = self.buf[:n]
        if n < frames:
            out[n:] = 0
            if self.queued > 0:
                self.underruns += 1
        self.buf = self.buf[n:]
        self.played += n

    def push(self, y: np.ndarray):
        y = np.ascontiguousarray(y, dtype=np.float32)
        self.queued += len(y)
        self.q.put(y)

    def ahead(self) -> float:
        return (self.queued - self.played) / SR

    def start(self):
        self.stream.start()


def _fallback_rank(cs: list[dict]) -> tuple[bool, bool, bool]:
    """plan.REACH only: which last-resort pair to take when no song blends cleanly. Room for B's own exit
    first (else B's next transition is rough too), then a blend, then a drum handover, then a cut."""
    return (any(c.get("reach", True) for c in cs), any(c["type"] in ("intro_under_line", "outro_intro") for c in cs),
            any(c["type"] == "drum_handover" for c in cs))


def usb_device() -> int | None:
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if "USB-C" in d["name"] and d["max_output_channels"] > 0 \
                and "WASAPI" in sd.query_hostapis(d["hostapi"])["name"]:
            return i
    return None


# ------------------------------------------------------------------ the DJ
def new_night_reset() -> None:
    """A new party (state.json older than NEW_NIGHT_AFTER): last night's booth Pause and ✕ "not tonight" list go.
    12-01 review (Gemini, verified): control.json was still paused from 11-30 and nothing reset it, so the next
    party would have started with no new plans; queue.json skip (54 songs) carried over to every later party.
    Requests (up_next / soon / cooldown) are left alone: the host may queue songs before the party starts."""
    update_json(CONTROL, DEFAULT_CONTROL, lambda c: c.update(paused=False, skip=False))
    update_json(QUEUE, DEFAULT_QUEUE, lambda q: q.update(skip=[]))
    ap.feed("new night: booth Pause and the ✕ skip list reset", "sys")


class Player:
    def __init__(self, dry: bool = False, device: int | None = None):
        self.dry = dry
        lib = load_library()
        self.ready_ids = {t["i"] for t in lib if ready(t)}
        st = read_json(STATE, {}) or {}
        if time.time() - float(st.get("epoch") or 0) > ap.NEW_NIGHT_AFTER:
            st = {}
            if not dry:
                new_night_reset()
        self.s = {k: st.get(k) for k in ("history", "wave_i", "wave_left", "since_anchor", "cur_block", "n_played")
                  if st.get(k) is not None}
        self.s.setdefault("wave_i", 0)
        self.s.setdefault("wave_left", ap.WAVE[0][1])
        self.all = {t["i"]: t for t in lib}
        self.planner = ap.Planner([t for t in lib if t["i"] in self.ready_ids], self.s)
        self.analysing: set[int] = set()
        self.gen = 0                       # plan generation: a skip re-plan supersedes older planning threads
        self.gain: dict[tuple, float] = {}
        self.out = None if dry else Output(device if device is not None else usb_device())
        self.timeline: list[dict] = []     # what plays when: {"g0": global sample, "kind", "t", "src0"}
        self.lock = threading.Lock()
        self.cur, self.cur_start, self.nxt = None, 0.0, None
        self.last_types: list[str] = []
        self.body = None                   # the song body being streamed: {"t", "pos", "end" (None until planned)}
        self.pending_clip = None           # rendered transition waiting for the body to reach a_from
        self.mood = "auto"
        self._mood_at = None               # time of a booth mood switch not yet applied to the planned NEXT
        self._ctl_seen = False
        self.box: dict = {}
        self.forecast: list[dict] = []     # AI queue after NEXT and the DJ's up_next: [{"i", "why", "src"}]
        self.fc_lock = threading.Lock()
        self.fc_ver = 0                    # bumped whenever an item is taken: stale refills are dropped
        self.fc_dirty = True
        self.fc_full = True                # True = re-plan the whole list (mood change); False = keep + top up
        self.taken: dict[int, tuple[str, dict]] = {}   # queue items of planned songs (lane, item): for "Mix now"
        self.backup: dict | None = None                # {"cur", "nx", "item"}: ready 2nd choice for "Not this one"
        self.recipe_hist: list[str] = []               # stem recipes of the transitions that played
        self.pick_lock = threading.Lock()              # one pick at a time (planner runs outside the queue.json lock)
        self._tl = threading.local()                   # per planning thread: AI-queue items it took out
        self.skip_lock = threading.Lock()              # one booth skip at a time
        self.ana_q: queue.Queue = queue.Queue()        # request analysis, ONE at a time (one Demucs model in memory)
        threading.Thread(target=self.analyser, daemon=True).start()

    # ---- helpers
    def song_gain(self, t: dict) -> float:
        k = (t["i"], t["f"])                        # keyed by file too: a swapped (upgraded) file is re-measured
        if k not in self.gain:
            self.gain[k] = rm.song_gain(t)          # same function as the renders: no level jump at joins
        return self.gain[k]

    def control(self) -> dict:
        return read_json(CONTROL, DEFAULT_CONTROL) or dict(DEFAULT_CONTROL)

    def refresh_lib(self):
        """Songs that became ready (Colab conveyor / request analysis) + every queued request joins the
        planner's library: Planner.pick drops queue items it doesn't know."""
        stamp = tuple((DATA / f).stat().st_mtime if (DATA / f).exists() else 0
                      for f in ("library.json", "bpm_fix.json", "tiers.json"))
        if stamp != getattr(self, "_lib_stamp", None):    # conveyor / bpm_fix / downloads: reload, no restart
            if getattr(self, "_lib_stamp", None) is not None:
                new = {t["i"]: t for t in load_library()}
                if len(new) >= 0.8 * len(self.all):       # a half-written/corrupt library.json reads as []: keep ours
                    self.all = new
                else:
                    print(f"! library.json has {len(new)} songs (had {len(self.all)}) - ignored", flush=True)
                    stamp = None                            # look again next time
            self._lib_stamp = stamp
        q = read_json(QUEUE, DEFAULT_QUEUE) or {}
        queued = {x["i"] for k in ("up_next", "soon", "cooldown") for x in q.get(k, [])}
        playing = {t["i"] for t in (self.cur, (self.nxt or {}).get("b")) if t}   # a request already on air: next time it's ready
        for i in (queued | playing) - self.ready_ids:
            if i in self.all and ready(self.all[i]):
                self.ready_ids.add(i)
            elif i not in self.analysing and i in self.all and LOCAL_ANALYSIS in ("1", "gpu"):
                # "gpu" (default when .venv-gpu exists, 2026-11-30): Demucs on the RX 6700S via DirectML, ~25 s
                # for a 2:25 song, 0 underruns next to the player. "1" = CPU Demucs: 2026-11-29 it ran the laptop
                # out of memory next to the player + live scan and the music stopped. "0" = Colab only.
                self.analysing.add(i)       # analyse it now (Demucs + lyrics + voice map): full renders later
                self.ana_q.put(i)
                ap.feed(f"analysing request {ap.label(self.all[i])} in the background", "sys")
        for i in list(self.all):                         # Colab conveyor: newly analysed songs
            if i not in self.ready_ids and ready(self.all[i]):
                self.ready_ids.add(i)
        for i in list(self.analysing):
            if i not in self.ready_ids and i in self.all and ready(self.all[i]):
                self.ready_ids.add(i)
        blocked = {int(x) for x in (read_json(DATA / "blocklist.json", {}) or {}).get("ids", [])}
        keep = (self.ready_ids - blocked) | queued       # blocklist: concert/live recordings etc. (requests still play)
        self.planner.lib = {i: t for i, t in self.all.items() if i in keep and t.get("d") is not None and t.get("o")}

    def analyser(self):
        """Analyses queued requests one by one: Demucs (GPU via .venv-gpu, or CPU) + lyrics, then the voice map
        and features with the main venv. Below-normal priority; output in data/request_analysis.log."""
        here = Path(__file__).parent
        while True:
            i = self.ana_q.get()
            t0 = time.time()
            with open(DATA / "request_analysis.log", "a", encoding="utf-8") as log:
                log.write(f"\n=== {time.strftime('%H:%M:%S')} {ap.label(self.all.get(i, {}))} (id {i}) [{LOCAL_ANALYSIS}]\n")
                log.flush()
                demucs = [str(GPU_PY), "analyze_song.py", "--gpu", "--ids", str(i)] if LOCAL_ANALYSIS == "gpu" else \
                         [sys.executable, "analyze_song.py", "--ids", str(i)]
                env = {**os.environ, "PYTHONIOENCODING": "utf-8", "AIDJ_THREADS": "2"}
                try:
                    beats = [str(GPU_PY if GPU_PY.exists() else sys.executable), "beats_local.py", "--ids", str(i)]
                    with file_lock(DATA / "gpu_analysis", timeout=1800):   # one GPU analysis at a time (upgrade_lowq2)
                        for cmd in (demucs, beats, [sys.executable, "vad_pass.py"], [sys.executable, "bpm_fix.py"],
                                    [sys.executable, "song_feats.py"]):
                            subprocess.run(cmd, cwd=str(here), stdout=log, stderr=subprocess.STDOUT, env=env,
                                           creationflags=0x00004000, timeout=900)
                except Exception as e:  # noqa: BLE001
                    log.write(f"! {type(e).__name__}: {e}\n")
                ok = (DATA / "analysis" / f"{i}.json").exists()
                log.write(f"=== {'done' if ok else 'FAILED'} in {time.time() - t0:.0f}s\n")
            if ok:
                ap.feed(f"request analysed: {ap.label(self.all.get(i, {}))} - smart transitions from now on", "sys")
            else:
                self.analysing.discard(i)    # Colab conveyor can still do it

    def pick(self, cur: dict | None, exclude: set[int], fast: bool = False) -> tuple[dict | None, str]:
        """The DJ's up_next first (planner consumes it), else the AI queue's head (what the booth shows),
        else a fresh planner pick. Excluded ids (cut-only songs) are dropped from the AI queue."""
        self.refresh_lib()
        q = read_json(QUEUE, DEFAULT_QUEUE) or {}
        skip = set(q.get("skip", []))
        if not q.get("up_next"):
            with self.fc_lock:
                if ap.BLENDMAP:
                    self._blend_first(cur, set(exclude) | skip)
                while self.forecast:
                    x = self.forecast.pop(0)
                    self.fc_ver += 1
                    self.fc_dirty = True
                    t = self.all.get(x["i"])
                    if t and x["i"] in exclude and x["i"] not in skip and hasattr(self._tl, "popped"):
                        self._tl.popped.append(x)                 # tried this slot: back afterwards
                        continue
                    if not t or x["i"] in exclude or x["i"] in skip or x["i"] in self.s.get("history", [])[-200:]:
                        continue
                    if x.get("src") != "request" and dj_brief.banned(t):
                        continue
                    if x.get("src") != "request" and not self._fits(t):
                        continue                  # queued before a mood switch
                    if any(y["i"] == x["i"] for k in ("soon", "cooldown") for y in q.get(k, [])):
                        # a request (or a guest asked for this AI pick meanwhile): it plays now, out of its lane
                        def drop(qq, i=x["i"]):
                            for k in ("soon", "cooldown"):
                                qq[k] = [y for y in qq.get(k, []) if y["i"] != i]
                        update_json(QUEUE, DEFAULT_QUEUE, drop)
                    if hasattr(self._tl, "popped"):
                        self._tl.popped.append(x)
                    return t, x.get("why") or "AI queue"
        exclude = set(exclude) | skip
        import copy
        hist = self.s.get("history", [])
        # excluded songs are removed from THIS pick on a private copy of the planner (Planner.exclude). Never
        # fake them into the history: that padded the repeat gaps and let the encore rule bring an excluded or
        # ✕'d song back (11-30 22:41, 'Окадар'). Before that, they were written to the REAL history and became
        # permanent phantom plays.
        sim = copy.copy(self.planner)
        sim.s = dict(self.s, history=list(hist))
        sim.exclude = set(exclude)
        sim.no_llm = fast                         # hurry: the planner's own top pick, no DeepSeek round trip
        lanes = ("up_next", "soon", "cooldown")
        with self.pick_lock:
            work = copy.deepcopy(read_json(QUEUE, DEFAULT_QUEUE) or DEFAULT_QUEUE)
            for k in ("soon", "cooldown"):              # vetoed by the DJ: a guest re-request doesn't bring it back
                work[k] = [x for x in work.get(k, []) if x["i"] not in skip]
            before = {k: {x["i"] for x in work.get(k, [])} for k in lanes}
            res = sim.pick(cur, self.mood, work)
            gone = {k: before[k] - {x["i"] for x in work.get(k, [])} for k in lanes}
            if any(gone.values()):
                def commit(q):
                    for k, ids in gone.items():
                        if ids:
                            q[k] = [x for x in q.get(k, []) if x["i"] not in ids]
                update_json(QUEUE, DEFAULT_QUEUE, commit)
        return res or (None, "")

    def _fits(self, t: dict) -> bool:
        """The booth mood allows this song (Auto: anything but WhiteGirl Pop)."""
        if self.mood in ap.BUCKETS:
            return ap.mood_fits(t, self.mood)
        return t.get("m") != "P"

    def _blend_first(self, cur: dict | None, out: set[int]):
        """Blend switch on (call with fc_lock held): the first AI pick in the queue that blends out of cur comes
        first. Never past a request; nothing moves when none blends. Map lookups only."""
        for k, x in enumerate(self.forecast):
            if x.get("src") == "request":
                return
            t = self.all.get(x["i"])
            if t and x["i"] not in out and self._fits(t) and ap.blend_code(cur, t) not in ("d", "c", "n"):
                if k:
                    self.forecast.insert(0, self.forecast.pop(k))
                return

    def _blend_chain(self, last: dict | None, base: list[dict]) -> list[dict]:
        """Blend switch on: kept AI picks that no longer blend with the song before them (NEXT changed) are
        replaced by fresh picks; requests always stay."""
        out = []
        for x in base:
            t = self.all[x["i"]]
            if x.get("src") == "request" or ap.blend_code(last, t) not in ("d", "c", "n"):
                out.append(x)
                last = t
        return out

    def _too_recent(self, b: dict, why: str) -> bool:
        """Last guard for every AI pick (planner, AI queue, retries): the same song (by title key) within the
        last S_REPEAT_AFTER plays is refused. Requests / the DJ's own picks are exempt. 11-30 22:41: 'Окадар'
        played again 8 songs after a backup pick had played it, picked during the no-blend retries."""
        w = why.lower()
        if "request" in w or "queue (" in w or w.startswith("queue"):
            return False
        k = ap.song_key(b)
        recent = [self.all[i] for i in self.s.get("history", [])[-ap.S_REPEAT_AFTER:] if i in self.all]
        # 2026-12-01: also the same song under another spelling / a second copy ('Edin na million' = 'Един на милион')
        try:
            twins = self.planner.twin_keys([t["i"] for t in recent])
        except Exception:  # noqa: BLE001  (never block a pick on this check)
            twins = set()
        if k in twins or any(ap.song_key(t) == k for t in recent):
            print(f"  {ap.label(b)}: played in the last {ap.S_REPEAT_AFTER} songs - not again", flush=True)
            return True
        return False

    def _requeue_fc(self, nx: dict | None):
        """AI-queue songs this planning took out but didn't use (no blend here / render failed) go back to the
        front of the AI queue for the next slot - before 11-30 they vanished from the booth's Up next. A song
        that failed 3 slots is dropped."""
        popped = getattr(self._tl, "popped", None) or []
        self._tl.popped = []
        used = nx["b"]["i"] if nx else None
        hist = set(self.s.get("history", [])[-200:])
        back = []
        with self.fc_lock:
            have = {x["i"] for x in self.forecast}
            for x in popped:
                if x["i"] == used or x["i"] in hist or x["i"] in have or x["i"] in {y["i"] for y in back}:
                    continue
                x = dict(x, tries=x.get("tries", 0) + 1)
                if x["tries"] < 3:
                    back.append(x)
            if back:
                self.forecast[0:0] = back
                self.fc_ver += 1
                self.fc_dirty = True
        if back:
            print(f"  back in the AI queue (try later): {[ap.label(self.all.get(x['i'])) for x in back]}", flush=True)

    def restore_queue(self, items: list[tuple[str, dict]]):
        """Put requests / DJ-queued songs back at the front of their lane (votes + requesters kept)."""
        if not items:
            return
        def fn(q):
            for lane, x in reversed(items):
                if not any(y["i"] == x["i"] for k in ("up_next", "soon", "cooldown") for y in q.get(k, [])):
                    q.setdefault(lane, []).insert(0, x)
        update_json(QUEUE, DEFAULT_QUEUE, fn)
        print(f"  back in the queue: {[x['i'] for _, x in items]}", flush=True)

    def plan_next(self, cur: dict, start: float, not_before: float, target: float | None = None,
                  earliest: bool = False, prefer: tuple[dict, str] | None = None,
                  avoid: set[int] | None = None, smooth: bool = False, hurry: bool = False) -> dict | None:
        """-> {"b", "c", "y", "info", "why"} for a checked transition out of cur, or None.
        pick() takes a song out of queue.json as soon as it is TRIED; a request that is tried but not used
        (no clean exit before not_before, render rejected) goes back to its lane (2026-11-30 live test:
        two guest requests vanished when the DJ pressed "Mix now")."""
        snap = {x["i"]: (k, x) for k in ("up_next", "soon", "cooldown")
                for x in (read_json(QUEUE, DEFAULT_QUEUE) or {}).get(k, [])}
        tried: set[int] = set(avoid or ())
        nx = None
        try:
            self._tl.popped = []
            nx = self._plan_next(cur, start, not_before, target, earliest, prefer, tried, smooth, hurry)
            self._requeue_fc(nx)
            return nx
        finally:
            used = nx["b"]["i"] if nx else None
            if used in snap:
                self.taken[used] = snap[used]
            self.restore_queue([snap[i] for i in tried if i in snap and i != used])

    def _plan_next(self, cur, start, not_before, target, earliest, prefer, exclude: set[int],
                   smooth: bool = False, hurry: bool = False) -> dict | None:
        target = target if target is not None else ap.play_target(cur, self.planner.block_name(self.mood))
        cut_only = None                    # (b, why, cs): a song reachable only by a cut - last resort
        for attempt in range(9):
            if attempt == 0 and prefer:    # "Mix now": into the song the booth already shows as next
                b, why = prefer
            else:
                b, why = self.pick(cur, exclude, fast=hurry or attempt > 0)   # retries: no DeepSeek (~1 s each)
            if not b:
                if cut_only:
                    b, why, cs = cut_only
                    cut_only = None
                    return self._render_best(cur, b, why, cs, llm=not (earliest or hurry))
                return None
            exclude.add(b["i"])
            if b["i"] == cur["i"]:
                continue
            if self._too_recent(b, why):
                continue
            if b["i"] not in self.ready_ids or cur["i"] not in self.ready_ids:
                nx = self.fade_plan(cur, b, start, not_before, target, earliest)   # a request without stems (yet)
                if nx:
                    nx["why"] = why
                    return nx
                continue
            try:
                cs = plan.candidates(cur, b, start, target, self.last_types[-2:], self.planner.block_name(self.mood),
                                    early=earliest, min_h=not_before + LEAD)   # exits the clip can still reach
            except Exception as e:  # noqa: BLE001
                print(f"! candidates failed {b['i']}: {e}", flush=True)
                continue
            cs = [c for c in cs if c["exit"]["h"] - c["pre"] - LEAD >= not_before]
            if not cs:
                continue
            if earliest:                   # "Mix out soon": the first clean exit, not the best-scoring one
                h0 = min(c["exit"]["h"] for c in cs)
                cs = [c for c in cs if c["exit"]["h"] <= h0 + 4]
            is_request = "request" in why.lower() or "queue" in why.lower()
            # no real blend (only cuts / tempo-mismatch drum handovers): try another song first - the host
            # hates cuts ("zero vibe", 11-30 "cutting flow too fast, forced"). Simulated night: 9/60 first picks
            # can't blend, 5 of them have a blendable alternative within 1-7 more picks.
            blend = any(c["type"] in ("intro_under_line", "outro_intro") for c in cs)
            # plan.REACH (off by default): every entry into B leaves B without a usable exit of its own (the
            # next plan would be a quick plan -> cut / crossfade / plain fade): not a blend, try another song.
            # As a last resort it ranks below any pair whose entry leaves B room. The song the booth already
            # shows as next ("Mix now", a later exit after slow planning) is kept, as before.
            reach = not plan.REACH or any(c.get("reach", True) for c in cs)
            if plan.REACH and not reach and not (attempt == 0 and prefer):
                blend = False
                print(f"  {ap.label(b)}: no entry leaves it a clean exit", flush=True)
            if (BRIDGE and is_request and all(c["type"] == "phrase_cut" for c in cs) and not hurry
                    and "▶ next" not in why and not (attempt == 0 and prefer)):
                # a pinned song / request reachable only by a hard cut (12-01 live: Djeale -> pinned Окадар, a cut,
                # and Mix out soon into it, a cut again): one AI-queue song that blends in from cur and out into
                # it plays first; plan_next puts the request back at the front of its lane (one song later)
                br = self._bridge(cur, b, start, not_before, target, exclude, earliest)
                if br:
                    return br
            if not blend and not is_request and not hurry and attempt < 8:
                # user: cuts = "zero vibe". A different song that blends beats the planner's first choice.
                if cut_only is None or ((_fallback_rank(cs) > _fallback_rank(cut_only[2])) if plan.REACH else
                                        (any(c["type"] == "drum_handover" for c in cs)
                                         and all(c["type"] == "phrase_cut" for c in cut_only[2]))):
                    cut_only = (b, why, cs)              # fallback: a drum handover beats a hard cut
                print(f"  {ap.label(b)}: no blend possible - trying another song", flush=True)
                continue
            nx = self._render_best(cur, b, why, cs, llm=not (earliest or hurry))
            if nx:
                return nx
        if cut_only:
            b, why, cs = cut_only
            return self._render_best(cur, b, why, cs, llm=not (earliest or hurry))
        return None

    def _bridge(self, cur: dict, req: dict, start: float, not_before: float, target: float, exclude: set[int],
                earliest: bool = False) -> dict | None:
        """A song between cur and a request that only a hard cut could reach: the first song with a real
        transition (not a cut) from cur AND one into the request. Tried: the AI queue, then songs that fit the
        block, closest to cur's tempo (12-01 Djeale -> Окадар: 8 of 60 hits blend both ways, none of the 6 AI-queue
        songs did). -> the rendered plan cur -> bridge, or None."""
        blk = self.planner.block_name(self.mood)
        with self.fc_lock:
            pool = [x["i"] for x in self.forecast]
        try:
            pool += [t["i"] for t in self.mood_pool(cur)]
        except Exception as e:  # noqa: BLE001
            print(f"! bridge pool: {e}", flush=True)
        smooth = lambda cs: any(c["type"] != "phrase_cut" for c in cs)  # noqa: E731
        t_end, tried, seen = time.time() + BRIDGE_BUDGET[bool(earliest)], 0, set()
        for i in pool:
            c_ = self.all.get(i)
            if (not c_ or i in seen or i in exclude or i in (cur["i"], req["i"]) or i not in self.ready_ids
                    or self._too_recent(c_, "")):
                continue
            seen.add(i)
            if tried >= BRIDGE_TRIES or time.time() > t_end:
                break
            tried += 1
            try:
                cs = plan.candidates(cur, c_, start, target, self.last_types[-2:], blk, early=earliest,
                                     min_h=not_before + LEAD)
                cs = [c for c in cs if c["exit"]["h"] - c["pre"] - LEAD >= not_before]
                if not smooth(cs):                  # the hard side first: most songs fail here
                    continue
                out = plan.candidates(c_, req, 0.0, ap.play_target(c_, blk), [], blk)
            except Exception as e:  # noqa: BLE001
                print(f"! bridge candidates {i}: {e}", flush=True)
                continue
            if not (smooth(cs) and smooth(out)):
                continue
            nx = self._render_best(cur, c_, f"bridge into {ap.label(req)} (only a hard cut reached it)",
                                   [c for c in cs if c["type"] != "phrase_cut"], llm=not earliest)
            if nx:
                with self.fc_lock:                  # it leaves the AI queue: it plays now
                    self.forecast = [x for x in self.forecast if x["i"] != i]
                    self.fc_ver += 1
                    self.fc_dirty = True
                ap.feed(f"🌉 {ap.label(req)} only had a hard cut from {ap.label(cur)}: "
                        f"{ap.label(c_)} bridges first, then {ap.label(req)}", "dj")
                return nx
        print(f"  no bridge into {ap.label(req)} ({tried} songs tried): a hard cut it is", flush=True)
        return None

    def _render_best(self, cur: dict, b: dict, why: str, cs: list[dict], llm: bool = True) -> dict | None:
        if cs:
            blk = self.planner.block_name(self.mood)
            tp = ap.play_target(cur, blk)
            if llm:
                c0, how, src = chooser.choose(cur, b, cs, {"mood": self.mood, "block": blk,
                                                           "target_play_time": f"{int(tp) // 60}:{int(tp) % 60:02d}"})
            else:
                c0, how, src = cs[0], "", "score"
            # who chose and how long it took ("deepseek 3.2s" / "sonnet 12.0s" / "score"), for slow-night checks
            print(f"  transition choice for {ap.label(b)}: {src} -> {c0['type']}"
                  f"{' (not the top score)' if c0 is not cs[0] else ''}", flush=True)
            order = [c0] + [c for c in cs if c is not c0][:3]
            for c in order:
                tries = [self.pick_recipe(c, cur)] if RECIPES else ["classic"]
                if tries[0] != "classic":
                    tries.append("classic")        # a recipe that fails the checks: the classic version instead
                for recipe in tries:
                    t0 = time.time()
                    cr = dict(c, recipe=recipe)
                    try:
                        y, info = rm.render_plan(cur, b, cr, lead=LEAD, tail=TAIL)
                    except Exception as e:  # noqa: BLE001
                        print(f"! render failed {cur['i']}->{b['i']} {c['type']}/{recipe}: {e}", flush=True)
                        continue
                    ok, msg = check(y, info, cr)
                    print(f"  {c['type']:16s} {recipe:11s} {msg}  ({time.time() - t0:.1f}s)", flush=True)
                    if ok:
                        return {"b": b, "c": cr, "y": y, "info": info,
                                "why": why + (f" · {how}" if how and c is c0 else ""), "src": src}
        return None

    def pick_recipe(self, c: dict, cur: dict) -> str:
        """Rotate the stem recipes (render_mix.RECIPES_*): never one of the last 2 used, else random among
        those that fit this candidate. The recipe is recorded when the transition actually plays (_announce)."""
        import random
        fits = rm.recipes_for(c, 4 * 60.0 / float(cur["b"]))
        recent = self.recipe_hist[-2:]
        fresh = [r for r in fits if r not in recent] or fits
        return random.choice(fresh)

    def refill_forecast(self):
        """Simulate the planner ahead (same algorithm + DeepSeek) from the last song of the line:
        NEXT -> the DJ's up_next -> kept AI items -> new picks, until FORECAST_N AI/request items."""
        import copy
        with self.fc_lock:
            ver, full = self.fc_ver, self.fc_full
            self.fc_dirty, self.fc_full = False, False
            base = [] if full else list(self.forecast)
        q = copy.deepcopy(read_json(QUEUE, DEFAULT_QUEUE) or DEFAULT_QUEUE)
        skip = set(q.get("skip", []))
        up = [x["i"] for x in q.get("up_next", [])]
        sim = copy.copy(self.planner)
        sim.s = copy.deepcopy(self.s)
        sim.no_llm = full                 # mood switch / new brief: the booth shows the new queue in ~1-2 s, not
        hist = sim.s.setdefault("history", [])   # after 6 DeepSeek round trips (~90 s); top-ups still use it
        mood = self.mood
        line = [self.nxt["b"]] if self.nxt else []
        line += [self.all[i] for i in up if i in self.all]
        last = self.cur
        for t in line:
            if t and t["i"] not in hist[-3:]:
                sim.played(t, mood)
            last = t or last
        base = [x for x in base if x["i"] not in skip and x["i"] not in up and x["i"] in self.all
                and x["i"] not in hist[-200:]]
        if ap.BLENDMAP:
            base = self._blend_chain(last, base)
        for x in base:
            sim.played(self.all[x["i"]], mood)
            last = self.all[x["i"]]
            if x.get("src") == "request":
                for k in ("soon", "cooldown"):
                    q[k] = [y for y in q.get(k, []) if y["i"] != x["i"]]
        q["up_next"] = []
        sim.exclude = set(skip)          # ✕'d by the DJ: never picked (not faked into the history, see pick())
        items = list(base)
        while len(items) < FORECAST_N:
            b, why = sim.pick(last, mood, q)
            if not b:
                break
            items.append({"i": b["i"], "why": why, "src": "request" if "request" in why.lower() else "ai"})
            sim.played(b, mood)
            last = b
        with self.fc_lock:
            if ver != self.fc_ver:          # an item was taken meanwhile: recompute from the new state
                self.fc_dirty = True
                return
            self.forecast = items
        self.write_forecast()

    def write_forecast(self):
        out = []
        for x in self.forecast:
            t = self.all.get(x["i"]) or {}
            out.append({"i": x["i"], "title": ap.label(t), "why": x.get("why", ""), "bpm": t.get("b"),
                        "tier": t.get("tier"), "era": t.get("y"), "energy": t.get("e"), "src": x.get("src", "ai")})
        write_json(FORECAST, {"ts": time.strftime("%H:%M:%S"), "items": out})

    def forecaster(self):
        """Keeps the AI queue full; re-plans when the DJ edits queue.json or changes the mood."""
        last_q, last_mood, last_brief = None, self.mood, dj_brief.mtime()
        while True:
            try:
                dj_brief.tick()                        # expired brief rules out (a timed mood switches back)
                bm = dj_brief.mtime()
                if bm != last_brief:                   # booth chat / ✕ learning: bans can void queued AI picks
                    last_brief, self.fc_dirty, self.fc_full = bm, True, True
                qm = QUEUE.stat().st_mtime if QUEUE.exists() else 0
                if qm != last_q:
                    if last_q is not None:
                        self.fc_dirty = True
                    last_q = qm
                if self.mood != last_mood:
                    last_mood, self.fc_dirty, self.fc_full = self.mood, True, True
                if self.fc_dirty and self.cur is not None:
                    self.refill_forecast()
            except Exception as e:  # noqa: BLE001
                print("! forecast", type(e).__name__, e, flush=True)
                time.sleep(5)
            time.sleep(1)

    def fade_plan(self, a: dict, b: dict, start: float, not_before: float, target: float,
                  earliest: bool = False) -> dict | None:
        """Safe plain transition when a song has no stems: A leaves right after a sung line if A is analysed
        (else at its outro cue), 6 s equal-power crossfade, B from its start."""
        h = None
        an = plan.load_analysis(a["i"])
        if an:
            ex = [e for e in plan.exits(a, an, start, target, earliest)
                  if e["h"] - LEAD >= not_before and e["h"] <= an["len"] - 12]
            if ex:
                h = (min(e["h"] for e in ex) if earliest else
                     min(ex, key=lambda e: abs(e["h"] - start - target) - min(e["gap"], 8))["h"])
        if h is None:
            L = float(a.get("l") or 200)
            if earliest:               # DJ pressed "Mix out soon" on an unanalysed song: go now, plain fade
                h = min(not_before + LEAD, L - 10)
            else:
                h = min(max(float(a.get("o") or L - 20), not_before + LEAD), L - 10)
        if h - LEAD < not_before - 0.5:
            return None                # the song ends before a safe exit: the run loop's emergency fade instead
        X = 6.0
        ga, gb = self.song_gain(a), self.song_gain(b)
        A = rm.decode(a["f"], h - LEAD, LEAD + X) * ga
        B = rm.decode(b["f"], 0.0, X + TAIL) * gb
        nL, nX = int(LEAD * SR), int(X * SR)
        if len(A) < nL + nX // 2 or len(B) < nX:
            print(f"! fade_plan: file shorter than expected ({ap.label(a)} / {ap.label(b)})", flush=True)
            return None
        A = np.pad(A, ((0, max(0, nL + nX - len(A))), (0, 0)))[:nL + nX]
        B = np.pad(B, ((0, max(0, nX + 1 - len(B))), (0, 0)))
        t_ = np.linspace(0, np.pi / 2, nX, dtype=np.float32)[:, None]
        mix = A[nL:] * np.cos(t_) + B[:nX] * np.sin(t_)
        y = rm.limiter(np.concatenate([A[:nL], mix, B[nX:]]).astype(np.float32))
        c = {"type": "crossfade", "exit": {"h": h, "text": "", "kind": "cue", "gap": 0, "play": h - start},
             "entry": {"at": 0.0, "text": "", "kind": "intro"}, "pre": 0.0, "vocal_overlap_s": 0}
        info = {"a_from": round(h - LEAD, 3), "b_end": round(len(B) / SR, 3), "b_start": 0.0,
                "transition_at": LEAD, "ga": ga, "gb": gb}
        return {"b": b, "c": c, "y": y, "info": info, "why": "", "src": "fallback"}

    def _on_air(self) -> dict | None:
        """The song the speakers play right now (the timeline, like publish())."""
        if not (self.out and self.timeline):
            return self.cur
        g = self.out.played
        return next((x for x in reversed(self.timeline) if x["g0"] <= g), self.timeline[0])["t"]

    def _too_late(self) -> bool:
        """Between pushing a transition clip and the speakers reaching it, self.cur is already the NEXT song
        while the booth still shows the old one (review: "Mix out soon" there planned B -> B, "Not this one"
        vetoed B but it played anyway)."""
        air = self._on_air()
        if self.cur and air and air["i"] != self.cur["i"]:
            ap.feed("too late - the next song is mixing in right now; press again once it plays", "warn")
            return True
        return False

    def _run_skip(self, fn):
        """Booth skips run here: one at a time, errors reported, and if a skip cancelled the background plan
        (gen bumped) without leaving a new one, plan normally again - else the song plays to its end into the
        emergency fade (review #3)."""
        if not self.skip_lock.acquire(blocking=False):
            ap.feed("one moment - still working on the last button press", "warn")
            return
        try:
            g0, body = self.gen, self.body
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                ap.feed(f"⚠ {fn.__name__} failed ({type(e).__name__}) - planning normally", "warn")
            if self.gen != g0 and body is self.body and body is not None and body.get("end") is None:
                self.gen += 1
                threading.Thread(target=self._plan_bg, args=(self.cur, self.cur_start, self.box, self.gen),
                                 daemon=True).start()
        finally:
            self.skip_lock.release()

    def _discard(self, nx: dict | None):
        """A rendered plan that will not play: the request/DJ pick it took out of queue.json goes back
        (review #2: a superseded background plan lost its request)."""
        if not nx:
            return
        i = nx["b"]["i"]
        live = {t["i"] for t in (self.cur, (self.nxt or {}).get("b")) if t}
        if i in self.taken and i not in live:
            self.restore_queue([self.taken.pop(i)])

    def _quick_pick(self, cur: dict | None) -> tuple[dict, str]:
        """Emergency pick in the audio thread (seconds of buffer left): no DeepSeek, no waiting on the
        queue.json lock. The DJ's up_next head, else the AI queue head, else a random ready song."""
        import random
        cid = cur["i"] if cur else None
        try:
            q = read_json(QUEUE, DEFAULT_QUEUE) or {}
            for x in q.get("up_next", []):
                t = self.all.get(x["i"])
                if t and x["i"] != cid:
                    def drop(qq, i=x["i"]):
                        qq["up_next"] = [y for y in qq.get("up_next", []) if y["i"] != i]
                    threading.Thread(target=update_json, args=(QUEUE, DEFAULT_QUEUE, drop), daemon=True).start()
                    return t, "queue"
            skip = set(q.get("skip", []))
            with self.fc_lock:
                for k, x in enumerate(self.forecast):
                    t = self.all.get(x["i"])
                    if t and x["i"] != cid and x["i"] not in skip and (x.get("src") == "request" or self._fits(t)) \
                            and not self._too_recent(t, x.get("why") or "AI queue"):
                        self.forecast.pop(k)
                        self.fc_ver += 1
                        self.fc_dirty = True
                        return t, x.get("why") or "AI queue"
        except Exception as e:  # noqa: BLE001
            print(f"! quick pick: {e}", flush=True)
        return random.choice(self.mood_pool(cur)[:15]), "emergency pick"

    def mood_pool(self, cur: dict | None) -> list[dict]:
        """Fallback candidates that respect the booth mood (or the Auto Wave block), most popular first, close
        to cur's tempo. 2026-11-30 20:20: with Modern Club set, a restart's emergency pick played a random
        2000s kyuchek ('6 bez 10') and the planner-failed fallback followed it with another kyuchek."""
        import transitions as tx
        hist = set(self.s.get("history", [])[-200:])
        cid = cur["i"] if cur else None
        fo = ap._foreign_ok(ap._brief_rules())
        pop = self.mood == "P"                    # WhiteGirl Pop: only that bucket; otherwise never it
        # never the blocklist (live recordings), the ✕ list, muffled files or the host's chat bans (12-01 review,
        # verified: the planner filtered them, this fallback didn't). Each filter is dropped if it empties the pool.
        no = {int(x) for x in (read_json(DATA / "blocklist.json", {}) or {}).get("ids", [])}
        no |= set((read_json(QUEUE, DEFAULT_QUEUE) or {}).get("skip", [])) | ap.muffled_ids()
        base = [t for i, t in self.all.items() if i in self.ready_ids and i not in hist and i != cid
                and (t.get("m") == "P") == pop and (fo or pop or not t.get("foreign"))]
        base = [t for t in base if t["i"] not in no] or base
        rules = ap._brief_rules()
        if rules and any(r.get("kind") == "ban" for r in rules):
            import dj_brief
            base = [t for t in base if not dj_brief.banned(t, rules)] or base
        if self.mood in ap.BUCKETS:
            want = [t for t in base if ap.mood_fits(t, self.mood)]
        else:
            flt = self.planner.block()[4]
            want = [t for t in base if flt(t)]
        pool = want or base or [t for t in self.all.values() if t["i"] != cid]
        def key(t):
            gap = tx.bpm_gap(cur.get("b", 0), t.get("b", 0)) if cur and cur.get("b") and t.get("b") else 0.0
            return -float(t.get("p") or 0) + 20 * max(0.0, gap - 0.06)
        return sorted(pool, key=key)

    def skip_next(self):
        """Booth "Not this one" on the locked NEXT song: re-plan the same slot with another song (the DJ's
        up_next first, else the AI queue). The vetoed song is never auto-picked tonight; a vetoed request is
        dropped (the DJ decided)."""
        body, old = self.body or {}, self.nxt
        if self._too_late():
            return
        if body.get("t") is None or body.get("t") is not self.cur:
            return
        if not old:
            ap.feed("✕ the next song is still being planned - try again in a few seconds", "warn")
            return
        if float(old["info"]["a_from"]) <= float(body.get("pos") or 0) + 0.5:
            ap.feed("✕ too late - the next song is already mixing in", "warn")
            return
        self.gen += 1
        gen = self.gen
        vid = old["b"]["i"]
        self.taken.pop(vid, None)
        try:
            update_json(QUEUE, DEFAULT_QUEUE, lambda q: q.__setitem__("skip", ([x for x in q.get("skip", []) if x != vid] + [vid])[-300:]))
        except Exception as e:  # noqa: BLE001  (the re-plan below excludes it anyway)
            print(f"! skip list: {e}", flush=True)
        ctx = {"block": self.planner.block_name(self.mood), "mood": self.mood, "time": time.strftime("%H:%M"),
               "now_playing": ap.label(self.cur)}
        threading.Thread(target=dj_brief.learn_from_veto, args=(dict(old["b"]), ctx), daemon=True).start()
        bk, self.backup = self.backup, None
        pos = float(body.get("pos") or self.cur_start)
        # the ready backup is an AI-queue song: not when the host has a song in Up next (the booth says "Up next
        # first"), nor one ✕'d since it was rendered (12-01 review, verified)
        qn = read_json(QUEUE, DEFAULT_QUEUE) or {}
        if bk and (qn.get("up_next") or bk["nx"]["b"]["i"] in set(qn.get("skip", []))):
            bk = None
        if (bk and bk["cur"] == self.cur["i"] and bk["nx"]["b"]["i"] != vid and body is self.body
                and bk["nx"]["info"]["a_from"] > float(body.get("pos") or pos) + 2):
            nx, item = bk["nx"], bk["item"]
            self.box["res"] = nx                            # commit first: the queue writes below can wait on a lock
            self.nxt = nx
            body["end"] = nx["info"]["a_from"]
            with self.fc_lock:                              # it leaves the AI queue: it plays now
                self.forecast = [x for x in self.forecast if x["i"] != item["i"]]
                self.fc_ver += 1
                self.fc_dirty = True
            def drop(qq, i=item["i"]):
                for k in ("soon", "cooldown"):
                    qq[k] = [y for y in qq.get(k, []) if y["i"] != i]
            update_json(QUEUE, DEFAULT_QUEUE, drop)
            ap.feed(f"✕ not {ap.label(old['b'])} → {ap.label(nx['b'])} · {nx['c']['type']} (backup, ready)", "dj")
            threading.Thread(target=self._plan_backup, args=(self.cur, self.cur_start, pos + AHEAD_S + 6, gen,
                                                             {vid, nx["b"]["i"]}), daemon=True).start()
            return
        ap.feed(f"✕ not {ap.label(old['b'])} - picking another song for this slot", "dj")
        nx = self.plan_next(self.cur, self.cur_start, pos + 3, avoid={vid}, smooth=True)
        if nx and gen == self.gen and self.body is body and nx["info"]["a_from"] > float(body.get("pos") or 0) + 0.5:
            self.box["res"] = nx
            self.nxt = nx
            body["end"] = nx["info"]["a_from"]
            ap.feed(f"next: {ap.label(nx['b'])} · {nx['c']['type']} (replaces the skipped song)")
            threading.Thread(target=self._plan_backup, args=(self.cur, self.cur_start, pos + AHEAD_S + 6, gen,
                                                             {vid, nx["b"]["i"]}), daemon=True).start()
        else:
            self._discard(nx)
            if gen == self.gen:
                ap.feed("✕ no other clean transition in time - keeping the planned next song", "warn")

    def jump_block(self, name: str):
        """Booth night plan (12-01, host: every block choosable, then on automatically): the auto wave continues
        from block `name` with its full length. Switches a manual mood back to Auto. The AI queue is rebuilt; the
        NEXT song stays (it is already rendered) unless the mood switch logic replaces it."""
        def clear(x):   # update_json keeps a returned value: return nothing
            x.pop("block", None)
            x["mood"] = "auto"
        update_json(CONTROL, DEFAULT_CONTROL, clear)
        names = [b[0] for b in ap.BLOCKS]
        if name not in names:
            return
        i = names.index(name)
        self.s["wave_i"], self.s["wave_left"], self.s["cur_block"] = i, ap.BLOCKS[i][1], name
        self.planner.s = self.s
        self.mood = "auto"
        self.fc_dirty = self.fc_full = True
        self.mood_ack = {"mood": "block:" + name, "t": round(time.time(), 1),
                         "msg": f"{name} now ({ap.BLOCKS[i][1]} songs), then the night goes on by itself"}
        ap.feed(f"night plan → {name} ({ap.BLOCKS[i][1]} songs), then on automatically", "dj")

    def mood_replan(self):
        """Booth mood switch -> _mood_replan, then state.json `mood_ack` {mood, t, msg}: the booth shows the outcome
        when it lands instead of guessing with a 15 s timer (12-01)."""
        mood = self.mood
        msg = self._mood_replan()
        self.mood_ack = {"mood": mood, "t": round(time.time(), 1), "msg": msg or "the next song already fits"}

    def _mood_replan(self) -> str | None:
        """Booth mood switch: the planned NEXT was chosen for the old mood -> another song that fits, if there is
        time. Not a veto: the old song is neither blocked nor learned from. Requests / the DJ's picks stay."""
        mood, body, old = self.mood, self.body or {}, self.nxt
        if not old or body.get("t") is None or body.get("t") is not self.cur:
            return "the new mood starts with the next pick"
        air = self._on_air()
        if self.cur and air and air["i"] != self.cur["i"]:
            return "the next song is mixing in already: the new mood starts after it"
        why = str(old.get("why") or "").lower()
        if "request" in why or why.startswith(("queue", "dj")):
            return f"next is your pick / a request ({ap.label(old['b'])}): the new mood starts after it"
        if self._fits(old["b"]):   # P -> auto too
            return f"the next song already fits ({ap.label(old['b'])})"
        pos = float(body.get("pos") or self.cur_start)
        left = float(old["info"]["a_from"]) - pos
        name = ap.BUCKETS.get(mood, "Auto Wave").replace("_", " ")
        if left < 20:
            ap.feed(f"mood → {name}: too late to change {ap.label(old['b'])} - the new mood starts after it", "dj")
            return f"too late to change {ap.label(old['b'])}: the new mood starts after it"
        self.gen += 1
        gen = self.gen
        self.backup = None
        ap.feed(f"mood → {name}: {ap.label(old['b'])} doesn't fit - re-planning the next song", "dj")
        nx = self.plan_next(self.cur, self.cur_start, pos + 3, avoid={old["b"]["i"]}, smooth=True, hurry=left < 60)
        if nx and gen == self.gen and self.body is body and nx["info"]["a_from"] > float(body.get("pos") or 0) + 0.5:
            self.box["res"] = nx
            self.nxt = nx
            body["end"] = nx["info"]["a_from"]
            self._discard(old)
            ap.feed(f"next: {ap.label(nx['b'])} · {nx['c']['type']} (new mood)")
            threading.Thread(target=self._plan_backup, args=(self.cur, self.cur_start, pos + AHEAD_S + 6, gen,
                                                             {old["b"]["i"], nx["b"]["i"]}), daemon=True).start()
            return f"next: {ap.label(nx['b'])}"
        self._discard(nx)
        if gen == self.gen:
            ap.feed(f"mood → {name}: no clean transition in time - keeping {ap.label(old['b'])}", "warn")
        return f"no clean transition in time: keeping {ap.label(old['b'])}, the new mood starts after it"

    def skip_now(self):
        """Booth "Mix now": re-plan out of the current song at the earliest safe point."""
        body = self.body or {}
        if self._too_late():
            return
        if body.get("t") is None or body.get("t") is not self.cur:
            return
        self.gen += 1
        gen = self.gen
        pos = float(body.get("pos") or self.cur_start)
        ap.feed("⏭ mix-out requested - rendering the earliest clean transition", "sys")
        self.backup = None
        old = self.nxt
        prefer = (old["b"], old.get("why") or "") if old and old.get("b") else None
        nx = self.plan_next(self.cur, self.cur_start, pos + 3, target=max(30.0, pos - self.cur_start + 20),
                            earliest=True, prefer=prefer)
        if nx and gen == self.gen and self.body is body and nx["info"]["a_from"] > float(body.get("pos") or 0) + 0.5:
            self.box["res"] = nx                    # commit first, then the (possibly slow) queue write
            self.nxt = nx
            body["end"] = nx["info"]["a_from"]
            if old and old["b"]["i"] != nx["b"]["i"] and old["b"]["i"] in self.taken:
                self.restore_queue([self.taken.pop(old["b"]["i"])])   # the announced request still plays next-ish
            ap.feed(f"next (skip): {ap.label(nx['b'])} · {nx['c']['type']} in "
                    f"{nx['info']['a_from'] - float(body.get('pos') or 0) + LEAD:.0f}s")
        else:
            self._discard(nx)

    # ---- audio production (runs in its own thread, a few seconds ahead of the speakers)
    def stream_body(self, t: dict, start: float):
        """Stream t's original file from `start` until self.body["end"] (set once the next transition is
        planned) and hand over to the pending clip. Returns the held-back tail for the crossfade."""
        if not Path(t["f"]).exists():          # swapped for a 256k file meanwhile (upgrade_lowq2)
            fresh = next((x for x in load_library() if x["i"] == t["i"]), None)
            if fresh and Path(fresh["f"]).exists():
                print(f"  file moved: {t['f']} -> {fresh['f']}", flush=True)
                t = dict(t, f=fresh["f"])
        g = self.song_gain(t)
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.4f}", "-i", t["f"], "-f", "f32le", "-ac", "2",
               "-ar", str(SR), "-"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        pos = start
        chunk = SR // 2
        first = True
        lim = rm.StreamLimiter()               # catches peaks the loud song gain creates; sees 10 ms ahead
        buf, eof = np.zeros((0, 2), np.float32), False
        try:
            while True:
                end = self.body.get("end")
                if end is not None and pos >= end + XF / SR:
                    break
                while self.out.ahead() > AHEAD_S:
                    time.sleep(0.05)
                while len(buf) < chunk + 2 * lim.L and not eof:   # one chunk + the limiter's look-ahead
                    raw = p.stdout.read(chunk * 8)
                    raw = raw[:len(raw) // 8 * 8]
                    if not raw:
                        eof = True
                    else:
                        buf = np.concatenate([buf, np.frombuffer(raw, np.float32).reshape(-1, 2) * g])
                if not len(buf):
                    break                      # file ended without a planned transition
                y = buf[:chunk]
                if end is not None:
                    keep = int(round((end + XF / SR - pos) * SR))
                    y = y[:max(0, keep)]
                    if not len(y):
                        break                  # at the planned exit (rounding: pos can sit < 1 sample short)
                ahead = buf[len(y):len(y) + 2 * lim.L]
                buf = buf[len(y):]
                y = lim.process(y, ahead)
                if getattr(self, "_fade_in", False):     # resume after a restart: no click
                    n = min(len(y), int(0.4 * SR))
                    y = y.copy()
                    y[:n] *= np.linspace(0, 1, n, dtype=np.float32)[:, None]
                    self._fade_in = False
                pos += len(y) / SR
                self.body["pos"] = pos
                self.emit(y, join=first)
                first = False
        finally:
            p.kill()
            try:   # reap it and close the pipe (12-01 review: killed ffmpegs were never waited for)
                p.stdout.close()
                p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass

    def emit(self, y: np.ndarray, join: bool = False):
        """Push audio, keeping the last XF samples back. join=True (first chunk of a new segment: body <->
        rendered clip): crossfade the held samples with the segment's first XF samples, which cover the
        same source time. join=False (next chunk of the same stream): just play the held samples first.
        2026-11-29: crossfading every 0.5 s chunk dropped 20 ms twice a second -> flutter, ~4% fast."""
        y = np.asarray(y, np.float32)
        if self._hold is not None and len(y):
            if join:
                n = min(XF, len(y), len(self._hold))
                ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
                y = y.copy()
                y[:n] = self._hold[:n] * (1 - ramp) + y[:n] * ramp
            else:
                y = np.concatenate([self._hold, y])
            self._hold = None
        if len(y) > XF:
            self.out.push(y[:-XF])
            self._hold = y[-XF:]
        elif len(y):
            self._hold = y if self._hold is None else self._hold

    # ---- main
    def publish(self):
        now = self.cur
        heard = 0.0
        if self.out and self.timeline:
            g = self.out.played
            seg = next((s for s in reversed(self.timeline) if s["g0"] <= g), self.timeline[0])
            heard = seg["src0"] + (g - seg["g0"]) / SR
            now = seg["t"]
        nxt = self.nxt
        deck = lambda t, pos: {"id": t["i"] if t else None, "title": ap.label(t), "pos": round(pos, 1),  # noqa: E731
                               "dur": float(t.get("l") or 0) if t else 0, "bpm": t.get("b") if t else 0, "play": True,
                               "m": t.get("m") if t else None, "outro": None}
        write_json(STATE, {
            "ts": time.strftime("%H:%M:%S"), "active": 1, "mode": "render-ahead",
            "decks": {"1": deck(now, heard), "2": deck(nxt["b"], 0) if nxt else deck(None, 0)},
            "mood": self.mood, "bucket": self.planner.bucket(self.mood), "block": self.planner.block_name(self.mood),
            "epoch": time.time(), "wave_i": self.s.get("wave_i"), "wave_left": self.s.get("wave_left"),
            "since_anchor": self.s.get("since_anchor", 0), "cur_block": self.s.get("cur_block"),
            "next": {"id": nxt["b"]["i"], "title": ap.label(nxt["b"]), "why": nxt["why"], "kind": nxt["c"]["type"]}
            if nxt else None, "armed_at": None, "history": self.s.get("history", [])[-400:],
            "n_played": self.s.get("n_played", 0), "mixxx": "ok",
            "underruns": self.out.underruns if self.out else 0,
            "late": self.out.late if self.out else 0,
            "tx": getattr(self, "tx_log", []),
            "mood_ack": getattr(self, "mood_ack", None),
        })

    def run_dry(self, n: int):
        cur, _ = self.pick(None, set())
        start = 0.0
        self.planner.played(cur, self.mood)
        for k in range(1, n + 1):
            print(f"{k}. from {ap.label(cur)} (start {start:.0f}s)", flush=True)
            nx = self.plan_next(cur, start, start + 30)
            if not nx:
                print("   no transition found", flush=True)
                return
            info = nx["info"]
            rm.write(DATA / "renders" / f"p {k:02d} {cur['t'][:20]} - {nx['b']['t'][:20]} [{nx['c']['type']}].wav", nx["y"])
            print(f"   -> {ap.label(nx['b'])} [{nx['src']}] {nx['why']}\n   {plan.describe(nx['c'])}\n"
                  f"   clip A {info['a_from']:.1f}s .. B {info['b_end']:.1f}s", flush=True)
            self.planner.played(nx["b"], self.mood)
            self.last_types.append(nx["c"]["type"])
            cur, start = nx["b"], info["b_end"]

    def _restore_planned_request(self, st: dict, resumed_with: int | None):
        """The next song planned before a restart was already taken out of queue.json; if it was a request or
        a DJ pick (not an AI pick), put it back at the front of up_next so it still plays next (live test
        2026-11-30: a restart lost Azis - Hop)."""
        nx = st.get("next") or {}
        i = nx.get("id")
        why = (nx.get("why") or "").lower()
        if i is None or i == resumed_with or i not in self.all or not ("request" in why or why.startswith("queue")
                                                                     or "dj" in why):   # not "AI queue" picks
            return
        rs = (read_json(DATA / "requests.json", {}) or {}).get("items", [])
        rids = [r["id"] for r in rs if r.get("track") == i and r.get("status") in ("queued", "next", "approved")]
        # who asked: a guest's name from requests.json, else the "from X" the planned why already said (the booth's
        # own picks are in no request: 12-01 live, the host's pinned song came back as "request from guest")
        import re as _re
        said = _re.search(r"request from ([^)]+?)(?: x\d+)?\)", nx.get("why") or "")
        by = next((r.get("name") for r in reversed(rs) if r.get("track") == i and r.get("name")),
                  said.group(1).strip() if said else "guest")
        self.restore_queue([("up_next", {"i": i, "force": True, "by": by, "at": st.get("n_played", 0),
                                         "votes": max(1, len(rids)), "rids": rids})])
        ap.feed(f"↻ {ap.label(self.all[i])} was planned next before the restart - still next", "sys")

    def _reconcile_requests(self, st: dict, playing: set):
        """Startup safety net: a guest request that says queued/next but is in no queue lane, not playing and
        not played since it was made was lost (restart while it was being planned). Back into "soon"."""
        try:
            rs = (read_json(DATA / "requests.json", {}) or {}).get("items", [])
            q = read_json(QUEUE, DEFAULT_QUEUE) or {}
            inq = {x["i"] for k in ("up_next", "soon", "cooldown") for x in q.get(k, [])}
            skip = set(q.get("skip", []))
            hist = st.get("history") or []
            n = int(st.get("n_played") or 0)
            lost: dict[int, dict] = {}
            for r in rs:
                i, n0 = r.get("track"), r.get("n0")
                if (r.get("status") not in ("queued", "next", "cooldown") or i not in self.all or i in inq
                        or i in skip or i in playing or n0 is None or not (0 <= n - int(n0) <= 25)):
                    continue
                if i in hist:
                    # played (any time in the kept history): n_played and the history length drift apart over
                    # restarts (78 entries vs 52 plays on 11-30), so "played since n0" by count missed a song
                    # played 40 songs ago and re-queued it
                    continue
                x = lost.setdefault(i, {"i": i, "force": False, "by": r.get("name") or "guest", "at": int(n0),
                                        "votes": 0, "rids": []})
                x["votes"] += 1
                x["rids"].append(r["id"])
            if lost:
                self.restore_queue([("soon", x) for x in lost.values()])
                for x in lost.values():
                    ap.feed(f"↻ request {ap.label(self.all[x['i']])} was lost in a restart - back in the queue", "sys")
        except Exception as e:  # noqa: BLE001
            print(f"! reconcile requests: {type(e).__name__}: {e}", flush=True)

    def run(self):
        self._hold = None
        self.tx_log: list[dict] = []
        ap.feed("render-ahead player online (Mixxx not used)")
        c = self.control()
        self.mood = c.get("mood", "auto")
        st = read_json(STATE, {}) or {}
        d1 = (st.get("decks") or {}).get("1") or {}
        age = time.time() - float(st.get("epoch") or 0)
        cur = self.all.get(d1.get("id")) if st.get("mode") == "render-ahead" and age < 60 else None
        pos = float(d1.get("pos") or 0) + age
        tx = next((x for x in (st.get("tx") or []) if cur and x.get("a") == cur["i"] and x.get("id") in self.all), None)
        self._restore_planned_request(st, (tx or {}).get("id") if tx and pos >= tx["h"] - 15 else None)
        self._reconcile_requests(st, {(cur or {}).get("i"), (tx or {}).get("id")})
        if tx and pos >= tx["h"] - 15:
            # restarted inside the transition window (A -> B already committed): go on with B where it would be
            b = self.all[tx["id"]]
            self.cur, self.cur_start = b, round(float(tx["b_at"]) + max(0.0, pos - tx["h"]) + 0.5, 2)
            if b["i"] not in self.s.get("history", [])[-3:]:
                self.planner.played(b, self.mood)
            self.refresh_lib()
            ap.feed(f"↻ resumed with the next song {ap.label(b)} at {int(self.cur_start) // 60}:"
                    f"{int(self.cur_start) % 60:02d} (restart during a transition)", "sys")
            self._fade_in = True
        elif cur and pos + 15 < float(cur.get("l") or 0):
            # restarted (crash / update): carry on with the same song where the speakers were
            self.cur, self.cur_start = cur, round(float(d1["pos"]) + age + 0.5, 2)
            self.refresh_lib()
            ap.feed(f"↻ resumed {ap.label(cur)} at {int(self.cur_start) // 60}:{int(self.cur_start) % 60:02d}", "sys")
            self._fade_in = True
            self._resumed = True
        else:
            cur, why = self.pick(None, set())
            self.cur, self.cur_start = cur, 0.0
            self.planner.played(cur, self.mood)
            ap.feed(f"▶ opening with {ap.label(cur)} ({why})")
        self.out.start()
        threading.Thread(target=self.publisher, daemon=True).start()
        threading.Thread(target=self.forecaster, daemon=True).start()
        while True:
            # body of the current song, streamed while the next transition is planned in parallel
            self.body = {"t": self.cur, "pos": self.cur_start, "end": None}
            self.timeline.append({"g0": self.out.queued, "kind": "body",
                                  "t": self.cur, "src0": self.cur_start})
            planner_box = self.box = {}
            self.gen += 1
            th = threading.Thread(target=self._plan_bg, args=(self.cur, self.cur_start, planner_box, self.gen),
                                  daemon=True)
            th.start()
            self.stream_body(self.cur, self.cur_start)
            th.join(timeout=0.1)
            nx = planner_box.get("res")
            if not nx or self.body.get("end") is None:
                # emergency: no transition in time -> fade the end, start the next song from its intro
                ap.feed("⚠ no transition rendered in time - plain fade", "warn")
                self._discard(nx)
                b, why = self._quick_pick(self.cur)
                if self._hold is not None:
                    self.out.push(self._hold * np.linspace(1, 0, len(self._hold), dtype=np.float32)[:, None])
                    self._hold = None
                self._fade_in = True               # next song starts with a short fade-in, not a slam
                self.planner.played(b, self.mood)
                self.cur, self.cur_start, self.nxt = b, 0.0, None
                ap.feed(f"▶ {ap.label(b)} (fade)")
                continue
            # the rendered transition, then the next song's body from where the clip leaves it
            info = nx["info"]
            g_clip = self.out.queued
            self.timeline.append({"g0": g_clip, "kind": "clip", "t": self.cur, "src0": info["a_from"]})
            # B is "on air" (booth now playing, feed ▶) from the HANDOVER, not from the start of the mix: during the
            # pre-roll A is still singing its last line (12-01 review, verified: transition_at = h - pre)
            t_h = info["transition_at"] + float(info.get("pre") or 0)
            self.timeline.append({"g0": g_clip + int(t_h * SR), "kind": "clip",
                                  "t": nx["b"], "src0": info["b_start"] + float(info.get("pre") or 0) * float(nx["c"].get("tempo_b") or 1.0)})
            threading.Thread(target=self._announce, args=(nx, g_clip + int(t_h * SR)), daemon=True).start()
            y = nx["y"]                     # emit() holds its last XF back = B [b_end - XF, b_end] for the join
            while self.out.ahead() > AHEAD_S:
                time.sleep(0.05)
            self.emit(y, join=True)
            self.last_types.append(nx["c"]["type"])
            a_id = self.cur["i"]
            self.cur, self.cur_start = nx["b"], info["b_end"] - XF / SR
            self.timeline[-1]["src0"] = info["b_end"] - (len(y) / SR - t_h)
            # committed A -> B (published): a restart inside the transition window resumes B where it would be
            self.tx_log = (self.tx_log + [{"a": a_id, "h": round(info["a_from"] + t_h, 2),
                                           "id": nx["b"]["i"], "b_at": round(self.timeline[-1]["src0"], 2)}])[-3:]
            self.timeline = self.timeline[-12:]

    def _plan_bg(self, cur: dict, start: float, box: dict, gen: int):
        t0 = time.time()
        # booth "Pause AI": no new AI picks. The host's Up next still gets a normal planned transition (12-01
        # review, verified: while paused nothing was planned, so the song ran out into the emergency plain fade)
        while self.control().get("paused") and not (read_json(QUEUE, DEFAULT_QUEUE) or {}).get("up_next"):
            if gen != self.gen:                       # superseded meanwhile: don't wake up and pick later
                return
            time.sleep(1)
        # at least 25 s of a new song's body before leaving it - but a song RESUMED after a restart near its end
        # (20:20: at 3:21 of 3:30) can go at the next clean exit, or the planner finds nothing and it ends in
        # the emergency fade
        min_play = 4 if getattr(self, "_resumed", False) else 25
        self._resumed = False
        nb = max(start + min_play, (self.body or {}).get("pos", start) + AHEAD_S + 6)
        nx = None
        for attempt in range(2):
            try:
                left = float(cur.get("l") or 0) - float((self.body or {}).get("pos", start))
                hurry = 0 < left < 75             # e.g. resumed near the end: decide fast, no DeepSeek
                if hurry:
                    print(f"  {left:.0f} s left in {ap.label(cur)}: quick plan (no DeepSeek)", flush=True)
                nx = self.plan_next(cur, start, nb, hurry=hurry)
                break
            except Exception as e:  # noqa: BLE001  (2026-11-29: a picker edge case killed this thread -> hard stop)
                import traceback
                traceback.print_exc()
                ap.feed(f"⚠ planning error ({type(e).__name__}) - retrying", "warn")
        if not nx:
            try:
                cands = self.mood_pool(cur)                  # the booth mood / block, not cur's own bucket
                if cands:
                    import random
                    b = random.choice(cands[:10])
                    nx = self.fade_plan(cur, b, start, nb, ap.play_target(cur, self.planner.block_name(self.mood)))
                    if nx:
                        nx["why"] = "backup pick (planner failed)"
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
        if nx and gen == self.gen and nx["info"]["a_from"] <= (self.body or {}).get("pos", 0) + 1:
            ap.feed("⚠ planning took too long for that exit - trying a later one", "warn")
            old = nx
            try:          # same song, later exit (its queue item is already out: prefer, not pick)
                nx = self.plan_next(cur, start, (self.body or {}).get("pos", 0) + AHEAD_S + 10,
                                    prefer=(old["b"], old.get("why") or ""))
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                nx = None
            if not nx or nx["b"]["i"] != old["b"]["i"]:
                self._discard(old)
        if gen != self.gen:                            # superseded (skip re-planned meanwhile)
            self._discard(nx)
            return
        if nx:
            box["res"] = nx                            # before "end": the run loop reads res once the body ends
            self.nxt = nx
            self.body["end"] = nx["info"]["a_from"]
            c = nx["c"]
            ex = c["exit"]
            ap.feed(f"next: {ap.label(nx['b'])} · {nx['why']} · {c['type']} rendered + checked in {time.time() - t0:.0f}s"
                    f" · leaves after '{(ex.get('text') or '')[:30]}' at {int(ex['h']) // 60}:{int(ex['h']) % 60:02d}")
        box["res"] = nx
        if nx and nx.get("src") != "fallback":
            threading.Thread(target=self._plan_backup, args=(cur, start, nb, gen, {nx["b"]["i"]}), daemon=True).start()

    def _plan_backup(self, cur: dict, start: float, nb: float, gen: int, avoid: set[int]):
        """A second, already rendered + checked SMOOTH transition out of `cur` into another song, so the
        booth's "Not this one" swaps instantly instead of scrambling (2026-11-30: a scrambled re-plan ended
        in a phrase cut). Peeks at the AI queue (takes nothing out of it); no DeepSeek call."""
        self.backup = None
        try:
            with self.fc_lock:
                items = [x for x in self.forecast if x["i"] not in avoid][:5]
            skip = set((read_json(QUEUE, DEFAULT_QUEUE) or {}).get("skip", []))
            target = ap.play_target(cur, self.planner.block_name(self.mood))
            for x in items:
                b = self.all.get(x["i"])
                if gen != self.gen or not b or x["i"] in skip or x["i"] not in self.ready_ids or cur["i"] not in self.ready_ids \
                        or self._too_recent(b, x.get("why") or "AI queue"):
                    continue
                cs = plan.candidates(cur, b, start, target, self.last_types[-2:], self.planner.block_name(self.mood))
                cs = [c for c in cs if c["type"] != "phrase_cut" and c["exit"]["h"] - c["pre"] - LEAD >= nb]
                if plan.REACH:                           # the swap must not leave B without an exit either
                    cs = [c for c in cs if c.get("reach", True)]
                if not cs:
                    continue
                bx = self._render_best(cur, b, x.get("why") or "AI queue", cs, llm=False)
                if bx and gen == self.gen:
                    self.backup = {"cur": cur["i"], "nx": bx, "item": x}
                    print(f"  backup ready: {ap.label(b)} [{bx['c']['type']}]", flush=True)
                    return
        except Exception as e:  # noqa: BLE001
            print(f"! backup planning failed: {type(e).__name__}: {e}", flush=True)

    def _announce(self, nx: dict, g_at: int):
        while self.out.played < g_at:
            time.sleep(0.1)
        self.planner.played(nx["b"], self.mood)
        self.taken.pop(nx["b"]["i"], None)
        self.recipe_hist = (self.recipe_hist + [nx["c"].get("recipe") or "classic"])[-10:]
        if self.nxt is nx:            # the following transition may already be planned: keep showing it
            self.nxt = None
        rec = nx["c"].get("recipe")
        ap.feed(f"▶ {ap.label(nx['b'])} ({nx['c']['type']}{', ' + rec if rec and rec != 'classic' else ''})")

    def publisher(self):
        late0 = 0
        while True:
            try:
                c = self.control()
                if c.get("block") and self._ctl_seen:
                    self.jump_block(str(c["block"]))
                    c = self.control()
                new = c.get("mood", "auto")
                if new != self.mood and self._ctl_seen:
                    self._mood_at = time.time()
                self.mood, self._ctl_seen = new, True
                if self._mood_at:
                    age = time.time() - self._mood_at
                    if age > 120:
                        self._mood_at = None
                    elif (self.nxt is not None and not self.skip_lock.locked()
                          and ((age > 2.5 and not self.fc_dirty) or age > 10)):   # the quick AI queue first
                        self._mood_at = None
                        threading.Thread(target=self._run_skip, args=(self.mood_replan,), daemon=True).start()
                if c.get("skip"):
                    update_json(CONTROL, DEFAULT_CONTROL, lambda x: x.update(skip=False))
                    threading.Thread(target=self._run_skip, args=(self.skip_now,), daemon=True).start()
                if c.get("skip_next"):
                    update_json(CONTROL, DEFAULT_CONTROL, lambda x: x.update(skip_next=False))
                    threading.Thread(target=self._run_skip, args=(self.skip_next,), daemon=True).start()
                self.publish()
                late = self.out.late if self.out else 0
                if late > late0:
                    print(f"! {time.strftime('%H:%M:%S')} audio stutter: {late - late0} late callbacks", flush=True)
                late0 = late
            except Exception as e:  # noqa: BLE001
                print("! publish", e, flush=True)
            time.sleep(1)


class _Stamped:
    """stdout with an HH:MM:SS prefix on every line (12-01 review: player_live.log's candidate/check lines had no
    times, so they couldn't be matched with feed.jsonl / watchdog.log after a party)."""

    def __init__(self, f):
        self.f, self.bol, self.lock = f, True, threading.Lock()

    def write(self, s: str) -> int:
        with self.lock:
            out = []
            for part in s.splitlines(keepends=True):
                if self.bol:
                    out.append(time.strftime("%H:%M:%S "))
                out.append(part)
                self.bol = part.endswith(("\n", "\r"))
            self.f.write("".join(out))
        return len(s)

    def flush(self):
        self.f.flush()

    def __getattr__(self, k):
        return getattr(self.f, k)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout = _Stamped(sys.stdout)
    a = argparse.ArgumentParser()
    a.add_argument("--dry", action="store_true")
    a.add_argument("--n", type=int, default=4)
    a.add_argument("--device", type=int)
    args = a.parse_args()
    if not args.dry and sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        # one live player only: the watchdog's own start racing the start_party loop could run two (review).
        # A named mutex is released by Windows when the process dies, even on a kill. 12-01 review (Gemini,
        # verified): windll's GetLastError is unreliable (ctypes calls in between overwrite it), and a mutex held by
        # an ELEVATED player gives a normal process NULL + ERROR_ACCESS_DENIED (5), not 183: two players at once.
        h = k32.CreateMutexW(None, False, "Local\\AIDJ_player_live")
        globals()["_MUTEX"] = h
        if not h or ctypes.get_last_error() in (183, 5):  # ERROR_ALREADY_EXISTS / ACCESS_DENIED
            print("another live player is running - exiting", flush=True)
            return 0
        from djcore import set_priority
        set_priority(0x8000)   # ABOVE_NORMAL: audio first; ffmpeg children stay normal
    p = Player(dry=args.dry, device=args.device)
    print(f"{len(p.ready_ids)} songs ready for rendered transitions", flush=True)
    if args.dry:
        p.run_dry(args.n)
    else:
        p.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
