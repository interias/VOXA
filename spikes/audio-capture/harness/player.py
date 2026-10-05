"""Plays the marker segments to the default output with real silence in between.

Each segment is a separate PlaySound call, so no render stream is open during
the gaps and WASAPI loopback delivers no packets there (the hard case).
Writes events.json with the QPC time (time.perf_counter) of every play call.

Usage: python player.py --out DIR [--delay S] [--schedule short|long] [--device NAME]
--device default uses winsound.PlaySound (default output); any other value
plays through a PyAudioWPatch WASAPI output stream on the first output device
whose name contains NAME, opened and closed per segment.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import winsound
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIGNAL = HERE / "signal"

# (seconds after start, segment file)
SCHEDULES = {
    "long": [(0, "beeps"), (6, "beeps"), (22, "beeps"), (38, "beeps"), (56, "beeps"),
             (74, "speech"), (98, "beeps"), (116, "beeps"), (134, "beeps")],
    "short": [(0, "beeps"), (12, "beeps"), (20, "beeps")],
}


def play_on_device(path: Path, name: str) -> float:
    """Returns the QPC time right before the first frames are handed over."""
    import wave

    import pyaudiowpatch as pa

    p = pa.PyAudio()
    wasapi = p.get_host_api_info_by_type(pa.paWASAPI)["index"]
    dev = next(d for d in p.get_device_info_generator_by_host_api(host_api_index=wasapi)
               if d["maxOutputChannels"] > 0 and name.lower() in d["name"].lower())
    with wave.open(str(path)) as w:
        data = w.readframes(w.getnframes())
        s = p.open(format=pa.paInt16, channels=w.getnchannels(), rate=w.getframerate(),
                   output=True, output_device_index=dev["index"])
    t_write = time.perf_counter()
    s.write(data)
    s.stop_stream()
    s.close()
    p.terminate()
    return t_write


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--delay", type=float, default=3.0)
    ap.add_argument("--schedule", default="long")
    ap.add_argument("--device", default="default")
    args = ap.parse_args()
    print(os.getpid(), flush=True)
    markers = json.loads((SIGNAL / "markers.json").read_text())
    time.sleep(args.delay)
    start = time.perf_counter()
    events = []
    for offset, seg in SCHEDULES[args.schedule]:
        while time.perf_counter() < start + offset:
            time.sleep(0.005)
        t_call = time.perf_counter()
        if args.device == "default":
            winsound.PlaySound(str(SIGNAL / f"{seg}.wav"), winsound.SND_FILENAME)
        else:
            t_call = play_on_device(SIGNAL / f"{seg}.wav", args.device)
        events.append({"segment": seg, "t_call_qpc": t_call, "t_done_qpc": time.perf_counter(),
                       "markers": markers[seg]})
    (args.out / "events.json").write_text(json.dumps(events, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
