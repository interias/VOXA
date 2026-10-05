"""Checks the WAVs left behind by a killed recorder (run.py --kill-after).

Reports per file: header data size vs bytes on disk, whether soundfile and
ffprobe can read it as-is, and the length after repairing the header.
Usage: python check_crash.py RUNDIR
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
from trackwriter import repair_wav  # noqa: E402


def main() -> int:
    run = Path(sys.argv[1])
    out = {}
    for wav in sorted(run.glob("*.wav")):
        size = wav.stat().st_size
        with open(wav, "rb") as f:
            hdr = f.read(44)
        declared = struct.unpack("<I", hdr[40:44])[0]
        r = {"bytes_on_disk_data": size - 44, "header_data_bytes": declared,
             "seconds_on_disk": round((size - 44) / 2 / 48000, 2),
             "seconds_in_header": round(declared / 2 / 48000, 2)}
        try:
            info = sf.info(str(wav))
            r["soundfile_reads_s"] = round(info.duration, 2)
        except Exception as e:
            r["soundfile_reads_s"] = f"error: {e}"
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(wav)], capture_output=True, text=True)
        r["ffprobe_s"] = p.stdout.strip() or p.stderr.strip()[:120]
        fixed = wav.with_suffix(".repaired.wav")
        shutil.copy(wav, fixed)
        repair_wav(fixed)
        r["repaired_s"] = round(sf.info(str(fixed)).duration, 2)
        fixed.unlink()
        out[wav.name] = r
    (run / "crash.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
