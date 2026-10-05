"""Tests for the native capture helper (client/capture).

Covers what runs without real audio: the csc build, the read-only device
list, the WAV header repair on synthetic files, argument errors, the
recording loop with device-less silent tracks (SilentTracksDriver.cs), and
the harness join script. No device is recorded and nothing is played.
"""

from __future__ import annotations

import importlib.util
import json
import random
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path

import pytest

CAPTURE = Path(__file__).resolve().parent.parent
EXE = CAPTURE / "bin" / "VoxaCapture.exe"


def build(script: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True, text=True, timeout=300)


@pytest.fixture(scope="module")
def exe() -> Path:
    result = build(CAPTURE / "build.ps1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert EXE.is_file()
    return EXE


def run(exe: Path, *args: str) -> tuple[int, list[dict]]:
    # stdin is closed (EOF): a recording that got started anyway would stop at once
    result = subprocess.run([str(exe), *args], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    lines = result.stdout.decode("utf-8").splitlines()
    return result.returncode, [json.loads(line) for line in lines if line.strip()]


# ---------------------------------------------------------------- build

def test_build_produces_exe(exe: Path) -> None:
    assert exe.stat().st_size > 10_000


def test_build_fails_on_compile_error(tmp_path: Path) -> None:
    shutil.copy(CAPTURE / "build.ps1", tmp_path / "build.ps1")
    (tmp_path / "Broken.cs").write_text("class Broken { void M() { int x = ; } }", encoding="utf-8")
    result = build(tmp_path / "build.ps1")
    assert result.returncode != 0
    assert not (tmp_path / "bin" / "VoxaCapture.exe").exists()


# --------------------------------------------------------------- devices

def test_devices_lists_inputs_outputs_and_apps(exe: Path) -> None:
    code, lines = run(exe, "devices")
    assert code == 0
    assert len(lines) == 1
    result = lines[0]
    assert result["event"] == "geraete"
    for key in ("inputs", "outputs"):
        devices = result[key]
        assert isinstance(devices, list)
        for d in devices:
            assert set(d) == {"id", "name", "is_default", "sample_rate", "channels"}
            assert isinstance(d["id"], str) and d["id"]
            assert isinstance(d["name"], str)
            assert isinstance(d["is_default"], bool)
            assert d["sample_rate"] is None or d["sample_rate"] > 0
            assert d["channels"] is None or d["channels"] > 0
        assert sum(d["is_default"] for d in devices) <= 1
        assert len({d["id"] for d in devices}) == len(devices)
    for app in result["apps"]:
        assert set(app) == {"pid", "name", "active"}
        assert app["pid"] > 0 and isinstance(app["active"], bool)


# ---------------------------------------------------------------- repair

def synthetic_wav(path: Path, rate: int, frames: int, declared_frames: int, *,
                  extra_chunk: bool = False, trailing: bytes = b"") -> bytes:
    """Mono 16-bit WAV whose header claims declared_frames but holds frames."""
    rng = random.Random(rate + frames)
    data = struct.pack(f"<{frames}h", *(rng.randint(-32768, 32767) for _ in range(frames)))
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16)
    extra = struct.pack("<4sI", b"LIST", 5) + b"INFOx" + b"\x00" if extra_chunk else b""
    head_len = 12 + len(fmt) + len(extra) + 8
    declared = declared_frames * 2
    header = struct.pack("<4sI4s", b"RIFF", head_len - 8 + declared, b"WAVE") + fmt + extra \
        + struct.pack("<4sI", b"data", declared)
    path.write_bytes(header + data + trailing)
    return data


def read_wav(path: Path) -> tuple[int, bytes]:
    with wave.open(str(path), "rb") as w:
        return w.getframerate(), w.readframes(w.getnframes())


@pytest.mark.parametrize("rate, frames, declared, extra_chunk, trailing", [
    (48000, 48000, 0, False, b""),           # killed before the first header update
    (16000, 30000, 12000, False, b""),       # header one update behind
    (44100, 20000, 0, True, b"\x7f"),        # extra chunk, half frame at the end
])
def test_repair_restores_full_length(exe: Path, tmp_path: Path, rate: int, frames: int, declared: int,
                                     extra_chunk: bool, trailing: bytes) -> None:
    path = tmp_path / "eigene-00003.wav.part"
    data = synthetic_wav(path, rate, frames, declared, extra_chunk=extra_chunk, trailing=trailing)
    size_before = path.stat().st_size

    code, lines = run(exe, "repair", str(path))
    assert code == 0
    assert lines == [{"event": "repariert", "file": str(path), "old_data_bytes": declared * 2,
                      "data_bytes": frames * 2, "seconds": pytest.approx(frames / rate, abs=1e-6),
                      "changed": True}]
    got_rate, got = read_wav(path)
    assert got_rate == rate
    assert got == data
    assert path.stat().st_size == size_before
    repaired = path.read_bytes()

    code, lines = run(exe, "repair", str(path))
    assert code == 0
    assert lines[0]["changed"] is False
    assert path.read_bytes() == repaired


def test_repair_reports_each_file(exe: Path, tmp_path: Path) -> None:
    good = tmp_path / "gegenueber-00000.wav.part"
    synthetic_wav(good, 48000, 4800, 0)
    bad = tmp_path / "notes.txt"
    bad.write_text("not audio", encoding="utf-8")
    code, lines = run(exe, "repair", str(good), str(bad), str(tmp_path / "missing.wav"))
    assert code == 5  # the worst result wins
    assert [line["event"] for line in lines] == ["repariert", "fehler", "fehler"]
    assert [line.get("code") for line in lines[1:]] == ["wav", "ausgabe"]
    assert bad.read_text(encoding="utf-8") == "not audio"


# --------------------------------------------------------- argument errors

def test_argument_errors(exe: Path, tmp_path: Path) -> None:
    out = str(tmp_path / "out")
    cases = [
        [],
        ["bogus"],
        ["record", "--gegenueber", "device"],
        ["record", "--out"],
        ["record", "--out", out],
        ["record", "--out", out, "--gegenueber", "zoom"],
        ["record", "--out", out, "--gegenueber", "app"],
        ["record", "--out", out, "--gegenueber", "app", "--pid", "abc"],
        ["record", "--out", out, "--gegenueber", "app", "--pid", "0"],
        ["record", "--out", out, "--gegenueber", "app", "--pid", "4", "--device", "default"],
        ["record", "--out", out, "--gegenueber", "device", "--pid", "4"],
        ["record", "--out", out, "--gegenueber", "device", "--section-seconds", "-1"],
        ["record", "--out", out, "--gegenueber", "device", "--section-seconds", "abc"],
        ["record", "--out", out, "--gegenueber", "device", "--section-seconds", "0.000001"],
        ["record", "--out", out, "--gegenueber", "device", "--volume", "3"],
        ["record", "stray", "--out", out, "--gegenueber", "device"],
        ["repair"],
    ]
    for args in cases:
        code, lines = run(exe, *args)
        assert code == 2, args
        assert len(lines) == 1, args
        assert lines[0]["event"] == "fehler" and lines[0]["code"] == "argumente" and lines[0]["fatal"] is True, args
        assert lines[0]["message"], args
    assert not (tmp_path / "out").exists()  # nothing was created


def test_unknown_process_is_a_device_error(exe: Path, tmp_path: Path) -> None:
    code, lines = run(exe, "record", "--out", str(tmp_path / "out"), "--gegenueber", "app", "--pid", "2147483645")
    assert code == 3
    assert lines == [{"event": "fehler", "code": "geraet", "message": "no running process with pid 2147483645",
                      "fatal": True, "track": "gegenueber"}]


def test_unusable_output_directory(exe: Path, tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    code, lines = run(exe, "record", "--out", str(blocker), "--gegenueber", "device")
    assert code == 4
    assert lines[0]["event"] == "fehler" and lines[0]["code"] == "ausgabe"


# ----------------------------------------------------------- harness join

def test_harness_join_concatenates_sections(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("harness_join", CAPTURE / "harness_join.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    events = [{"event": "gestartet", "t0_qpc": 1234.5}]
    expected = {}
    for track, rate in (("eigene", 16000), ("gegenueber", 48000)):
        chunks = []
        for index, seconds in enumerate((2, 1)):
            path = tmp_path / f"{track}-{index:05d}.wav"
            data = bytes([index + 1, 0]) * (rate * seconds)
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(data)
            chunks.append(data)
            events.append({"event": "abschnitt", "track": track, "index": index, "file": str(path),
                           "start_seconds": 2.0 * index, "duration_seconds": float(seconds), "sample_rate": rate})
        expected[track] = (rate, b"".join(chunks))
    events.append({"event": "beendet", "wall_seconds": 3.0})
    log = tmp_path / "log.txt"
    log.write_text("\n".join(json.dumps(e) for e in events) + "\n{\n \"exit_code\": 0\n}\n", encoding="utf-8")

    meta = module.join(tmp_path, log)

    assert meta == {"candidate": "VoxaCapture", "t0_qpc": 1234.5, "wall_seconds": 3.0}
    assert read_wav(tmp_path / "mic.wav") == expected["eigene"]
    assert read_wav(tmp_path / "loopback.wav") == expected["gegenueber"]
    assert json.loads((tmp_path / "meta.json").read_text(encoding="utf-8")) == meta


# ------------------------------------------- recording loop without devices

CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


@pytest.fixture(scope="module")
def silent_driver(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("driver") / "SilentTracksDriver.exe"
    sources = sorted(str(p) for p in CAPTURE.glob("*.cs")) + [str(CAPTURE / "tests" / "SilentTracksDriver.cs")]
    result = subprocess.run([str(CSC), "-nologo", "-platform:x64", "-main:VoxaCapture.Tests.SilentTracksDriver",
                             f"-out:{out}", *sources], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    return out


def start_driver(driver: Path, out: Path) -> subprocess.Popen:
    return subprocess.Popen([str(driver), str(out), "1"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def events_of(stdout: bytes) -> list[dict]:
    return [json.loads(line) for line in stdout.decode("utf-8").splitlines() if line.strip()]


def test_recording_loop_writes_sections_on_the_grid(silent_driver: Path, tmp_path: Path) -> None:
    proc = start_driver(silent_driver, tmp_path)
    try:
        time.sleep(2.5)
        out, err = proc.communicate(b"stop\n", timeout=30)
    finally:
        proc.kill()
    assert proc.returncode == 0, err.decode(errors="replace")
    events = events_of(out)
    assert events[-1]["event"] == "beendet" and events[-1]["exit_code"] == 0
    assert any(e["event"] == "pegel" for e in events)
    wall = events[-1]["wall_seconds"]
    for track, rate in (("eigene", 16000), ("gegenueber", 48000)):
        sections = [e for e in events if e["event"] == "abschnitt" and e["track"] == track]
        assert [s["index"] for s in sections] == list(range(len(sections)))
        assert len(sections) == 3
        for s in sections[:-1]:
            assert s["duration_seconds"] == 1.0 and s["frames"] == rate
        assert [s["start_seconds"] for s in sections] == [0.0, 1.0, 2.0]
        total = sum(s["frames"] for s in sections)
        assert abs(total - wall * rate) <= 1  # length = wall clock
        for s in sections:
            assert read_wav(Path(s["file"])) == (rate, bytes(2 * s["frames"]))
        assert events[-1]["tracks"][track]["sections"] == 3
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("when", ["during_recording", "at_stop"])
def test_output_failure_stops_the_recording_with_exit_4(silent_driver: Path, tmp_path: Path, when: str) -> None:
    # a directory with the name of the first finished section makes the rename fail:
    # at the 1 s section boundary, or when the open section is closed by an immediate EOF
    (tmp_path / "eigene-00000.wav").mkdir()
    proc = start_driver(silent_driver, tmp_path)
    try:
        if when == "during_recording":
            proc.wait(timeout=30)  # stdin stays open, no "stop": the failure has to end the run
            out, err = proc.stdout.read(), proc.stderr.read()
        else:
            out, err = proc.communicate(timeout=30)  # EOF stops at once
    finally:
        proc.kill()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
    events = events_of(out)
    assert proc.returncode == 4, err.decode(errors="replace")
    errors = [e for e in events if e["event"] == "fehler"]
    assert len(errors) == 1
    assert errors[0]["code"] == "ausgabe" and errors[0]["fatal"] is True and errors[0]["track"] == "eigene"
    assert "\r" not in errors[0]["message"] and "\n" not in errors[0]["message"]
    assert events[-1]["event"] == "beendet" and events[-1]["exit_code"] == 4
    if when == "during_recording":
        assert events[-1]["wall_seconds"] >= 1.0  # ended by the failure at the boundary
    assert b"Unhandled" not in err
    assert (tmp_path / "eigene-00000.wav.part").is_file()  # left for repair
    finished = [e for e in events if e["event"] == "abschnitt"]
    assert all(e["track"] == "gegenueber" for e in finished) and finished
    for e in finished:
        assert Path(e["file"]).is_file()
