"""Runs Markus' recorder (origin/fix/install-script:app/core/meeting_recorder.py)
unchanged, loaded via `git show` into a temp dir, and records meta for analysis.

Usage: python run_markus.py --out DIR [--system-audio NAME]
Stops when a line is read from stdin (Markus' recorder reads stdin itself).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REF = "origin/fix/install-script:app/core/meeting_recorder.py"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--system-audio", default="default")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[3]
    src = subprocess.run(["git", "-C", str(repo), "show", REF], capture_output=True,
                         text=True, check=True, encoding="utf-8").stdout
    tmp = Path(tempfile.mkdtemp()) / "meeting_recorder.py"
    tmp.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("meeting_recorder", tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    t0 = time.perf_counter()
    meta = {"candidate": "markus", "t0_qpc": t0}
    (args.out / "meta.json").write_text(json.dumps(meta))
    error = None
    try:
        mod.record_meeting(args.out / "mixed.wav", "default", args.system_audio, 1.0, 0.7)
    except Exception as exc:  # report, don't hide
        error = repr(exc)
    t_stop = time.perf_counter()
    meta.update({"t_stop_qpc": t_stop, "wall_seconds": t_stop - t0, "error": error})
    (args.out / "meta.json").write_text(json.dumps(meta, indent=1))
    return 0 if error is None else 1


if __name__ == "__main__":
    sys.exit(main())
