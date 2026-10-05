#!/usr/bin/env bash
# Builds VoxaCapture.exe with the C# compiler that ships with .NET Framework 4.x.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p bin
/c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe -nologo -optimize+ -platform:x64 \
  -out:bin/VoxaCapture.exe VoxaCapture.cs
ls -l bin/VoxaCapture.exe
