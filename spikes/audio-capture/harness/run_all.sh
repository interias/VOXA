#!/usr/bin/env bash
# Runs the long (150 s) scenario for every candidate, then the crash tests.
# Loopback/playback device: "Realtek" (unused output -> deterministic silence).
set -u
cd "$(dirname "$0")/.."
H=harness/.venv/Scripts/python.exe
A=a-pyaudiowpatch/.venv/Scripts/python.exe
B=b-soundcard/.venv/Scripts/python.exe
C=c-dotnet-wasapi/bin/VoxaCapture.exe
DEV=${DEV:-Realtek}
run() { name=$1; shift; echo "=== $name"; $H harness/run.py --out "out/$name" --seconds 150 --device "$DEV" "$@" | grep -v '^ *\[\|^ *[0-9.]*,\?$\|^ *\],\?$'; sleep 3; }
run A-long -- $A a-pyaudiowpatch/record.py --loopback "$DEV"
run B-long -- $B b-soundcard/record.py --loopback "$DEV"
run C-long -- $C --loopback "$DEV"
run D-long --pass-pid -- $C
run M-long -- $A markus-repro/run_markus.py --system-audio "$DEV"
echo "=== crash tests"
$H harness/run.py --out out/A-kill --seconds 150 --kill-after 20 --device "$DEV" --schedule short -- $A a-pyaudiowpatch/record.py --loopback "$DEV" | grep exit
sleep 15
$H harness/run.py --out out/C-kill --seconds 150 --kill-after 20 --device "$DEV" --schedule short -- $C --loopback "$DEV" | grep exit
sleep 15
echo done
