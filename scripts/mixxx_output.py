"""Point Mixxx's main output at a sound device (WASAPI shared mode) - no clicking through Preferences.

  python mixxx_output.py            # list WASAPI outputs (* = Windows default)
  python mixxx_output.py boom       # first output whose name contains "boom" (pair the speaker first)
  python mixxx_output.py usb-c      # 3.5 mm AUX through the USB-C adapter (better sound than Bluetooth)
  python mixxx_output.py default    # whatever Windows currently uses

Mixxx must be closed (it rewrites soundconfig.xml on exit). Mixxx matches the device by name, so the
PortAudio index written here doesn't matter. Buffer: index 7 = 4096 frames = 85 ms at 48 kHz; the
autopilot never cues live, so a big buffer costs nothing and keeps Bluetooth from crackling.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

import sounddevice as sd

CFG = Path(os.environ["LOCALAPPDATA"]) / "Mixxx" / "soundconfig.xml"
API = "Windows WASAPI"
LATENCY_INDEX = 7


def outputs() -> list[tuple[str, int, bool]]:
    apis = sd.query_hostapis()
    wasapi = next(i for i, a in enumerate(apis) if "WASAPI" in a["name"])
    default = apis[wasapi]["default_output_device"]
    return [(d["name"], int(d["default_samplerate"]), i == default)
            for i, d in enumerate(sd.query_devices())
            if d["hostapi"] == wasapi and d["max_output_channels"] >= 2]


def check() -> int:
    """Warn if the device Mixxx plays to is muted or turned down in Windows (exit 1 = problem)."""
    import re
    m = re.search(r'SoundDevice name="([^"]+)"', CFG.read_text(encoding="utf-8")) if CFG.exists() else None
    if not m:
        print("! Mixxx has no output device configured - run: python scripts\\mixxx_output.py <name>")
        return 1
    name = m.group(1).replace("&amp;", "&")
    try:
        from pycaw.pycaw import AudioUtilities
        dev = next((d for d in AudioUtilities.GetAllDevices()
                    if d.FriendlyName == name and d.EndpointVolume is not None), None)
    except Exception as e:  # noqa: BLE001
        print(f"(volume check skipped: {e})")
        return 0
    if dev is None:
        print(f"! Mixxx output '{name}' is not connected (speaker off / not paired?)")
        return 1
    vol, muted = dev.EndpointVolume.GetMasterVolumeLevelScalar(), dev.EndpointVolume.GetMute()
    if muted or vol < 0.5:
        print(f"! '{name}' is {'MUTED' if muted else f'at {vol:.0%}'} in Windows - unmute / set 100% "
              f"(loudness is set on the speaker)")
        return 1
    print(f"output ok: {name} at {vol:.0%}")
    return 0


def mixxx_running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq mixxx.exe"], capture_output=True, text=True).stdout
    return "mixxx.exe" in out.lower()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    outs = outputs()
    if len(sys.argv) < 2:
        for name, rate, dflt in outs:
            print(f"{'*' if dflt else ' '} {name}  ({rate} Hz)")
        return 0
    if sys.argv[1] == "--check":
        return check()
    want = " ".join(sys.argv[1:]).lower()
    hits = [o for o in outs if (o[2] if want == "default" else want in o[0].lower())]
    if not hits:
        print(f"no WASAPI output matches '{want}'. Available:")
        for name, _, _ in outs:
            print("  " + name)
        return 1
    if mixxx_running():
        print("close Mixxx first (it overwrites soundconfig.xml when it exits)")
        return 1
    name, rate, _ = hits[0]
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(
        "<!DOCTYPE SoundManagerConfig>\n"
        f'<SoundManagerConfig api="{API}" deck_count="4" force_network_clock="0" '
        f'latency="{LATENCY_INDEX}" samplerate="{rate}" sync_buffers="2">\n'
        f" <SoundDevice name={quoteattr(name)} portAudioIndex=\"0\">\n"
        '  <output channel="0" channel_count="2" index="0" type="Master"/>\n'
        " </SoundDevice>\n"
        "</SoundManagerConfig>\n", encoding="utf-8")
    print(f"Mixxx output -> {name} ({API}, {rate} Hz, ~{4096 / rate * 1000:.0f} ms buffer)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
