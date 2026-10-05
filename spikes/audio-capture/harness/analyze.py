"""Analyzes one run directory (mic.wav, loopback.wav, meta.json, events.json).

Metrics:
- track length vs wall clock
- loopback markers: detected onset - expected onset (from player QPC times)
- mic markers (speaker -> room -> mic): mic onset - loopback onset per marker
  (inter-track alignment; a dropped mic block would show up as a jump)
- runs of digital silence (exact zeros) in the mic track = padding/drops

Usage: python analyze.py RUNDIR [--track-names mic loopback]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf


CHIRP = np.load(Path(__file__).resolve().parent / "signal" / "chirp.npy")


def xcorr_valid(x: np.ndarray, t: np.ndarray) -> np.ndarray:
    """np.correlate(x, t, 'valid') via FFT."""
    n = 1 << int(np.ceil(np.log2(len(x) + len(t))))
    c = np.fft.irfft(np.fft.rfft(x, n) * np.conj(np.fft.rfft(t, n)), n)
    return c[:len(x) - len(t) + 1]


def find_chirp(x: np.ndarray, rate: int, center: float, before: float, after: float,
               min_snr: float = 8.0) -> float | None:
    """Matched-filter search for the marker chirp in [center-before, center+after]."""
    tmpl = CHIRP if rate == 48000 else np.interp(
        np.arange(int(len(CHIRP) * rate / 48000)) * 48000 / rate, np.arange(len(CHIRP)), CHIRP)
    a = max(0, int((center - before) * rate))
    b = min(len(x), int((center + after) * rate) + len(tmpl))
    w = x[a:b]
    if len(w) < len(tmpl) * 2:
        return None
    c = np.abs(xcorr_valid(w, tmpl))
    i = int(np.argmax(c))
    if c[i] < min_snr * (np.median(c) + 1e-12):
        return None
    return (a + i) / rate


def zero_runs(x: np.ndarray, rate: int, min_ms: float = 20) -> list[tuple[float, float]]:
    z = np.concatenate([[0], (x == 0).astype(np.int8), [0]])
    d = np.diff(z)
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    return [(s / rate, (e - s) / rate) for s, e in zip(starts, ends) if (e - s) / rate * 1000 >= min_ms]


def match(detected: list[float], expected: list[float], win: float = 0.3):
    out = []
    det = np.array(detected)
    for e in expected:
        if len(det) == 0:
            out.append((e, None))
            continue
        i = int(np.argmin(np.abs(det - e)))
        out.append((e, float(det[i]) if abs(det[i] - e) <= win else None))
    return out


def stats(v):
    v = np.array([x for x in v if x is not None])
    if len(v) == 0:
        return None
    return {"n": int(len(v)), "mean_ms": round(float(v.mean() * 1e3), 2),
            "std_ms": round(float(v.std() * 1e3), 2),
            "min_ms": round(float(v.min() * 1e3), 2), "max_ms": round(float(v.max() * 1e3), 2)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    args = ap.parse_args()
    run = args.run
    meta = json.loads((run / "meta.json").read_text())
    events = json.loads((run / "events.json").read_text()) if (run / "events.json").exists() else []
    t0 = meta["t0_qpc"]
    res: dict = {"candidate": meta.get("candidate")}
    tracks = {}
    for name in ("mic", "loopback"):
        p = run / f"{name}.wav"
        if p.exists():
            x, rate = sf.read(str(p), dtype="float32", always_2d=True)
            tracks[name] = (x[:, 0], rate)
    wall = meta.get("wall_seconds")
    res["wall_seconds"] = wall
    res["lengths_s"] = {n: round(len(x) / r, 3) for n, (x, r) in tracks.items()}
    if wall:
        res["length_minus_wall_ms"] = {n: round((len(x) / r - wall) * 1e3, 1) for n, (x, r) in tracks.items()}

    expected = []  # (segment index, expected time on the track timeline)
    for i, ev in enumerate(events):
        for m in ev["markers"]:
            expected.append((i, ev["t_call_qpc"] - t0 + m))
    exp_t = [e[1] for e in expected]

    lb_track = tracks.get("loopback")
    lb = [(e, find_chirp(*lb_track, e, 0.4, 0.6) if lb_track else None) for e in exp_t]
    lb_err = [(d - e) if d is not None else None for e, d in lb]
    res["loopback_vs_playcall"] = stats(lb_err)
    res["loopback_missing_markers"] = sum(1 for _, d in lb if d is None)
    # drift: fit error vs time (only matched)
    pts = [(e, d - e) for e, d in lb if d is not None]
    if len(pts) > 3:
        a = np.array(pts)
        res["loopback_err_slope_ms_per_min"] = round(float(np.polyfit(a[:, 0], a[:, 1], 1)[0] * 60e3), 3)
        # per segment mean error, to see jumps after gaps
        seg_err = {}
        for (i, _), err in zip(expected, lb_err):
            if err is not None:
                seg_err.setdefault(i, []).append(err * 1e3)
        res["loopback_err_per_segment_ms"] = [round(float(np.mean(v)), 1) for _, v in sorted(seg_err.items())]
    if "mic" in tracks:
        diffs = []
        for _, l in lb:
            m = find_chirp(*tracks["mic"], l, 0.1, 0.3, min_snr=10.0) if l is not None else None
            diffs.append(None if m is None else m - l)
        res["mic_minus_loopback"] = stats(diffs)
        res["mic_markers_heard"] = sum(1 for d in diffs if d is not None)
        res["mic_minus_loopback_per_marker_ms"] = [None if d is None else round(d * 1e3, 1) for d in diffs]
        ok = [(l, d) for (_, l), d in zip(lb, diffs) if d is not None]
        if len(ok) > 3:
            a = np.array(ok)
            res["mic_minus_loopback_slope_ms_per_min"] = round(float(np.polyfit(a[:, 0], a[:, 1], 1)[0] * 60e3), 3)
        x, r = tracks["mic"]
        zr = zero_runs(x, r)
        res["mic_zero_runs"] = {"count": len(zr), "total_s": round(sum(z[1] for z in zr), 3),
                                "first": [(round(a, 2), round(b, 3)) for a, b in zr[:5]]}
        res["mic_rms_dbfs"] = round(float(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12)), 1)
    if "loopback" in tracks:
        x, r = tracks["loopback"]
        zr = zero_runs(x, r, 200)
        res["loopback_silent_runs_ge200ms"] = {"count": len(zr), "total_s": round(sum(z[1] for z in zr), 2)}
    res["meta_tracks"] = meta.get("tracks")
    for k in ("status_flags", "max_queue"):
        if k in meta:
            res[k] = meta[k]
    if (run / "resources.json").exists():
        rr = json.loads((run / "resources.json").read_text())
        res["resources"] = {k: (round(v, 2) if isinstance(v, float) else v)
                            for k, v in rr.items() if k != "samples"}
    (run / "analysis.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
