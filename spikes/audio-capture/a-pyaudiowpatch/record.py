"""Candidate A: PyAudioWPatch, two independent callback streams -> two WAVs.

Usage: python record.py --out DIR [--duration S] [--mic-rate HZ] [--loopback NAME]
Stops after --duration seconds or when a line is read from stdin.
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pyaudiowpatch as pa

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
from trackwriter import TrackWriter, to_mono_int16, write_meta  # noqa: E402

IDLE_PAD_AFTER = 0.3   # seconds without packets before the watchdog pads
IDLE_PAD_MARGIN = 0.2  # keep this much headroom for late packets


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--mic-rate", type=int, default=0, help="force mic rate (test)")
    ap.add_argument("--block-ms", type=int, default=20)
    ap.add_argument("--loopback", default="default", help="substring of the output device name")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    p = pa.PyAudio()
    wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
    mic = p.get_device_info_by_index(wasapi["defaultInputDevice"])
    if args.loopback == "default":
        lb = p.get_default_wasapi_loopback()
    else:
        lb = next(d for d in p.get_loopback_device_info_generator()
                  if args.loopback.lower() in d["name"].lower())

    q: queue.SimpleQueue = queue.SimpleQueue()
    status_counts = {"mic": 0, "loopback": 0}

    def make_cb(name: str, channels: int):
        def cb(data, n, ti, status):
            if status:
                status_counts[name] += 1
            q.put((name, ti["input_buffer_adc_time"], ti["current_time"], n, channels, data))
            return (None, pa.paContinue)
        return cb

    streams = {}
    specs = {}
    for name, dev in (("mic", mic), ("loopback", lb)):
        rate = int(dev["defaultSampleRate"])
        if name == "mic" and args.mic_rate:
            rate = args.mic_rate
        ch = int(dev["maxInputChannels"])
        specs[name] = (rate, ch, dev["name"])
        streams[name] = p.open(format=pa.paInt16, channels=ch, rate=rate, input=True,
                               input_device_index=dev["index"],
                               frames_per_buffer=rate * args.block_ms // 1000,
                               stream_callback=make_cb(name, ch), start=False)

    t0 = time.perf_counter()
    writers = {n: TrackWriter(args.out / f"{n}.wav", specs[n][0], t0) for n in specs}
    meta = {"candidate": "A-pyaudiowpatch", "t0_qpc": t0,
            "devices": {n: {"name": s[2], "rate": s[0], "channels": s[1]} for n, s in specs.items()}}
    write_meta(args.out, meta)

    stop = threading.Event()
    t_stop_box = [float("inf")]
    max_q = [0]

    def writer_loop():
        while True:
            try:
                name, adc, cur, n, ch, data = q.get(timeout=0.1)
            except queue.Empty:
                if stop.is_set():
                    break
                name = None
            if name is not None:
                frames = np.frombuffer(data, np.int16).reshape(-1, ch)
                # PortAudio reports adc == current time for loopback, so use
                # arrival time minus packet length for both tracks.
                ts = cur - n / writers[name].rate
                if ts >= t_stop_box[0]:
                    continue
                writers[name].write_packet(ts, to_mono_int16(frames))
                max_q[0] = max(max_q[0], q.qsize())
            now = time.perf_counter()
            for w in writers.values():
                last = w.last_packet_wall or t0
                if now - last > IDLE_PAD_AFTER:
                    w.pad_until(now - IDLE_PAD_MARGIN)

    wt = threading.Thread(target=writer_loop, daemon=True)
    wt.start()
    for s in streams.values():
        s.start_stream()

    if args.duration:
        time.sleep(args.duration)
    else:
        sys.stdin.readline()
    t_stop = time.perf_counter()
    t_stop_box[0] = t_stop
    for s in streams.values():
        s.stop_stream()
        s.close()
    p.terminate()
    stop.set()
    wt.join()
    for w in writers.values():
        w.pad_until(t_stop)
        w.close()
    meta.update({"t_stop_qpc": t_stop, "wall_seconds": t_stop - t0,
                 "status_flags": status_counts, "max_queue": max_q[0],
                 "tracks": {n: w.stats() for n, w in writers.items()}})
    write_meta(args.out, meta)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
