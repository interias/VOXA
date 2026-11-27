# Builds and runs the AEC spike measurement. Writes out/results.md (tables as
# printed) and out/results.jsonl (one JSON object per row). Synthetic signals
# only; no audio device is opened. Arguments are passed to AecBench.exe
# (--quick: 3-min drift runs instead of 10 and 5 min, about 7 instead of
# 11 min on an i9-10900K; --only PREFIX: only the candidates whose name
# starts so).
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
& (Join-Path $here 'build.ps1')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$out = Join-Path $here 'out'
& (Join-Path $here 'bin\AecBench.exe') $out @args
exit $LASTEXITCODE
