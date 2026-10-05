"""Sanity check: transcribe the TTS segment from the loopback and mic tracks.

Cuts [speech start - 0.5 s, +10 s] from each track (speech segment position
from events.json), resamples to 16 kHz and runs faster-whisper (cached model).
Prints the word overlap with the known sentence (and the text for loopback only,
since the mic window may also contain speech from the room).
Usage: python transcribe_check.py RUNDIR [MODEL]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import soundfile as sf
from faster_whisper import WhisperModel

HERE = Path(__file__).resolve().parent


def words(s: str) -> set[str]:
    s = s.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return set(re.findall(r"[a-z]+", s))


def main() -> int:
    run = Path(sys.argv[1])
    model_name = sys.argv[2] if len(sys.argv) > 2 else "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    meta = json.loads((run / "meta.json").read_text())
    ev = next(e for e in json.loads((run / "events.json").read_text()) if e["segment"] == "speech")
    start = ev["t_call_qpc"] - meta["t0_qpc"] + 0.5
    ref = words((HERE / "signal" / "sentence.txt").read_text(encoding="utf-8"))
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    out = {}
    for name in ("loopback", "mic"):
        x, rate = sf.read(str(run / f"{name}.wav"), dtype="float32")
        seg = x[int(start * rate): int((start + 10) * rate)]
        seg16 = np.interp(np.arange(0, len(seg), rate / 16000), np.arange(len(seg)), seg).astype(np.float32)
        segments, _ = model.transcribe(seg16, language="de", vad_filter=False)
        text = " ".join(s.text.strip() for s in segments)
        w = words(text)
        out[name] = {"word_recall": round(len(w & ref) / len(ref), 2)}
        if name == "loopback":  # mic text may contain room speech: keep only the score
            out[name]["text"] = text
    (run / "transcribe.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
