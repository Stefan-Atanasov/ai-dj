"""Python <-> Mixxx link over a loopMIDI port (stock Mixxx 2.5, no OSC needed).

Mixxx side: C:\\AI-DJ\\mixxx\\AI-DJ.js mapping, enabled on the loopMIDI port "AI-DJ"
in Preferences > Controllers. Quick test:  python mixxx_link.py
"""
from __future__ import annotations

import itertools
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import mido

PORT_HINT = os.environ.get("AIDJ_MIDI_PORT", "AI-DJ")
ch = lambda d: f"[Channel{d}]"  # noqa: E731
eq = lambda d: f"[EqualizerRack1_[Channel{d}]_Effect1]"  # noqa: E731
qfx = lambda d: f"[QuickEffectRack1_[Channel{d}]]"  # noqa: E731


@dataclass
class Deck:
    n: int
    play: float = 0
    pos: float = 0          # 0..1
    dur: float = 0
    bpm: float = 0
    loaded: float = 0
    h1: float = -1
    h2: float = -1
    sr: float = 44100
    vol: float = 0
    rate: float = 0
    sync: float = 0
    seen: float = 0         # time.time() of last update

    @property
    def sec(self) -> float:
        return self.pos * self.dur

    @property
    def playing(self) -> bool:
        return self.play > 0.5


@dataclass
class MixxxLink:
    decks: dict = field(default_factory=lambda: {1: Deck(1), 2: Deck(2)})
    events: list = field(default_factory=list)

    def __post_init__(self):
        self._ids = itertools.count(1)
        self._replies: dict[str, str] = {}
        self._cv = threading.Condition()
        self._ready = False
        self.inp = self.out = None
        self._row = None            # library row the Mixxx selection is on (None = unknown)
        self.connect()

    # ------------------------------------------------------------ transport
    def connect(self):
        ins = [n for n in mido.get_input_names() if PORT_HINT.lower() in n.lower()]
        outs = [n for n in mido.get_output_names() if PORT_HINT.lower() in n.lower()]
        if not ins or not outs:
            raise RuntimeError(
                f"No MIDI port containing '{PORT_HINT}'. Open loopMIDI and add a port named AI-DJ. "
                f"Seen: in={mido.get_input_names()} out={mido.get_output_names()}")
        self.out = mido.open_output(outs[0])
        self.inp = mido.open_input(ins[0], callback=self._on_msg)
        self.raw("H")

    def close(self):
        for p in (self.inp, self.out):
            try:
                p and p.close()
            except Exception:  # noqa: BLE001
                pass

    def raw(self, payload: str):
        data = [0x7D, 0x43] + [ord(c) & 0x7F for c in payload]
        self.out.send(mido.Message("sysex", data=data))

    def _on_msg(self, msg):
        if msg.type != "sysex" or len(msg.data) < 3 or msg.data[0] != 0x7D or msg.data[1] != 0x46:
            return
        s = bytes(msg.data[2:]).decode("ascii", "replace")
        p = s.split("|")
        if p[0] == "D" and len(p) >= 13:
            d = self.decks.get(int(p[1]))
            if d:
                f = [float(x) for x in p[2:13]]
                (d.play, d.pos, d.dur, d.bpm, d.loaded, d.h1, d.h2, d.sr, d.vol, d.rate, d.sync) = f
                d.seen = time.time()
                self._ready = True
        elif p[0] == "V" and len(p) >= 3:
            with self._cv:
                self._replies[p[1]] = p[2]
                self._cv.notify_all()
        elif p[0] == "E":
            if p[1] == "ready":
                self._ready = True
            if p[1] != "job":
                with self._cv:
                    self.events.append((time.time(), p[1:]))
                    self.events[:] = self.events[-200:]
                    self._cv.notify_all()

    # ------------------------------------------------------------ primitives
    def set(self, group: str, key: str, value: float):
        self.raw(f"S|{group}|{key}|{value}")

    def param(self, group: str, key: str, value: float):
        self.raw(f"P|{group}|{key}|{value}")

    def trigger(self, group: str, key: str):
        self.raw(f"T|{group}|{key}")

    def ramp(self, group: str, key: str, target: float, ms: float):
        self.raw(f"R|{group}|{key}|{target}|{int(ms)}")

    def get(self, group: str, key: str, timeout: float = 1.0) -> float | None:
        rid = str(next(self._ids))
        self.raw(f"G|{rid}|{group}|{key}")
        end = time.time() + timeout
        with self._cv:
            while rid not in self._replies:
                left = end - time.time()
                if left <= 0:
                    return None
                self._cv.wait(left)
            return float(self._replies.pop(rid))

    def arm(self, job: dict):
        self.raw("X|" + json.dumps(job, separators=(",", ":")))

    def abort(self):
        self.raw("A")

    def wait_event(self, name: str, since: float, timeout: float) -> list | None:
        end = time.time() + timeout
        with self._cv:
            while True:
                for ts, ev in self.events:
                    if ts >= since and ev and ev[0] == name:
                        return ev
                left = end - time.time()
                if left <= 0:
                    return None
                self._cv.wait(left)

    def wait_ready(self, timeout: float = 5.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self._ready:
                return True
            self.raw("H")
            time.sleep(0.3)
        return False

    # ------------------------------------------------------------ deck helpers
    def seek(self, deck: int, sec: float):
        d = self.decks[deck]
        if d.dur > 0:
            self.set(ch(deck), "playposition", max(0.0, min(0.999, sec / d.dur)))

    def reset_deck(self, deck: int, volume: float = 0.0):
        g = ch(deck)
        self.set(g, "play", 0)
        self.set(g, "volume", volume)
        self.set(g, "pregain", 1)
        self.set(g, "rate", 0)
        self.set(g, "sync_enabled", 0)
        self.set(g, "quantize", 1)
        self.set(g, "keylock", 1)
        for k in ("parameter1", "parameter2", "parameter3"):
            self.set(eq(deck), k, 1)
        self.set(qfx(deck), "super1", 0.5)
        self.set("[EffectRack1_EffectUnit1]", f"group_{g}_enable", 0)

    def set_cues(self, deck: int, drop: float, outro: float) -> bool:
        """Hotcue 1 = drop, hotcue 2 = outro (quantize snaps both to Mixxx's beatgrid).

        Measured 2026-11-29: for ~2.5 s after a first-time load Mixxx has no beatgrid yet (bpm 0), and a
        quantized hotcue_set then stores garbage (-1e14 samples) that stays after analysis finishes;
        hotcue_1_gotoandplay then plays from "-1.5e9 s" = silence. So: wait for the beatgrid, verify
        each cue, and re-set it unquantized if it didn't land.
        """
        g = ch(deck)
        end = time.time() + 10
        while time.time() < end and self.decks[deck].bpm <= 0:
            time.sleep(0.1)
        ok = True
        for n, sec in ((1, drop), (2, outro)):
            for quant in (1, 0):
                self.set(g, "quantize", quant)
                self.seek(deck, sec)
                time.sleep(0.12)
                self.trigger(g, f"hotcue_{n}_clear")
                self.trigger(g, f"hotcue_{n}_set")
                time.sleep(0.1)
                pos = self.get(g, f"hotcue_{n}_position")
                sr = self.decks[deck].sr or 44100
                if pos is not None and pos >= 0 and abs(pos / (2 * sr) - sec) < 1.0:  # position = stereo samples
                    break
            else:
                ok = False
        self.set(g, "quantize", 1)
        return ok

    # ------------------------------------------------------------ loading via library search
    def load_track(self, deck: int, track: dict, token: str, tries: int = 3) -> bool:
        """Find the track by its comment token in Mixxx's search box and load it."""
        # Row loading works locked/unfocused; it fails transiently while Mixxx rescans its library
        # (2026-11-29 20:23: one miss after a booth rescan). Retry it before touching the window.
        for attempt in range(4):
            try:
                if self.load_by_row(deck, token):
                    return True
            except Exception as e:  # noqa: BLE001
                print(f"! row load failed ({e})", flush=True)
            self._row = None
            time.sleep(2 + 2 * attempt)
        # Last resort: type into Mixxx's search box. Focus stealing can block forever (BringWindowToTop
        # hung while attached to a locked/hung foreground thread), so run it in a thread with a timeout.
        import ctypes
        import threading
        prev = ctypes.windll.user32.GetForegroundWindow()
        res = {}

        def work():
            try:
                res["ok"] = self._load_track(deck, track, token, tries)
            finally:  # hand focus back (matters when testing on a PC that's in use)
                if prev and prev != ctypes.windll.user32.GetForegroundWindow():
                    _bring_to_front(prev)

        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(40)
        if th.is_alive():
            print("! search-typing load timed out (window focus blocked)", flush=True)
            return False
        return bool(res.get("ok"))

    # ------------------------------------------------------------ loading by library row (no focus)
    # Measured on Mixxx 2.5.6 (2026-11-29): [Playlist]SelectTrackKnob moves the library selection by
    # exactly N rows and wraps around at the ends, and LoadSelectedTrack works while the window is
    # inactive or the PC is locked. focused_widget/MoveVertical do NOT (Qt ignores them when inactive).
    # So: sort the "Tracks" view by Comment (every file's comment starts with its unique aidjNNNNN
    # token), read the row order from Mixxx's own database, and step the selection to the row.
    SORT_COMMENT = 12  # [Library]sort_column id of the Comment column

    def _rows(self) -> list[tuple[str, float]]:
        import sqlite3
        db = Path(os.environ["LOCALAPPDATA"]) / "Mixxx" / "mixxxdb.sqlite"
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute(
                "SELECT COALESCE(l.comment, ''), l.duration FROM library l "
                "JOIN track_locations t ON l.location = t.id "
                "WHERE l.mixxx_deleted = 0 AND t.fs_deleted = 0").fetchall()
        finally:
            con.close()
        return sorted(rows, key=lambda r: r[0].lower())

    def _knob(self, steps: int):
        # controls only react to a *changed* value, so return to 0 after every move
        self.set("[Playlist]", "SelectTrackKnob", steps)
        time.sleep(0.08)
        self.set("[Playlist]", "SelectTrackKnob", 0)
        time.sleep(0.08)

    def _load_selected(self, deck: int) -> float:
        """Load the selected library row; returns its duration, or 0 if nothing loaded.
        Ejects first so a failed load can't be mistaken for the previous track."""
        self.set(ch(deck), "eject", 1)
        time.sleep(0.05)
        self.set(ch(deck), "eject", 0)
        end = time.time() + 2
        while time.time() < end and self.decks[deck].loaded > 0.5:
            time.sleep(0.05)
        before = time.time()
        self.trigger(ch(deck), "LoadSelectedTrack")
        end = before + 6
        last = None
        while time.time() < end:
            d = self.decks[deck]
            if d.seen > before + 0.3 and d.loaded > 0.5 and d.dur > 0:
                if last is not None and abs(d.dur - last) < 1e-6:
                    return d.dur
                last = d.dur
            time.sleep(0.15)
        d = self.decks[deck]
        return d.dur if d.loaded > 0.5 else 0.0

    def load_by_row(self, deck: int, token: str, tries: int = 4) -> bool:
        if self.decks[deck].playing:
            return False
        rows = self._rows()
        n = len(rows)
        target = next((i for i, r in enumerate(rows) if r[0].lower().startswith(token.lower())), None)
        if target is None or n == 0:
            return False  # not in Mixxx's library yet (needs a rescan)
        self.trigger("[Library]", "clear_search")
        if self.get("[Library]", "sort_column") != self.SORT_COMMENT or self.get("[Library]", "sort_order") != 0:
            self.set("[Library]", "sort_column", self.SORT_COMMENT)
            time.sleep(0.2)
            self.set("[Library]", "sort_order", 0)
            time.sleep(0.4)
            self._row = None
        want = rows[target][1]

        def where(dur: float) -> list[int]:
            return [i for i, r in enumerate(rows) if abs(r[1] - dur) < 0.02]

        if self._row is None:  # learn where the selection is: load it and look it up
            dur = self._load_selected(deck)
            if not dur:  # nothing selected yet (fresh Mixxx start): a knob move selects a row
                self._knob(1)
                dur = self._load_selected(deck)
            cands = where(dur) if dur else []
            for _ in range(3):
                if len(cands) == 1:
                    break
                self._knob(1)
                nxt = set(where(self._load_selected(deck)))
                cands = [(c + 1) % n for c in cands if (c + 1) % n in nxt]
            if len(cands) != 1:
                return False
            self._row = cands[0]
        for _ in range(tries):
            delta = (target - self._row + n // 2) % n - n // 2   # shortest way round
            if delta:
                self._knob(delta)
            dur = self._load_selected(deck)
            if abs(dur - want) < 0.02:
                self._row = target
                return True
            cands = where(dur)                                     # landed elsewhere: resync
            self._row = cands[0] if len(cands) == 1 else None
            if self._row is None:
                return False
        return False

    def _load_track(self, deck: int, track: dict, token: str, tries: int) -> bool:
        want = float(track.get("l", 0))
        queries = [token, f"{track.get('a', '')} {track.get('t', '')}".strip()]
        for attempt in range(tries):
            q = queries[min(attempt, len(queries) - 1)]
            if not _type_search(self, q):
                return False
            self.set("[Library]", "focused_widget", 3)   # tracks table
            time.sleep(0.25)
            self.set("[Library]", "MoveVertical", -1000 if attempt else 1)
            if attempt:
                self.set("[Library]", "MoveVertical", 1)
            time.sleep(0.15)
            before = time.time()
            self.trigger(ch(deck), "LoadSelectedTrack")
            end = time.time() + 6
            while time.time() < end:
                d = self.decks[deck]
                if d.seen > before and d.loaded > 0.5 and d.dur > 0 and (not want or abs(d.dur - want) < 2.5):
                    _clear_search(self)
                    return True
                time.sleep(0.1)
        _clear_search(self)
        return False


# ---------------------------------------------------------------- Mixxx window automation
def _mixxx_window():
    from pywinauto import Application
    app = Application(backend="win32").connect(path="mixxx.exe", timeout=3)
    return app.top_window()


def _bring_to_front(hwnd: int) -> bool:
    """Make Mixxx the active window even when we run in the background.

    Windows refuses SetForegroundWindow to background processes (pywinauto's set_focus then fails
    with 'No error message is available'); a synthetic Alt tap plus attaching to the current
    foreground thread's input queue is the standard way round it. Qt ignores controller focus
    changes (focused_widget) while its window is inactive, so track loading needs this.
    """
    import ctypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    if u.GetForegroundWindow() == hwnd:
        return True
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg_thread = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
    me = k.GetCurrentThreadId()
    u.keybd_event(0x12, 0, 0, 0)        # Alt down
    u.keybd_event(0x12, 0, 2, 0)        # Alt up
    attached = fg_thread and fg_thread != me and u.AttachThreadInput(me, fg_thread, True)
    try:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        u.SetFocus(hwnd)
    finally:
        if attached:
            u.AttachThreadInput(me, fg_thread, False)
    time.sleep(0.15)
    return u.GetForegroundWindow() == hwnd


def _type_search(link: MixxxLink, text: str) -> bool:
    from pywinauto.keyboard import send_keys
    try:
        w = _mixxx_window()
        if not _bring_to_front(w.handle):
            w.set_focus()  # last resort; raises if Windows still refuses
    except Exception as e:  # noqa: BLE001
        print(f"! Mixxx window not found / can't be activated: {e}")
        return False
    link.set("[Library]", "focused_widget", 1)    # search bar
    time.sleep(0.2)
    safe = "".join(("{%s}" % c) if c in "+^%~(){}[]" else c for c in text)
    send_keys("^a{BACKSPACE}", pause=0.01)
    send_keys(safe, with_spaces=True, pause=0.005)
    send_keys("{ENTER}")
    time.sleep(0.9)  # Mixxx search debounce
    return True


def _clear_search(link: MixxxLink):
    link.trigger("[Library]", "clear_search")


def rescan_library() -> bool:
    """Library > Rescan Library (so freshly downloaded requests become loadable)."""
    try:
        from pywinauto import Application
        app = Application(backend="uia").connect(path="mixxx.exe", timeout=3)
        w = app.top_window()
        w.set_focus()
        w.child_window(title="Library", control_type="MenuItem").click_input()
        time.sleep(0.4)
        app.top_window().child_window(title_re="Rescan Library.*", control_type="MenuItem").click_input()
        return True
    except Exception as e:  # noqa: BLE001
        print(f"! rescan via menu failed: {e}")
        return False


if __name__ == "__main__":
    link = MixxxLink()
    print("waiting for Mixxx mapping...", "ok" if link.wait_ready() else "NO RESPONSE")
    time.sleep(0.6)
    for d in link.decks.values():
        print(f"deck {d.n}: loaded={d.loaded} play={d.play} pos={d.sec:.1f}/{d.dur:.1f}s bpm={d.bpm}")
    print("crossfader =", link.get("[Master]", "crossfader"))
    link.close()
