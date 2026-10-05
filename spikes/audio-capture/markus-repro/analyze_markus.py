"""Analyzes a run of Markus' recorder (mixed.wav, meta.json, events.json).

Shows: file length vs wall clock, and where each played marker ends up in the
mixed file. Markers are played at known QPC times; a correct recorder places
them at (t_call - t0 + offset) plus a constant latency. Pairing blocks from
both queues makes the file timeline follow the loopback packets instead.

Usage (harness venv): python analyze_markus.py RUNDIR
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness"))
from analyze import CHIRP, xcorr_valid  # noqa: E402


def main() -> int:
    run = Path(sys.argv[1])
    meta = json.loads((run / "meta.json").read_text())
    events = json.loads((run / "events.json").read_text())
    x, rate = sf.read(str(run / "mixed.wav"), dtype="float32")
    t0 = meta["t0_qpc"]
    res = {"error": meta.get("error"), "wall_seconds": round(meta["wall_seconds"], 2),
           "file_seconds": round(len(x) / rate, 2)}
    res["missing_seconds"] = round(meta["wall_seconds"] - len(x) / rate, 2)
    # global matched filter, peaks >= 0.5 s apart
    c = np.abs(xcorr_valid(x.astype(np.float64), CHIRP))
    thr = 10 * np.median(c)
    peaks = []
    i = 0
    order = np.argsort(c)[::-1]
    taken = np.zeros(len(c), bool)
    for j in order:
        if c[j] < thr:
            break
        if taken[j]:
            continue
        peaks.append(j / rate)
        taken[max(0, j - rate // 2): j + rate // 2] = True
    peaks.sort()
    expected = [ev["t_call_qpc"] - t0 + m for ev in events for m in ev["markers"]]
    res["markers_played"] = len(expected)
    res["markers_found_in_file"] = len(peaks)
    # offset of the first found marker of each segment vs its expected time
    seg_first = [ev["t_call_qpc"] - t0 + ev["markers"][0] for ev in events]
    offs = []
    for e in seg_first:
        cand = [p for p in peaks if p - e > -30 and p - e < 30]
        offs.append(None if not cand else round(min(cand, key=lambda p: abs(p - e)) - e, 2))
    res["segment_first_marker_offset_s"] = offs
    (run / "analysis.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
