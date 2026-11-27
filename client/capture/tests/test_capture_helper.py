"""Tests for the native capture helper (client/capture).

Covers what runs without real audio: the csc build, the read-only device
list, the WAV header repair on synthetic files, argument errors and the
recording loop with device-less silent tracks (SilentTracksDriver.cs), the
pause cut with a synthetic signal (SyntheticTrackDriver.cs) and the echo
cancellation of the Eigene Spur with synthetic scenes through the real DSP
(EchoTracksDriver.cs, ADR 0006). No device is recorded and nothing is played.
"""

from __future__ import annotations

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
        ["record", "--out", out, "--gegenueber", "device", "--aec", "maybe"],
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


# ------------------------------------------- recording loop without devices

CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def build_driver(name: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("driver") / f"{name}.exe"
    sources = sorted(str(p) for p in CAPTURE.glob("*.cs")) + [str(CAPTURE / "tests" / f"{name}.cs")]
    result = subprocess.run([str(CSC), "-nologo", "-platform:x64", f"-main:VoxaCapture.Tests.{name}",
                             f"-out:{out}", *sources], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    return out


@pytest.fixture(scope="module")
def silent_driver(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_driver("SilentTracksDriver", tmp_path_factory)


def start_driver(driver: Path, out: Path) -> subprocess.Popen:
    return subprocess.Popen([str(driver), str(out), "1"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def events_of(stdout: bytes) -> list[dict]:
    return [json.loads(line) for line in stdout.decode("utf-8").splitlines() if line.strip()]


def test_recording_loop_writes_gapless_sections(silent_driver: Path, tmp_path: Path) -> None:
    # N = 1: the pause search runs from 0.5 to 1.5 s (M = N / 2); silence has
    # no quieter spot, so every section is cut at the latest point, 1.5 s
    proc = start_driver(silent_driver, tmp_path)
    try:
        time.sleep(3.6)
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
            assert s["duration_seconds"] == 1.5 and s["frames"] == rate * 3 // 2
        assert [s["start_seconds"] for s in sections] == [0.0, 1.5, 3.0]
        total = sum(s["frames"] for s in sections)
        assert abs(total - wall * rate) <= 1  # length = wall clock
        for s in sections:
            assert read_wav(Path(s["file"])) == (rate, bytes(2 * s["frames"]))
        assert events[-1]["tracks"][track]["sections"] == 3
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("when", ["during_recording", "at_stop"])
def test_output_failure_stops_the_recording_with_exit_4(silent_driver: Path, tmp_path: Path, when: str) -> None:
    # a directory with the name of the first finished section makes the rename fail:
    # at the first cut (1.5 s), or when the open section is closed by an immediate EOF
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
        assert events[-1]["wall_seconds"] >= 1.5  # ended by the failure at the first cut
    assert b"Unhandled" not in err
    assert (tmp_path / "eigene-00000.wav.part").is_file()  # left for repair
    finished = [e for e in events if e["event"] == "abschnitt"]
    assert all(e["track"] == "gegenueber" for e in finished) and finished
    for e in finished:
        assert Path(e["file"]).is_file()


# ------------------------------------------- pause cut with synthetic audio

@pytest.fixture(scope="module")
def synthetic_driver(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_driver("SyntheticTrackDriver", tmp_path_factory)


def synthetic_signal(rate: int, seconds: float, pause_start: float | None, pause_seconds: float) -> bytes:
    """The signal of SyntheticTrackDriver.cs: 400 Hz triangle tone, silent in the pause."""
    period = rate // 400
    tone = [(abs(2 * p - period) - period // 2) * (16000 // period) for p in range(period)]
    total = round(seconds * rate)
    samples = [tone[i % period] for i in range(total)]
    if pause_start is not None:
        start = round(pause_start * rate)
        samples[start:start + round(pause_seconds * rate)] = [0] * round(pause_seconds * rate)
    return struct.pack(f"<{total}h", *samples)


def run_synthetic(driver: Path, out: Path, rate: int, seconds: float,
                  pause_start: float | None = None, pause_seconds: float = 0.0) -> list[dict]:
    args = [str(driver), str(out), str(rate), "60", str(seconds)]
    if pause_start is not None:
        args += [str(pause_start), str(pause_seconds)]
    result = subprocess.run(args, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    sections = [e for e in events_of(result.stdout) if e["event"] == "abschnitt"]
    # gapless: each section starts after the frames before it, to the frame, and
    # the files joined are exactly the recorded signal
    assert [s["index"] for s in sections] == list(range(len(sections)))
    before = 0
    joined = b""
    for s in sections:
        assert s["start_seconds"] == pytest.approx(before / rate, abs=1e-6)
        assert s["duration_seconds"] == pytest.approx(s["frames"] / rate, abs=1e-6)
        got_rate, data = read_wav(Path(s["file"]))
        assert got_rate == rate and len(data) == 2 * s["frames"]
        joined += data
        before += s["frames"]
    assert before == round(seconds * rate)
    assert sum(s["duration_seconds"] for s in sections) == pytest.approx(seconds, abs=1e-5)
    assert joined == synthetic_signal(rate, seconds, pause_start, pause_seconds)
    assert not list(out.glob("*.part"))
    return sections


def test_pause_cut_lands_in_the_pause(synthetic_driver: Path, tmp_path: Path) -> None:
    # 0.6 s of silence at 55 s: the quietest 300 ms window lies inside it, and
    # of the equally silent ones the latest, centred at 55.45 s, is taken
    rate = 16000
    sections = run_synthetic(synthetic_driver, tmp_path, rate, 130.0, 55.0, 0.6)
    assert 55.15 <= sections[1]["start_seconds"] <= 55.45  # the whole window is silent
    # the second section has no pause: cut at its latest point, 70 s after its start
    assert [s["frames"] for s in sections] == [round(55.45 * rate), 70 * rate, round(4.55 * rate)]


def test_pause_cut_ignores_a_pause_before_50_seconds(synthetic_driver: Path, tmp_path: Path) -> None:
    # the pause at 45 s lies before the search range: the steady tone after it is cut at 70 s
    rate = 16000
    sections = run_synthetic(synthetic_driver, tmp_path, rate, 80.0, 45.0, 2.0)
    assert [s["frames"] for s in sections] == [70 * rate, 10 * rate]


@pytest.mark.parametrize("blocked, parts", [
    ("eigene-00001.wav.part", [70.15]),     # next .part not creatable: the old one keeps the tail
    ("eigene-00000.wav", [70.0, 0.15]),     # old one not renamable: the tail is already in the next
])
def test_pause_cut_failure_loses_nothing(synthetic_driver: Path, tmp_path: Path, blocked: str,
                                         parts: list[float]) -> None:
    # a directory in the way makes the cut at 70 s fail; the .part files left
    # behind hold every frame up to the cut search end (70.15 s)
    rate = 16000
    (tmp_path / blocked).mkdir()
    result = subprocess.run([str(synthetic_driver), str(tmp_path), str(rate), "60", "80"],
                            capture_output=True, timeout=60)
    assert result.returncode == 4, result.stderr.decode(errors="replace")
    assert not [e for e in events_of(result.stdout) if e["event"] == "abschnitt"]
    files = [tmp_path / f"eigene-{i:05d}.wav.part" for i in range(len(parts))]
    data = [f.read_bytes()[44:] for f in files]
    assert [len(d) for d in data] == [2 * round(p * rate) for p in parts]
    assert b"".join(data) == synthetic_signal(rate, 70.15, None, 0.0)


def test_pause_cut_of_a_steady_tone_is_at_70_seconds(synthetic_driver: Path, tmp_path: Path) -> None:
    rate = 48000
    sections = run_synthetic(synthetic_driver, tmp_path, rate, 150.0)
    assert [s["start_seconds"] for s in sections] == [0.0, 70.0, 140.0]
    assert [s["frames"] for s in sections] == [70 * rate, 70 * rate, 10 * rate]


# ------------------------------------------- echo cancellation (ADR 0006)

AEC_SECTION = {"erle_db", "windows", "bypassed_seconds"}
AEC_SUMMARY = {"erle_db", "windows", "delay_ms", "drift_ms_per_min", "delay_jumps", "restarts", "failed_at_seconds"}


@pytest.fixture(scope="module")
def echo_driver(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_driver("EchoTracksDriver", tmp_path_factory)


def run_echo(driver: Path, out: Path, scenario: str, *args: object) -> tuple[list[dict], dict]:
    """Runs a scene of EchoTracksDriver.cs (sections of N = 10 s, so the pause cut
    runs between 5 and 15 s) and checks what holds for every scene: both tracks
    gapless, start_seconds to the frame, files as reported, length = scene."""
    result = subprocess.run([str(driver), str(out), scenario, *map(str, args)], capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    events = events_of(result.stdout)
    started = next(e for e in events if e["event"] == "gestartet")
    ended = next(e for e in events if e["event"] == "beendet")
    for track in ("eigene", "gegenueber"):
        sections = [e for e in events if e["event"] == "abschnitt" and e["track"] == track]
        assert [s["index"] for s in sections] == list(range(len(sections)))
        position = 0.0
        for s in sections:
            assert s["start_seconds"] == pytest.approx(position, abs=1e-6)
            assert s["duration_seconds"] == pytest.approx(s["frames"] / s["sample_rate"], abs=1e-6)
            got_rate, data = read_wav(Path(s["file"]))
            assert got_rate == s["sample_rate"] and len(data) == 2 * s["frames"]
            assert s["duration_seconds"] <= 15.15 + 1e-6  # cut at the latest at N + M plus half a window
            position += s["duration_seconds"]
        assert position == pytest.approx(ended["wall_seconds"], abs=1e-5)
        assert ended["tracks"][track]["seconds"] == pytest.approx(ended["wall_seconds"], abs=1e-5)
    assert not list(out.glob("*.part"))
    aec_on = started["tracks"]["eigene"]["aec"]
    for s in (e for e in events if e["event"] == "abschnitt"):
        if s["track"] == "eigene" and aec_on:
            assert s["sample_rate"] == 16000
            assert set(s["aec"]) == AEC_SECTION
        else:
            assert "aec" not in s
    assert "aec" not in started["tracks"]["gegenueber"] and "aec" not in ended["tracks"]["gegenueber"]
    if aec_on:
        assert set(ended["tracks"]["eigene"]["aec"]) == AEC_SUMMARY
    else:
        assert "aec" not in ended["tracks"]["eigene"]
    measured = next(e for e in events if e["event"] == "messung")
    return events, measured


def aec_errors(events: list[dict]) -> list[dict]:
    return [e for e in events if e["event"] == "fehler"]


def eigene_sections(events: list[dict]) -> list[dict]:
    return [e for e in events if e["event"] == "abschnitt" and e["track"] == "eigene"]


def aec_summary(events: list[dict]) -> dict:
    return next(e for e in events if e["event"] == "beendet")["tracks"]["eigene"]["aec"]


# The scenes are shorter than in spike 0002 (12-60 s instead of 40 s-10 min):
# the DSP reaches 20 dB within 4-6 s, so 25 s leave 10 s of evaluation; 30 s
# of double talk give ~200 windows of 100 ms (1 % = 2 windows); the drift scene
# keeps 30 s after the jump. Each run takes 1-3 s.

@pytest.mark.parametrize("delay_ms", [20, 100, 200])
def test_aec_attenuates_the_echo(echo_driver: Path, tmp_path: Path, delay_ms: int) -> None:
    # far end alone, its echo delayed by 20-200 ms in the 48 kHz microphone
    events, m = run_echo(echo_driver, tmp_path, "daempfung", delay_ms, 48000)
    assert not aec_errors(events)
    assert next(e for e in events if e["event"] == "gestartet")["tracks"]["eigene"]["aec"] is True
    assert m["erle_db"] >= 20  # 15-24.5 s, measured from the files
    summary = aec_summary(events)
    assert summary["delay_ms"] == pytest.approx(delay_ms, abs=1)
    assert summary["erle_db"] >= 20 and summary["windows"] > 30
    assert summary["restarts"] == 0 and summary["delay_jumps"] == 0 and summary["failed_at_seconds"] is None
    assert sum(s["aec"]["windows"] for s in eigene_sections(events)) <= summary["windows"]


def test_aec_keeps_the_own_voice_in_double_talk(echo_driver: Path, tmp_path: Path) -> None:
    # own voice 6 dB under the echo, f0 130 Hz near the far end's 120 Hz, from 15 s on
    events, m = run_echo(echo_driver, tmp_path, "doppelsprechen")
    assert not aec_errors(events)
    assert m["correlation"] >= 0.9 > m["correlation_raw"]
    assert m["dt_windows"] >= 150
    assert m["loss_over_6db_pct"] <= 5
    assert m["loss_over_10db_pct"] <= 1


def test_aec_follows_drift_and_a_jump(echo_driver: Path, tmp_path: Path) -> None:
    # drift 1 ms/min (as measured in spike 0002), +43 ms at 30 s
    events, m = run_echo(echo_driver, tmp_path, "drift", 1)
    assert not aec_errors(events)
    summary = aec_summary(events)
    assert summary["delay_jumps"] == 1 and summary["restarts"] == 1
    assert summary["drift_ms_per_min"] == pytest.approx(1.0, abs=0.3)
    assert summary["delay_ms"] == pytest.approx(100 + 1.0 + 43, abs=1)
    assert m["erle_20_30_db"] >= 20
    assert m["t20_after_jump_s"] <= 10  # 20 dB again
    assert m["erle_last_10_db"] >= 20


def test_aec_survives_device_switches(echo_driver: Path, tmp_path: Path) -> None:
    # 15 s: other microphone (44.1 kHz, other room, 150 ms, +3 dB); 25 s: the
    # Gegenueber-Spur moves to a 44.1 kHz device
    events, m = run_echo(echo_driver, tmp_path, "geraetewechsel")
    assert not aec_errors(events)
    summary = aec_summary(events)
    assert summary["restarts"] == 2 and summary["failed_at_seconds"] is None
    assert summary["delay_ms"] == pytest.approx(150, abs=1)
    assert all(s["sample_rate"] == 16000 for s in eigene_sections(events))  # no new section for the microphone
    gegenueber = [e for e in events if e["event"] == "abschnitt" and e["track"] == "gegenueber"]
    assert any(s["start_seconds"] == 25.0 and s["sample_rate"] == 44100 for s in gegenueber)
    assert m["t20_after_switch_s"] <= 15
    assert m["erle_last_10_db"] >= 20


def test_aec_takes_silence_as_reference_in_pauses(echo_driver: Path, tmp_path: Path) -> None:
    # the far end pauses for 10 s twice without any packets (the DSP refuses
    # input after ~6 s without reference); the own voice talks in the pauses
    events, m = run_echo(echo_driver, tmp_path, "referenzpausen", 100, 48000)
    assert not aec_errors(events)
    assert aec_summary(events)["failed_at_seconds"] is None
    assert next(e for e in events if e["event"] == "beendet")["tracks"]["gegenueber"]["padded_seconds"] >= 15
    assert m["correlation_pauses"] >= 0.9
    assert m["erle_after_pause_db"] >= 20


def test_aec_unavailable_at_start_records_without_it(echo_driver: Path, tmp_path: Path) -> None:
    # DSP not creatable (e.g. an N edition without Media Feature Pack): as with --aec off
    events, m = run_echo(echo_driver, tmp_path, "ausfall_start")
    started = next(e for e in events if e["event"] == "gestartet")
    assert started["tracks"]["eigene"]["aec"] is False
    errors = aec_errors(events)
    assert len(errors) == 1
    error = errors[0]
    assert (error["code"], error["fatal"], error["track"], error["hresult"]) == ("aec", False, "eigene", "0x80040154")
    assert events.index(error) == events.index(started) + 1
    assert all(s["sample_rate"] == 48000 for s in eigene_sections(events))
    assert m["eigene_identical"] and m["gegenueber_identical"]


def test_aec_failure_during_recording_bypasses_it(echo_driver: Path, tmp_path: Path) -> None:
    # the DSP refuses input at 5 s (DMO_E_NOTACCEPTING): microphone unchanged, same rate, same sections
    events, m = run_echo(echo_driver, tmp_path, "ausfall_laufend")
    errors = aec_errors(events)
    assert len(errors) == 1
    error = errors[0]
    assert (error["code"], error["fatal"], error["track"], error["hresult"]) == ("aec", False, "eigene", "0x80040204")
    assert aec_summary(events)["failed_at_seconds"] == 5.0
    sections = eigene_sections(events)
    assert all(s["sample_rate"] == 16000 for s in sections)
    assert sum(s["aec"]["bypassed_seconds"] for s in sections) == pytest.approx(12 - 5, abs=1e-6)
    assert m["raw_after_failure"]


def test_aec_off_is_unchanged(echo_driver: Path, tmp_path: Path) -> None:
    # --aec off: both tracks byte for byte as delivered, at their device rates, no aec blocks
    events, m = run_echo(echo_driver, tmp_path, "off")
    assert not aec_errors(events)
    assert next(e for e in events if e["event"] == "gestartet")["tracks"]["eigene"]["aec"] is False
    assert all(s["sample_rate"] == 48000 for s in eigene_sections(events))
    assert m["eigene_identical"] and m["gegenueber_identical"]


def test_aec_output_failure_is_not_an_aec_failure(echo_driver: Path, tmp_path: Path) -> None:
    # a directory with the name of the first section makes its rename fail while the
    # DSP processes a large packet: an output failure, not a failure of the echo cancellation
    (tmp_path / "eigene-00000.wav").mkdir()
    result = subprocess.run([str(echo_driver), str(tmp_path), "ausgabe"], capture_output=True, timeout=120)
    assert result.returncode == 4, result.stderr.decode(errors="replace")
    errors = aec_errors(events_of(result.stdout))
    assert [e["code"] for e in errors] == ["ausgabe"]
    assert errors[0]["message"].startswith("eigene: IOException: ")  # the cause, not a follow-up error
    assert (tmp_path / "eigene-00000.wav.part").is_file()  # left for repair


def test_recording_loop_with_aec(silent_driver: Path, tmp_path: Path) -> None:
    # the real threads: the Eigene Spur waits for the Gegenueber-Spur's reference and drains at the stop
    proc = subprocess.Popen([str(silent_driver), str(tmp_path), "1", "aec"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(3.6)
        out, err = proc.communicate(b"stop\n", timeout=30)
    finally:
        proc.kill()
    assert proc.returncode == 0, err.decode(errors="replace")
    events = events_of(out)
    assert not aec_errors(events)
    assert events[0]["event"] == "gestartet" and events[0]["tracks"]["eigene"]["aec"] is True
    ended = events[-1]
    assert ended["event"] == "beendet" and ended["exit_code"] == 0
    assert set(ended["tracks"]["eigene"]["aec"]) == AEC_SUMMARY
    sections = eigene_sections(events)
    assert [s["start_seconds"] for s in sections] == [0.0, 1.5, 3.0]
    assert all(s["sample_rate"] == 16000 and set(s["aec"]) == AEC_SECTION for s in sections)
    assert abs(sum(s["frames"] for s in sections) - ended["wall_seconds"] * 16000) <= 1
    assert not list(tmp_path.glob("*.part"))
