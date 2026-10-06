"""Besprechung im Client: mocked capture helper (JSON events) against the real engine app.

No device is opened: the helper is a fake process (or a small Python script
for the real-pipe test) that writes short silent WAV files and prints the
events of `VoxaCapture.exe record`.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import httpx
import pytest

from voxa_client.audio import AudioApp, InputDevice, helper_devices
from voxa_client.engine import EngineClient, EngineError, EngineRejected, EngineUnavailable
from voxa_client.meeting import (
    FINISHING,
    IDLE,
    RECORDING,
    CounterpartSource,
    Journal,
    MeetingApp,
    MeetingController,
    MeetingRequest,
    collect_leftovers,
    device_change_text,
    error_text,
    find_meeting_apps,
    helper_arguments,
    main_process,
    recover_meetings,
    start_failure,
    started_devices,
)
from voxa_client.meeting_dialog import (
    CONSENT_TEXT,
    SAME_AS_DICTATION,
    TITLE_MAX_LENGTH,
    counterpart_line,
    counterpart_options,
    default_counterpart,
    meeting_title,
    microphone_line,
    microphone_options,
    start_allowed,
)
from voxa_client.meeting_overlay import MeetingScreens, devices_text, mix, upload_text
from voxa_client.settings import ClientSettings, DeviceChoice, load_settings, save_settings
from voxa_client.tray import MenuEntry

RATE = 16000
TEAMS = CounterpartSource("app", pid=4711, label="Teams")
REQUEST = MeetingRequest(DeviceChoice("{mic}", "Headset"), TEAMS, consent=True)


def write_wav(path: Path, seconds: float = 0.1, rate: int = RATE) -> Path:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00\x00" * int(rate * seconds))
    return path


def gestartet(out_dir: Path) -> dict:
    return {
        "event": "gestartet", "t0_qpc": 1.0, "out_dir": str(out_dir), "section_seconds": 60.0,
        "first_index": 0, "leftover_parts": [],
        "tracks": {
            "eigene": {"source": "device", "device_id": "{mic}", "name": "Headset (Jabra)",
                       "follows_default": False, "sample_rate": RATE, "channels": 1},
            "gegenueber": {"source": "app", "pid": 4711, "process_name": "ms-teams",
                           "sample_rate": 48000, "channels": 2},
        },
    }


def beendet(exit_code: int = 0) -> dict:
    return {"event": "beendet", "wall_seconds": 1.0, "exit_code": exit_code, "tracks": {}}


# -- fake helper process -----------------------------------------------------------


class FakeStdin:
    def __init__(self, process: FakeProcess) -> None:
        self._process = process
        self.closed = False

    def write(self, text: str) -> None:
        if self.closed:
            raise ValueError("closed")
        self._process.commands.append(text)
        if text.strip() == "stop":
            self._process.on_stop()

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True
        self._process.on_stop()


class FakeProcess:
    """Events go out line by line; `stop` on stdin runs `after_stop`, then EOF."""

    def __init__(self, out_dir: Path, exit_code: int = 0) -> None:
        self.out_dir = out_dir
        self.exit_code = exit_code
        self.commands: list[str] = []
        self.after_stop: list = [lambda: [beendet(exit_code)]]
        self._lines: queue.Queue = queue.Queue()
        self.stdin = FakeStdin(self)
        self.stdout = iter(self._lines.get, None)
        self._ended = False
        self.hangs = False  # ignore `stop` (a helper whose Spur does not end)
        self.killed = False

    def emit(self, event: dict) -> None:
        self._lines.put(json.dumps(event, ensure_ascii=False) + "\n")

    def section(self, track: str, index: int, start: float, seconds: float = 0.1) -> dict:
        path = write_wav(self.out_dir / f"{track}-{index:05d}.wav", seconds)
        event = {"event": "abschnitt", "track": track, "index": index, "file": str(path),
                 "start_seconds": start, "duration_seconds": seconds, "sample_rate": RATE,
                 "frames": int(RATE * seconds)}
        self.emit(event)
        return event

    def on_stop(self) -> None:
        if self._ended or self.hangs:
            return
        self._ended = True
        for produce in self.after_stop:
            for event in produce():
                self.emit(event)
        self._lines.put(None)

    def end(self) -> None:
        """Helper dies without `beendet`."""
        self._ended = True
        self._lines.put(None)

    def kill(self) -> None:
        self.killed = True
        self.exit_code = 1
        self.end()

    def wait(self, timeout: float | None = None) -> int:
        return self.exit_code


class Starter:
    def __init__(self, exit_code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.process: FakeProcess | None = None
        self.exit_code = exit_code
        self.ready = threading.Event()

    def __call__(self, args: list[str]) -> FakeProcess:
        self.calls.append(args)
        out_dir = Path(args[args.index("--out") + 1])
        self.process = FakeProcess(out_dir, self.exit_code)
        self.ready.set()
        return self.process


class View:
    """Records every MeetingView call."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.done = threading.Event()
        self.failed = threading.Event()
        self.offline = threading.Event()

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, *args))
            if name == "finished":
                self.done.set()
            if name == "start_failed":
                self.failed.set()
            if name == "upload" and args[1]:
                self.offline.set()
        return record

    def named(self, name: str) -> list[tuple]:
        return [call[1:] for call in self.calls if call[0] == name]


def wait_until(condition, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timeout")
        time.sleep(0.01)


# -- fake engine: the real engine app behind a switchable transport -------------------


class Switchable(httpx.BaseTransport):
    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner
        self.down = False
        self.lose_next_put_response = False
        self.delivered: list[tuple[str, str]] = []  # (method, path) that reached the engine

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        response = self.inner.handle_request(request)
        self.delivered.append((request.method, request.url.path))
        if self.lose_next_put_response and request.method == "PUT":
            self.lose_next_put_response = False
            raise httpx.ReadError("connection reset", request=request)
        return response


@pytest.fixture
def engine(tmp_path):
    engine_dir = str(Path(__file__).resolve().parents[2] / "engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    from fastapi.testclient import TestClient
    from voxa_engine.app import create_app
    from voxa_engine.config import EngineConfig
    from voxa_engine.transcriber import FakeTranscriber

    config = EngineConfig(database_path=tmp_path / "engine.sqlite3", work_dir=tmp_path / "engine-work")
    with TestClient(create_app(config, FakeTranscriber())) as test_client:
        transport = Switchable(test_client._transport)
        client = EngineClient("http://127.0.0.1", transport=transport)
        client.transport = transport
        yield client
        client.close()


def controller_for(engine, tmp_path, starter, view, **options) -> MeetingController:
    return MeetingController(
        engine=lambda: engine, view=view, start_process=starter,
        root=lambda: tmp_path / "besprechungen", backoff=lambda attempt: 0.02,
        repair=options.pop("repair", lambda files: set()), **options,
    )


def start_recording(controller, starter, view) -> FakeProcess:
    assert controller.start(REQUEST)
    assert starter.ready.wait(5)
    process = starter.process
    process.emit(gestartet(process.out_dir))
    wait_until(lambda: view.named("started"))
    return process


def puts(transport) -> list[str]:
    return [path.split("/spuren/")[1] for method, path in transport.delivered if method == "PUT"]


# -- consent and start ------------------------------------------------------------------


def test_no_start_without_consent(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    refused = MeetingRequest(REQUEST.microphone, TEAMS, consent=False)
    assert controller.start(refused) is False
    time.sleep(0.05)
    assert starter.calls == [] and engine.transport.delivered == []
    assert controller.state == IDLE and not (tmp_path / "besprechungen").exists()
    assert not start_allowed(False, True, False) and start_allowed(True, True, False)
    assert not start_allowed(True, False, False) and not start_allowed(True, True, True)


def test_helper_arguments_follow_the_interface(tmp_path):
    assert helper_arguments(tmp_path, REQUEST) == [
        "record", "--out", str(tmp_path), "--mic", "{mic}", "--gegenueber", "app", "--pid", "4711"]
    device = MeetingRequest(DeviceChoice(), CounterpartSource("device"), True)
    assert helper_arguments(tmp_path, device, 30) == [
        "record", "--out", str(tmp_path), "--mic", "default", "--gegenueber", "device",
        "--device", "default", "--section-seconds", "30"]
    named = CounterpartSource("device", device=DeviceChoice("{out}", "Realtek"))
    assert helper_arguments(tmp_path, MeetingRequest(DeviceChoice(None, "Nur Name"), named, True))[3:] == [
        "--mic", "default", "--gegenueber", "device", "--device", "{out}"]
    with pytest.raises(ValueError):
        helper_arguments(tmp_path, MeetingRequest(DeviceChoice(), CounterpartSource("app"), True))


def test_record_upload_delete_then_beenden_and_empty_work_dir_removed(engine, tmp_path):
    starter, view = Starter(), View()
    states = []
    controller = controller_for(engine, tmp_path, starter, view,
                                on_state=lambda: states.append(controller.state))
    process = start_recording(controller, starter, view)
    assert controller.state == RECORDING
    assert view.named("started")[0][0] == {"eigene": "Headset (Jabra)", "gegenueber": "Teams"}
    work_dir = process.out_dir
    assert work_dir.parent == tmp_path / "besprechungen"
    meeting_id = work_dir.name

    first = [process.section("eigene", 0, 0.0), process.section("gegenueber", 0, 0.0)]
    wait_until(lambda: not any(Path(event["file"]).exists() for event in first))
    assert puts(engine.transport) == ["eigene/abschnitte/0", "gegenueber/abschnitte/0"]
    process.after_stop.insert(0, lambda: [process.section("eigene", 1, 0.1),
                                           process.section("gegenueber", 1, 0.1)])

    controller.stop()
    assert view.done.wait(5)
    assert process.commands == ["stop\n"]
    paths = [path for _method, path in engine.transport.delivered]
    assert paths[-1] == f"/api/besprechungen/{meeting_id}/beenden"
    assert len(puts(engine.transport)) == 4  # beenden came after all Abschnitte
    assert not work_dir.exists()
    assert view.named("finished")[-1][0] is True
    snapshot = engine.besprechung_abrufen(meeting_id)
    assert snapshot["abschnitte_eingegangen"] == 4
    assert snapshot["status"] in ("wird_transkribiert", "fertig")
    assert states[0] == "starting" and RECORDING in states and FINISHING in states
    assert controller.state == IDLE


def test_engine_away_buffers_and_delivers_later_in_order(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    engine.transport.down = True
    events = [process.section("eigene", 0, 0.0), process.section("gegenueber", 0, 0.0),
              process.section("eigene", 1, 0.1)]
    assert view.offline.wait(5)
    # `offline` may come before the reader handled all three Abschnitte: wait until it
    # handled an event sent after them (no polling of the journal, which it rewrites).
    process.emit({"event": "pegel", "eigene": {"rms": 0.0}, "gegenueber": {"rms": 0.0}})
    wait_until(lambda: view.named("levels"))
    assert all(Path(event["file"]).exists() for event in events)  # kept locally
    assert controller.state == RECORDING  # the recording goes on
    journal = json.loads((process.out_dir / "besprechung.json").read_text(encoding="utf-8"))
    assert set(journal["sections"]) == {"eigene-00000.wav", "gegenueber-00000.wav", "eigene-00001.wav"}

    engine.transport.down = False
    wait_until(lambda: not any(Path(event["file"]).exists() for event in events))
    assert puts(engine.transport) == ["eigene/abschnitte/0", "gegenueber/abschnitte/0", "eigene/abschnitte/1"]
    controller.stop()
    assert view.done.wait(5)
    assert not process.out_dir.exists()


def test_engine_away_at_stop_delivers_rest_before_beenden(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    engine.transport.down = True
    process.after_stop.insert(0, lambda: [process.section("eigene", 0, 0.0)])
    controller.stop()
    assert view.offline.wait(5)
    wait_until(lambda: controller.state == FINISHING)
    time.sleep(0.1)
    assert not view.done.is_set()
    engine.transport.down = False
    assert view.done.wait(5)
    methods = [method for method, _path in engine.transport.delivered]
    assert methods[-2:] == ["PUT", "POST"] and not process.out_dir.exists()


def test_new_engine_url_meanwhile_keeps_the_meeting_on_its_engine(engine, tmp_path):
    class Elsewhere(SpyEngine):
        base_url = "http://elsewhere:8000"

    starter, view, elsewhere = Starter(), View(), Elsewhere()
    current = [engine]
    controller = MeetingController(
        engine=lambda: current[0], view=view, start_process=starter,
        root=lambda: tmp_path / "besprechungen", backoff=lambda attempt: 0.02,
        repair=lambda files: set(),
    )
    process = start_recording(controller, starter, view)
    journal = json.loads((process.out_dir / "besprechung.json").read_text(encoding="utf-8"))
    assert journal["engine_url"] == engine.base_url
    first = process.section("eigene", 0, 0.0)
    wait_until(lambda: not Path(first["file"]).exists())

    current[0] = elsewhere  # the user saves a new engine URL in the settings
    assert controller.uses(engine) and not controller.uses(elsewhere)
    later = process.section("gegenueber", 0, 0.0)
    wait_until(lambda: not Path(later["file"]).exists())
    process.after_stop.insert(0, lambda: [process.section("eigene", 1, 0.1)])
    controller.stop()
    assert view.done.wait(5)

    assert view.named("finished")[-1][0] is True
    assert puts(engine.transport) == ["eigene/abschnitte/0", "gegenueber/abschnitte/0", "eigene/abschnitte/1"]
    assert engine.transport.delivered[-1][1].endswith("/beenden")
    assert elsewhere.uploads == [] and elsewhere.ended == []
    assert not controller.uses(engine)


def test_resent_section_counts_as_success(engine, tmp_path):
    """The engine stored the Abschnitt but the answer got lost: the retry gets 200 (doppelt)."""
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    engine.transport.lose_next_put_response = True
    event = process.section("eigene", 0, 0.0)
    wait_until(lambda: not Path(event["file"]).exists())
    assert puts(engine.transport) == ["eigene/abschnitte/0", "eigene/abschnitte/0"]
    controller.stop()
    assert view.done.wait(5) and view.named("finished")[-1][0] is True
    meeting_id = process.out_dir.name
    assert engine.besprechung_abrufen(meeting_id)["abschnitte_eingegangen"] == 1


def test_rejected_by_engine_keeps_files_and_tells_the_user(engine, tmp_path):
    starter, view = Starter(), View()
    notes = []
    controller = controller_for(engine, tmp_path, starter, view, notify=notes.append)
    process = start_recording(controller, starter, view)
    engine.besprechung_abbrechen(process.out_dir.name)  # e.g. discarded in the web UI
    event = process.section("eigene", 0, 0.0)
    wait_until(lambda: view.named("problem"))
    assert "nimmt die Besprechung nicht an" in view.named("problem")[0][0]
    assert Path(event["file"]).exists()
    controller.stop()
    assert view.done.wait(5)
    assert view.named("finished")[-1][0] is False and Path(event["file"]).exists()
    assert controller.state == IDLE and notes


# -- helper events -----------------------------------------------------------------------


def test_actual_devices_and_device_change_hint(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    process.emit({"event": "geraet_gewechselt", "track": "eigene", "reason": "geraet_fehlt",
                  "old_id": "{mic}", "old_name": None, "new_id": "{webcam}",
                  "new_name": "Mikrofon (C920)", "at_seconds": 0.0, "gap_seconds": 0.0,
                  "sample_rate": RATE, "new_section": False})
    process.emit({"event": "pegel", "seconds": 0.1, "eigene": {"rms": 0.244, "peak": 0.5},
                  "gegenueber": {"rms": 0.0, "peak": 0.0}})
    wait_until(lambda: view.named("levels"))
    track, name, text = view.named("device_changed")[0]
    assert (track, name) == ("eigene", "Mikrofon (C920)")
    assert text == "Ich: gewähltes Gerät fehlt, nutze Windows-Standard „Mikrofon (C920)“"
    assert view.named("levels")[0] == (1.0, 0.0)
    controller.stop()
    assert view.done.wait(5)


def test_device_change_texts():
    removed = {"track": "gegenueber", "reason": "geraet_entfernt", "old_name": "Headset (Jabra)",
               "new_name": "Lautsprecher (Realtek)"}
    assert device_change_text(removed) == "Gegenüber: „Headset (Jabra)“ getrennt, jetzt „Lautsprecher (Realtek)“"
    assert device_change_text({**removed, "reason": "standard_geaendert"}).startswith(
        "Gegenüber: Windows-Standard gewechselt")
    assert error_text({"code": "befehl", "fatal": False}) is None
    assert error_text({"code": "spur", "fatal": False, "track": "gegenueber"}).startswith("Gegenüber-Spur ist still")
    assert error_text({"code": "geraet", "fatal": False, "track": "eigene"}) == (
        "Eigene Spur: kein Gerät, die Spur bleibt still")


def test_track_error_is_shown_and_recording_goes_on(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    process.emit({"event": "fehler", "code": "spur", "message": "gegenueber: failed", "fatal": False,
                  "track": "gegenueber", "hresult": "0x88890004"})
    wait_until(lambda: view.named("problem"))
    assert view.named("problem")[0][0] == "Gegenüber-Spur ist still: Aufnahme dieser Spur abgebrochen"
    assert controller.state == RECORDING
    # The Eigene Spur records on; a Besprechung without any Abschnitt is refused by `beenden`.
    process.after_stop.insert(0, lambda: [process.section("eigene", 0, 0.0)])
    controller.stop()
    assert view.done.wait(5)
    assert "Gegenüber-Spur ist still" in view.named("finished")[-1][1]


def test_write_error_exit_4_repairs_and_delivers_the_part_file(engine, tmp_path):
    starter, view = Starter(exit_code=4), View()
    repaired = []

    def repair(files):
        repaired.extend(files)
        time.sleep(0.2)  # a `beenden` sent before the leftovers were queued would win this race
        return set(files)

    controller = controller_for(engine, tmp_path, starter, view, repair=repair)
    process = start_recording(controller, starter, view)
    process.section("eigene", 0, 0.0, seconds=0.5)
    write_wav(process.out_dir / "eigene-00001.wav.part", 0.2)
    process.emit({"event": "fehler", "code": "ausgabe", "message": "disk full", "fatal": True,
                  "track": "gegenueber"})
    process.emit(beendet(4))
    process.end()
    assert view.done.wait(5)
    assert view.named("problem")[0][0] == "Schreibfehler, Aufnahme beendet (Platte voll?)"
    assert [path.name for path in repaired] == ["eigene-00001.wav.part"]
    assert puts(engine.transport) == ["eigene/abschnitte/0", "eigene/abschnitte/1"]
    assert not process.out_dir.exists()


def test_hanging_helper_is_killed_after_stop_and_its_part_delivered(engine, tmp_path):
    starter, view, notes = Starter(), View(), []
    controller = controller_for(engine, tmp_path, starter, view, notify=notes.append,
                                repair=lambda files: set(files), stop_timeout=0.1)
    process = start_recording(controller, starter, view)
    process.hangs = True
    process.section("eigene", 0, 0.0, seconds=0.5)
    write_wav(process.out_dir / "eigene-00001.wav.part", 0.2)
    controller.stop()
    assert view.done.wait(5)
    assert process.commands == ["stop\n"] and process.killed
    message = "Aufnahme-Helfer reagierte nicht und wurde beendet"
    assert view.named("problem")[-1][0] == message and message in notes
    assert puts(engine.transport) == ["eigene/abschnitte/0", "eigene/abschnitte/1"]
    assert view.named("finished")[-1][0] is True and not process.out_dir.exists()


def test_exit_code_without_fehler_is_reported_and_part_delivered(engine, tmp_path):
    starter, view, notes = Starter(exit_code=1), View(), []
    controller = controller_for(engine, tmp_path, starter, view, notify=notes.append,
                                repair=lambda files: set(files))
    process = start_recording(controller, starter, view)
    write_wav(process.out_dir / "gegenueber-00000.wav.part", 0.2)
    process.end()  # exit 1, no `fehler`, no `beendet`
    assert view.done.wait(5)
    message = "Aufnahme-Helfer mit Fehler beendet (Code 1)"
    assert view.named("problem")[-1][0] == message and message in notes
    assert message in view.named("finished")[-1][1]
    assert puts(engine.transport) == ["gegenueber/abschnitte/0"] and not process.out_dir.exists()


def test_exit_code_after_a_fatal_fehler_is_not_reported_twice(engine, tmp_path):
    starter, view = Starter(exit_code=4), View()
    controller = controller_for(engine, tmp_path, starter, view)
    process = start_recording(controller, starter, view)
    process.emit({"event": "fehler", "code": "ausgabe", "message": "disk full", "fatal": True,
                  "track": "eigene"})
    process.emit(beendet(4))
    process.end()
    assert view.done.wait(5)
    assert [call[0] for call in view.named("problem")] == ["Schreibfehler, Aufnahme beendet (Platte voll?)"]


def test_client_quit_stops_helper_and_waits_for_its_last_sections(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view, stop_timeout=5)
    process = start_recording(controller, starter, view)

    def last_section():
        time.sleep(0.2)  # the helper needs a moment to close its Abschnitte
        return [process.section("eigene", 0, 0.0)]

    process.after_stop.insert(0, last_section)
    controller.shutdown()
    assert process.commands == ["stop\n"]
    journal = json.loads((process.out_dir / "besprechung.json").read_text(encoding="utf-8"))
    assert "eigene-00000.wav" in journal["sections"]  # known to the recovery at the next start
    assert (process.out_dir / "eigene-00000.wav").exists()
    assert not view.done.is_set()


def test_client_quit_kills_a_hanging_helper_after_the_timeout(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view, stop_timeout=0.1)
    process = start_recording(controller, starter, view)
    process.hangs = True
    started = time.monotonic()
    controller.shutdown()
    assert process.killed and time.monotonic() - started < 3


def test_fatal_error_before_start_reports_in_dialog_and_discards(engine, tmp_path):
    starter, view = Starter(exit_code=3), View()
    controller = controller_for(engine, tmp_path, starter, view)
    assert controller.start(REQUEST)
    assert starter.ready.wait(5)
    process = starter.process
    process.emit({"event": "fehler", "code": "geraet", "message": "no running process with pid 4711",
                  "fatal": True, "track": "gegenueber"})
    process.end()
    assert view.failed.wait(5)
    assert view.named("start_failed")[0][0] == "Gegenüber-Quelle lässt sich nicht öffnen"
    assert not process.out_dir.exists()
    assert controller.state == IDLE
    # No audio: the Besprechung is deleted, no „Abgebrochen“ entry stays in the list.
    meeting_id = process.out_dir.name
    assert ("DELETE", f"/api/besprechungen/{meeting_id}") in engine.transport.delivered
    with pytest.raises(EngineRejected) as missing:
        engine.besprechung_abrufen(meeting_id)
    assert missing.value.status == 404


def test_helper_not_startable_deletes_the_besprechung(engine, tmp_path):
    view = View()

    def broken(args):
        raise OSError("access denied")

    controller = controller_for(engine, tmp_path, broken, view)
    assert controller.start(REQUEST)
    assert view.failed.wait(5)
    assert view.named("start_failed")[0][0] == "Aufnahme-Helfer nicht startbar: access denied"
    created = [path for method, path in engine.transport.delivered if method == "POST"]
    assert created == ["/api/besprechungen"]
    deleted = [path for method, path in engine.transport.delivered if method == "DELETE"]
    assert len(deleted) == 1
    assert engine._client.get("/api/besprechungen").json() == {"besprechungen": []}
    assert controller.state == IDLE and list((tmp_path / "besprechungen").iterdir()) == []


def test_failed_start_after_an_abschnitt_only_discards(engine, tmp_path):
    """Audio already reported: abbrechen as before, the Besprechung is not deleted."""
    starter, view = Starter(exit_code=3), View()
    controller = controller_for(engine, tmp_path, starter, view)
    assert controller.start(REQUEST)
    assert starter.ready.wait(5)
    process = starter.process
    process.section("eigene", 0, 0.0)
    process.emit({"event": "fehler", "code": "geraet", "message": "no running process with pid 4711",
                  "fatal": True, "track": "gegenueber"})
    process.end()
    assert view.failed.wait(5)
    meeting_id = process.out_dir.name
    assert not any(method == "DELETE" for method, _path in engine.transport.delivered)
    assert engine.besprechung_abrufen(meeting_id)["status"] == "abgebrochen"


def test_title_from_the_dialog_reaches_the_engine(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    request = MeetingRequest(REQUEST.microphone, TEAMS, consent=True, titel="Jour fixe")
    assert controller.start(request)
    assert starter.ready.wait(5)
    assert engine.besprechung_abrufen(starter.process.out_dir.name)["titel"] == "Jour fixe"
    starter.process.end()
    assert view.failed.wait(5)


def test_meeting_title_is_trimmed_limited_or_none():
    assert meeting_title("  Jour fixe  ") == "Jour fixe"
    assert meeting_title("   ") is None and meeting_title("") is None
    assert meeting_title("x" * 250) == "x" * TITLE_MAX_LENGTH
    assert REQUEST.titel is None  # default: the engine's standard title


def test_engine_away_at_start_is_reported_and_starts_nothing(engine, tmp_path):
    starter, view = Starter(), View()
    controller = controller_for(engine, tmp_path, starter, view)
    engine.transport.down = True
    assert controller.start(REQUEST)
    assert view.failed.wait(5)
    assert view.named("start_failed")[0][0] == "Engine nicht erreichbar. Engine starten und erneut versuchen."
    assert starter.calls == [] and controller.state == IDLE


def test_start_failure_names_the_cause_once_and_what_to_do():
    assert start_failure(EngineUnavailable("Engine antwortet nicht")) == (
        "Engine antwortet nicht. Engine prüfen und erneut versuchen."
    )
    assert start_failure(EngineRejected(404, "Not Found")) == (
        "Engine lehnt ab: Not Found. Engine-URL in den Einstellungen prüfen."
    )
    assert start_failure(EngineError("Unerwartete Antwort der Engine")) == (
        "Unerwartete Antwort der Engine. Engine-URL in den Einstellungen prüfen."
    )


def test_start_failure_without_dialog_goes_to_the_tray_without_a_double_prefix():
    notes: list[str] = []
    screens = MeetingScreens(lambda show: show(), lambda: None, lambda: None, notify=notes.append)
    screens.start_failed(start_failure(EngineUnavailable("Engine nicht erreichbar")))
    assert notes == [
        "Besprechung nicht gestartet: Engine nicht erreichbar. Engine starten und erneut versuchen."
    ]
    assert notes[0].count("Engine nicht erreichbar") == 1


def test_consent_text():
    assert CONSENT_TEXT == "Alle Teilnehmenden sind mit der Aufnahme einverstanden."


def test_real_pipes_stdin_stays_open_until_stop(engine, tmp_path):
    """A Python stand-in for VoxaCapture.exe: records until `stop` arrives on stdin."""
    script = tmp_path / "fake_capture.py"
    script.write_text(
        "import json, sys, wave\n"
        "out = sys.argv[sys.argv.index('--out') + 1]\n"
        "def say(**event):\n"
        "    print(json.dumps(event), flush=True)\n"
        "say(event='gestartet', out_dir=out, tracks={'eigene': {'source': 'device', 'name': 'Mic'},\n"
        "    'gegenueber': {'source': 'device', 'name': 'Realtek'}})\n"
        "line = sys.stdin.readline()\n"
        "path = out + '\\\\eigene-00000.wav'\n"
        "with wave.open(path, 'wb') as w:\n"
        "    w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\\0\\0' * 1600)\n"
        "say(event='abschnitt', track='eigene', index=0, file=path, start_seconds=0.0,\n"
        "    duration_seconds=0.1, stop_line=line.strip())\n"
        "say(event='beendet', exit_code=0, tracks={})\n",
        encoding="utf-8",
    )

    def start(args):
        return subprocess.Popen([sys.executable, str(script), *args], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)

    view = View()
    controller = controller_for(engine, tmp_path, start, view)
    assert controller.start(REQUEST)
    wait_until(lambda: view.named("started"), timeout=15)
    time.sleep(0.3)
    assert controller.state == RECORDING  # an open stdin keeps the helper recording
    assert view.named("started")[0][0] == {"eigene": "Mic", "gegenueber": "Realtek"}
    controller.stop()
    assert view.done.wait(15)
    assert puts(engine.transport) == ["eigene/abschnitte/0"]
    assert list((tmp_path / "besprechungen").iterdir()) == []


# -- recovery after a crash -----------------------------------------------------------------


class SpyEngine:
    def __init__(self, status="laeuft") -> None:
        self.status = status
        self.uploads: list[tuple] = []
        self.ended: list[str] = []
        self.down_for = 0

    def besprechung_abrufen(self, meeting_id):
        if self.down_for:
            self.down_for -= 1
            raise EngineUnavailable("Engine nicht erreichbar")
        if self.status is None:
            raise EngineRejected(404, "Besprechung nicht gefunden.")
        return {"id": meeting_id, "status": self.status}

    def abschnitt_hochladen(self, meeting_id, track, index, file, start_seconds):
        self.uploads.append((track, index, round(start_seconds, 3)))
        return True

    def besprechung_beenden(self, meeting_id):
        self.ended.append(meeting_id)


def crashed_meeting(root: Path) -> Path:
    """Journal knows eigene-0 (pending) and the end of eigene-0 / gegenueber-0 (delivered)."""
    directory = root / "abc123"
    directory.mkdir(parents=True)
    journal = Journal.create(directory, "abc123", "http://engine")
    from voxa_client.meeting import Section
    journal.record(Section("eigene", 0, write_wav(directory / "eigene-00000.wav", 0.5), 0.0), 0.5)
    delivered = Section("gegenueber", 0, directory / "gegenueber-00000.wav", 0.0)
    journal.record(delivered, 0.5)
    journal.confirm(delivered)
    write_wav(directory / "gegenueber-00001.wav", 0.25)  # finished after the client died
    part = write_wav(directory / "eigene-00001.wav.part", 0.25)  # helper killed too
    os.utime(part, (time.time() - 60, time.time() - 60))  # the crash was a while ago
    return directory


def test_recovery_delivers_leftovers_when_meeting_still_runs(tmp_path):
    directory = crashed_meeting(tmp_path)
    spy, notes = SpyEngine(), []
    spy.down_for = 2  # the engine starts after the client
    recover_meetings(root=tmp_path, engine_for=lambda url: spy, notify=notes.append,
                     repair=lambda files: set(files), backoff=lambda attempt: 0.0)
    assert sorted(spy.uploads) == [("eigene", 0, 0.0), ("eigene", 1, 0.5), ("gegenueber", 1, 0.5)]
    assert spy.ended == ["abc123"] and not directory.exists()
    assert notes[0] == "Nicht gelieferte Besprechung gefunden, warte auf die Engine."
    assert notes[-1].startswith("Abgebrochene Besprechung nachgeliefert")


def test_recovery_waits_until_a_young_part_file_is_settled(tmp_path):
    directory = crashed_meeting(tmp_path)
    part = directory / "eigene-00001.wav.part"
    now = [1_000_000.0]
    os.utime(part, (now[0] - 3, now[0] - 3))  # the helper of the crashed client may still write it
    spy, events = SpyEngine(), []

    def sleep(seconds):
        events.append(("sleep", round(seconds, 3)))
        if len(events) == 1:
            os.utime(part, (now[0] + seconds, now[0] + seconds))  # it wrote once more
        now[0] += seconds

    def repair(files):
        events.append(("repair", [path.name for path in files]))
        return set(files)

    recover_meetings(root=tmp_path, engine_for=lambda url: spy, notify=lambda text: None,
                     repair=repair, backoff=lambda attempt: 0.0, sleep=sleep, clock=lambda: now[0])
    assert events == [("sleep", 7.0), ("sleep", 10.0), ("repair", ["eigene-00001.wav.part"])]
    assert ("eigene", 1, 0.5) in spy.uploads and spy.ended == ["abc123"]


def test_recovery_does_not_wait_for_an_old_part_file(tmp_path):
    crashed_meeting(tmp_path)  # its .part is a minute old
    spy, sleeps = SpyEngine(), []
    recover_meetings(root=tmp_path, engine_for=lambda url: spy, notify=lambda text: None,
                     repair=lambda files: set(files), backoff=lambda attempt: 0.0, sleep=sleeps.append)
    assert sleeps == [] and spy.ended == ["abc123"]


@pytest.mark.parametrize("status", ["fertig", None])
def test_recovery_never_deletes_audio_of_a_meeting_that_does_not_run(tmp_path, status):
    directory = crashed_meeting(tmp_path)
    spy, notes = SpyEngine(status), []
    recover_meetings(root=tmp_path, engine_for=lambda url: spy, notify=notes.append,
                     repair=lambda files: set(files), backoff=lambda attempt: 0.0)
    assert spy.uploads == [] and spy.ended == []
    assert (directory / "eigene-00000.wav").exists() and (directory / "eigene-00001.wav.part").exists()
    assert str(directory) in notes[-1]


def test_recovery_removes_empty_leftover_directories(tmp_path):
    (tmp_path / "empty").mkdir()
    done = tmp_path / "done"
    done.mkdir()
    Journal.create(done, "done", "http://engine")
    notes = []
    recover_meetings(root=tmp_path, engine_for=lambda url: SpyEngine("wird_transkribiert"),
                     notify=notes.append, backoff=lambda attempt: 0.0)
    assert list(tmp_path.iterdir()) == [] and notes == []


def test_unreadable_section_is_skipped_but_never_deleted(tmp_path):
    from voxa_client.meeting import Section, Uploader

    class Locked(SpyEngine):
        def abschnitt_hochladen(self, meeting_id, track, index, file, start_seconds):
            if index == 0:
                raise PermissionError("locked by another process")
            return super().abschnitt_hochladen(meeting_id, track, index, file, start_seconds)

    journal = Journal.create(tmp_path, "m", "")
    locked = Section("eigene", 0, write_wav(tmp_path / "eigene-00000.wav"), 0.0)
    fine = Section("eigene", 1, write_wav(tmp_path / "eigene-00001.wav"), 0.1)
    spy, results = Locked(), []
    uploader = Uploader(lambda: spy, journal, on_done=results.append, backoff=lambda attempt: 0.0)
    for section in (locked, fine):
        journal.record(section, 0.1)
        uploader.add(section)
    uploader.finish()
    uploader.join(5)
    assert results[0].ok and "nicht mehr lesbar" in results[0].message
    assert spy.uploads == [("eigene", 1, 0.1)] and spy.ended == ["m"]
    assert locked.file.exists() and journal.known(locked.file.name)
    assert not fine.file.exists()


def test_leftovers_continue_where_the_last_section_ended(tmp_path):
    directory = tmp_path / "m"
    directory.mkdir()
    journal = Journal.create(directory, "m", "")
    write_wav(directory / "eigene-00000.wav", 0.5)
    write_wav(directory / "eigene-00001.wav", 0.25)
    write_wav(directory / "eigene-00002.wav", 0.0)  # no audio: dropped
    sections = collect_leftovers(directory, journal, lambda files: set())
    assert [(s.index, s.start_seconds) for s in sections] == [(0, 0.0), (1, 0.5)]
    assert not (directory / "eigene-00002.wav").exists()
    assert journal.next_for("eigene") == (3, 0.75)


# -- Gegenüber-Quelle and dialog ------------------------------------------------------------

PROCESSES = [
    (4, 0, "System"), (13408, 6180, "explorer.exe"),
    (24508, 13408, "ms-teams.exe"), (26884, 24508, "ms-teams.exe"),
    (25380, 24508, "msedgewebview2.exe"), (25390, 25380, "msedgewebview2.exe"),
    (900, 13408, "chrome.exe"), (901, 900, "chrome.exe"), (777, 13408, "spotify.exe"),
]


def test_teams_main_pid_from_webview_audio_session():
    assert main_process(25390, PROCESSES)[0] == 24508
    assert main_process(26884, PROCESSES)[0] == 24508
    assert main_process(901, PROCESSES)[0] == 900  # browser main process
    assert main_process(12345, PROCESSES) is None


def test_meeting_apps_list_teams_first_with_main_pid():
    apps = find_meeting_apps(PROCESSES, [AudioApp(25390, "msedgewebview2", True), AudioApp(901, "chrome", True)])
    assert apps == [MeetingApp(24508, "Teams", "ms-teams.exe"), MeetingApp(900, "chrome", "chrome.exe")]
    assert find_meeting_apps([(1, 0, "zoom.exe")]) == [MeetingApp(1, "Zoom", "zoom.exe")]


OUTPUTS = [InputDevice("{monitor}", "PL3070WQ", True), InputDevice("{realtek}", "Lautsprecher (Realtek)")]


def test_counterpart_defaults_to_teams_only_when_it_runs():
    teams = [MeetingApp(24508, "Teams", "ms-teams.exe")]
    options = counterpart_options(teams, OUTPUTS, DeviceChoice())
    assert [label for label, _ in options] == [
        "Besprechungs-App: Teams", "Wiedergabegerät: Windows-Standard",
        "Wiedergabegerät: PL3070WQ", "Wiedergabegerät: Lautsprecher (Realtek)"]
    assert options[default_counterpart(options, teams, DeviceChoice())][1].pid == 24508

    zoom = [MeetingApp(1, "Zoom", "zoom.exe")]
    options = counterpart_options(zoom, OUTPUTS, DeviceChoice())
    assert options[default_counterpart(options, zoom, DeviceChoice())][0] == "Wiedergabegerät: Windows-Standard"
    remembered = DeviceChoice("{realtek}", "Lautsprecher (Realtek)")
    options = counterpart_options([], OUTPUTS, remembered)
    assert options[default_counterpart(options, [], remembered)][0] == "Wiedergabegerät: Lautsprecher (Realtek)"


def test_dialog_names_the_devices_that_really_record():
    inputs = [InputDevice("{webcam}", "Mikrofon (C920)", True), InputDevice("{jabra}", "Headset (Jabra)")]
    options = microphone_options(inputs, None)
    assert options[0] == (SAME_AS_DICTATION, None) and options[1][0] == "Windows-Standard"
    resolved, line = microphone_line(None, DeviceChoice("{jabra}", "Headset (Jabra)"), inputs)
    assert resolved.choice.id == "{jabra}" and line == "wie Diktat-Mikrofon · aufgenommen wird: Headset (Jabra)"
    resolved, line = microphone_line(DeviceChoice(), DeviceChoice(), inputs)
    assert line == "aufgenommen wird: Mikrofon (C920)"
    gone = DeviceChoice("{usb}", "USB-Mikrofon")
    assert microphone_options(inputs, gone)[-1] == ("USB-Mikrofon (nicht verbunden)", gone)
    resolved, line = microphone_line(gone, DeviceChoice(), inputs)
    assert line == "„USB-Mikrofon“ fehlt, aufgenommen wird vom Windows-Standard „Mikrofon (C920)“"
    source, line = counterpart_line(CounterpartSource("device", device=DeviceChoice()), OUTPUTS)
    assert line == "aufgenommen wird: PL3070WQ" and source.device == DeviceChoice()
    assert counterpart_line(TEAMS, OUTPUTS)[1] == "nur der Ton von Teams, ohne andere Systemtöne"


def test_started_devices_name_the_app():
    assert started_devices(gestartet(Path("x"))) == {"eigene": "Headset (Jabra)", "gegenueber": "Teams"}


def test_overlay_texts():
    assert upload_text(0, False) == "Alle Abschnitte bei der Engine"
    assert upload_text(1, False) == "1 Abschnitt wird übertragen"
    assert upload_text(3, True) == "Engine nicht erreichbar, 3 Abschnitte lokal gepuffert"
    assert devices_text({"eigene": "Headset", "gegenueber": "Teams"}) == "Ich: Headset · Gegenüber: Teams"
    assert mix("#000000", "#FFFFFF", 0.5) == "#808080"


# -- engine client, settings, devices, tray ---------------------------------------------------


def test_engine_client_besprechung_calls():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.read()))
        if request.method == "POST" and request.url.path == "/api/besprechungen":
            return httpx.Response(201, json={"id": "abc", "status": "laeuft"})
        if request.url.path.endswith("/abschnitte/0"):
            return httpx.Response(202, json={})
        if request.url.path.endswith("/abschnitte/1"):
            return httpx.Response(200, json={"doppelt": True})
        if request.url.path.endswith("/abschnitte/2"):
            return httpx.Response(409, json={"detail": "Besprechung nimmt keine Abschnitte mehr an."})
        return httpx.Response(503, json={"detail": "x"})

    client = EngineClient("http://engine:8080", transport=httpx.MockTransport(handler))
    assert client.besprechung_anlegen() == "abc"
    assert json.loads(seen[0][2]) == {"spuren": ["eigene", "gegenueber"]}
    assert client.besprechung_url("abc") == "http://engine:8080/besprechungen/abc"


def test_engine_client_upload_status_mapping(tmp_path):
    def handler(request):
        path = request.url.path
        if path.endswith("/0"):
            assert b'name="start_seconds"' in request.read() and b"60.0" in request.read()
            return httpx.Response(202, json={})
        if path.endswith("/1"):
            return httpx.Response(200, json={})
        if path.endswith("/2"):
            return httpx.Response(409, json={"detail": "Besprechung nimmt keine Abschnitte mehr an."})
        return httpx.Response(503, text="down")

    client = EngineClient("http://engine", transport=httpx.MockTransport(handler))
    wav = write_wav(tmp_path / "eigene-00000.wav")
    assert client.abschnitt_hochladen("m", "eigene", 0, wav, 60.0) is True
    assert client.abschnitt_hochladen("m", "eigene", 1, wav, 60.0) is False
    with pytest.raises(EngineRejected, match="keine Abschnitte mehr") as rejected:
        client.abschnitt_hochladen("m", "eigene", 2, wav, 60.0)
    assert rejected.value.status == 409
    with pytest.raises(EngineUnavailable):
        client.abschnitt_hochladen("m", "eigene", 3, wav, 60.0)

    def refuse(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(EngineUnavailable, match="nicht erreichbar"):
        EngineClient("http://engine", transport=httpx.MockTransport(refuse)).besprechung_beenden("m")


@pytest.mark.parametrize("status", [301, 307])
def test_only_2xx_counts_as_success(tmp_path, status):
    def handler(request):
        return httpx.Response(status, headers={"location": "http://elsewhere/"})

    client = EngineClient("http://engine", transport=httpx.MockTransport(handler))
    wav = write_wav(tmp_path / "eigene-00000.wav")
    with pytest.raises(EngineRejected, match=f"HTTP {status}") as rejected:
        client.abschnitt_hochladen("m", "eigene", 0, wav, 0.0)
    assert rejected.value.status == status
    with pytest.raises(EngineRejected):
        client.besprechung_beenden("m")


def test_meeting_settings_round_trip(tmp_path):
    path = tmp_path / "client.json"
    settings, _ = load_settings(path)
    assert settings.meeting_microphone is None and settings.meeting_playback.is_default
    changed = settings.with_changes(meeting_microphone=DeviceChoice("{jabra}", "Headset"),
                                    meeting_playback=DeviceChoice("{realtek}", "Realtek"))
    save_settings(changed, path)
    assert load_settings(path) == (changed, None)
    path.write_text(json.dumps({"meeting_microphone": 5}), encoding="utf-8")
    loaded, hint = load_settings(path)
    assert loaded == ClientSettings() and "Besprechungs-Mikrofon" in hint


def test_helper_devices_parses_outputs_and_apps(tmp_path):
    helper = tmp_path / "VoxaCapture.exe"
    helper.write_bytes(b"")
    line = json.dumps({"event": "geraete", "inputs": [{"id": "{in}", "name": "Mic", "is_default": True}],
                       "outputs": [{"id": "{out}", "name": "PL3070WQ", "is_default": True}],
                       "apps": [{"pid": 4711, "name": "ms-teams", "active": True}]})

    def run(args, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(stdout=line + "\n", returncode=0)

    devices = helper_devices(run, helper)
    assert devices.inputs == [InputDevice("{in}", "Mic", True)]
    assert devices.outputs == [InputDevice("{out}", "PL3070WQ", True)]
    assert devices.apps == [AudioApp(4711, "ms-teams", True)]
    assert helper_devices(helper=tmp_path / "missing.exe") is None


def test_tray_entry_label_can_follow_the_state():
    state = {"running": False}
    entry = MenuEntry(lambda: "Besprechung beenden" if state["running"] else "Besprechung starten…",
                      lambda: None, enabled=lambda: True)
    assert entry.text() == "Besprechung starten…"
    state["running"] = True
    assert entry.text() == "Besprechung beenden"
    assert MenuEntry("Beenden", lambda: None).text() == "Beenden"


def test_app_menu_has_meeting_entry_before_quit(tmp_path):
    from voxa_client.app import ClientApp

    app = ClientApp(tmp_path / "client.json")
    labels = [entry.text() for entry in app.menu_entries()]
    assert labels[-2:] == ["Besprechung starten…", "Beenden"]


def test_recovery_waits_at_most_a_minute_for_a_part_file_then_skips(tmp_path, caplog):
    directory = crashed_meeting(tmp_path)
    part = directory / "eigene-00001.wav.part"
    now = [1_000_000.0]
    os.utime(part, (now[0] + 3600, now[0] + 3600))  # dated in the future: counts as young
    spy, sleeps = SpyEngine(), []

    def sleep(seconds):
        sleeps.append(seconds)
        assert len(sleeps) < 100 and sum(sleeps) < 600, "recovery waits forever"
        now[0] += seconds

    with caplog.at_level("WARNING", logger="voxa_client.meeting"):
        recover_meetings(root=tmp_path, engine_for=lambda url: spy, notify=lambda text: None,
                         repair=lambda files: set(files), backoff=lambda attempt: 0.0,
                         sleep=sleep, clock=lambda: now[0])
    assert sum(sleeps) == 60.0
    assert spy.uploads == [] and spy.ended == []  # skipped for this start
    assert part.exists() and (directory / "besprechung.json").exists()  # the next start tries again
    assert "nächster Start versucht es erneut" in caplog.text
