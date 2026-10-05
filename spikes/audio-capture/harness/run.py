"""Runs one capture candidate against the player and samples CPU/RSS.

Usage:
  python run.py --name A --out OUTDIR --seconds 150 -- <recorder cmd ...>
The recorder command gets "--out OUTDIR" appended (and "--pid PLAYERPID" if
--pass-pid). It is stopped by writing a line to its stdin, or killed hard with
--kill-after S (crash test).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import psutil

HERE = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seconds", type=float, default=150)
    ap.add_argument("--schedule", default="long")
    ap.add_argument("--kill-after", type=float, default=0)
    ap.add_argument("--pass-pid", action="store_true")
    ap.add_argument("--no-player", action="store_true")
    ap.add_argument("--device", default="default", help="player output device")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = [c for c in args.cmd if c != "--"]
    if Path(cmd[0]).exists():
        cmd[0] = str(Path(cmd[0]).resolve())
    args.out.mkdir(parents=True, exist_ok=True)

    player = None
    if not args.no_player:
        player = subprocess.Popen([sys.executable, str(HERE / "player.py"), "--out", str(args.out),
                                   "--delay", "3", "--schedule", args.schedule,
                                   "--device", args.device],
                                  stdout=subprocess.PIPE, text=True)
        player_pid = int(player.stdout.readline())
        if args.pass_pid:
            cmd += ["--pid", str(player_pid)]
    rec = subprocess.Popen(cmd + ["--out", str(args.out)], stdin=subprocess.PIPE, text=True)
    ps = psutil.Process(rec.pid)
    samples = []
    t_start = time.perf_counter()
    limit = args.kill_after or args.seconds
    known: dict[int, psutil.Process] = {}
    while time.perf_counter() - t_start < limit and rec.poll() is None:
        # keep Process objects so cpu_percent() measures since the last call
        for p in [ps] + ps.children(recursive=True):
            known.setdefault(p.pid, p)
        procs = list(known.values())
        cpu = 0.0
        rss = 0
        for p in procs:
            try:
                cpu += p.cpu_percent(None)
                rss += p.memory_info().rss
            except psutil.Error:
                pass
        samples.append((time.perf_counter() - t_start, cpu, rss))
        time.sleep(1.0)
    if args.kill_after:
        for p in ps.children(recursive=True):
            p.kill()
        rec.kill()  # TerminateProcess, like kill -9
        rec.wait()
    else:
        rec.stdin.write("stop\n")
        rec.stdin.flush()
        rec.wait(timeout=30)
    if player:
        player.wait(timeout=60)
    s = samples[3:]  # skip startup (cpu_percent needs a baseline)
    res = {
        "exit_code": rec.returncode,
        "cpu_percent_one_core_mean": sum(x[1] for x in s) / max(1, len(s)),
        "cpu_percent_one_core_max": max((x[1] for x in s), default=None),
        "cpu_percent_of_machine_mean": sum(x[1] for x in s) / max(1, len(s)) / psutil.cpu_count(),
        "rss_mb_first": s[0][2] / 2**20 if s else None,
        "rss_mb_last": s[-1][2] / 2**20 if s else None,
        "rss_mb_max": max((x[2] for x in s), default=0) / 2**20,
        "samples": samples,
    }
    (args.out / "resources.json").write_text(json.dumps(res, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k != "samples"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
