"""Client start: engine status in the tray, single instance, log file (no window, no hook)."""

from __future__ import annotations

import logging
import sys
import uuid

import httpx
import pytest

from voxa_client import app as app_module
from voxa_client.app import (
    ALREADY_RUNNING,
    ENGINE_AWAY_NOTE,
    TITLE_MODEL_MISSING,
    TITLE_REACHABLE,
    TITLE_UNREACHABLE,
    ClientApp,
    setup_logging,
)
from voxa_client.engine import EngineClient
from voxa_client.engine_status import CHECK_TIMEOUT_SECONDS, EngineStatus
from voxa_client.win32 import claim_single_instance


class Health:
    """Fake engine for /api/health; `up` switches it on and off."""

    def __init__(self, up=True):
        self.up = up
        self.calls: list[float | None] = []

    def __call__(self, request):
        self.calls.append(request.extensions.get("timeout", {}).get("read"))
        if not self.up:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json={"status": "ok"})

    def client(self, url="http://engine:8080"):
        return EngineClient(url, transport=httpx.MockTransport(self))


class Timers:
    def __init__(self):
        self.pending: list = []

    def __call__(self, delay, callback):
        self.pending.append((delay, callback))
        return self

    def cancel(self):
        self.pending.clear()

    def fire(self):
        (_delay, callback), = self.pending
        self.pending.clear()
        callback()


class FakeTray:
    def __init__(self):
        self.titles: list[str] = []
        self.notes: list[str] = []

    def set_title(self, title):
        self.titles.append(title)

    def notify(self, message):
        self.notes.append(message)


def status_with(health, timers, changes):
    engine = health.client()
    return EngineStatus(lambda: engine, lambda reachable, previous, *_: changes.append((reachable, previous)),
                        run=lambda job: job(), schedule=timers)


# -- engine status ---------------------------------------------------------------


def test_status_checks_at_start_and_every_minute_briefly():
    health, timers, changes = Health(), Timers(), []
    status = status_with(health, timers, changes)
    status.restart()
    assert status.reachable is True and changes == [(True, None)]
    assert health.calls == [CHECK_TIMEOUT_SECONDS] and CHECK_TIMEOUT_SECONDS <= 3
    assert timers.pending[0][0] == 60.0
    health.up = False
    timers.fire()
    assert status.reachable is False and changes[-1] == (False, True)
    timers.fire()
    assert len(changes) == 2  # no change, no second message


def test_new_engine_url_checks_again_and_drops_the_old_result():
    health, timers, changes = Health(up=False), Timers(), []
    status = status_with(health, timers, changes)
    status.restart()
    assert changes == [(False, None)]
    status.restart()  # new URL: forget, check again, report again
    assert changes == [(False, None), (False, None)]
    assert len(timers.pending) == 1  # the timer of the old round is gone


def test_a_check_still_running_for_the_old_url_does_not_overwrite_the_new_state():
    health, timers, changes, jobs = Health(up=False), Timers(), [], []
    engine = health.client()
    status = EngineStatus(lambda: engine, lambda reachable, previous, *_: changes.append((reachable, previous)),
                          run=jobs.append, schedule=timers)
    status.restart()
    status.restart()  # new engine URL while the first check still runs
    jobs[0]()  # the old check ends: the engine is away
    assert status.reachable is None and changes == [] and timers.pending == []
    health.up = True
    jobs[1]()
    assert status.reachable is True and changes == [(True, None)]


def test_tray_shows_the_engine_state_and_a_message_when_it_is_away():
    app = ClientApp.__new__(ClientApp)
    app.ui = type("Ui", (), {"call": staticmethod(lambda job: job())})()
    app.tray = FakeTray()
    app._engine_status_changed(True, None)
    assert app.tray.titles == [TITLE_REACHABLE] and app.tray.notes == []
    app._engine_status_changed(False, True)
    assert app.tray.titles[-1] == TITLE_UNREACHABLE == "VOXA – Engine nicht erreichbar"
    assert app.tray.notes == [ENGINE_AWAY_NOTE]
    app._engine_status_changed(False, None)  # at start or after a new engine URL
    assert app.tray.notes == [ENGINE_AWAY_NOTE, ENGINE_AWAY_NOTE]


def test_changed_engine_url_restarts_the_check(tmp_path):
    app = ClientApp(tmp_path / "client.json")
    app.engine = EngineClient(app.settings.engine_url)
    app.root = type("Root", (), {"after": staticmethod(lambda delay, job: None)})()
    restarts: list[str] = []
    app.engine_status = type("Status", (), {"restart": lambda self: restarts.append(app.engine.base_url)})()
    app.apply_settings(app.settings.with_changes(exclusions=("code.exe",)))
    assert restarts == []
    app.apply_settings(app.settings.with_changes(engine_url="http://127.0.0.1:9090"))
    assert restarts == ["http://127.0.0.1:9090"]  # checked against the new engine


def test_old_engine_stays_open_while_the_meeting_sends_to_it(tmp_path):
    app = ClientApp(tmp_path / "client.json")
    old = app.engine = EngineClient(app.settings.engine_url)
    jobs: list[tuple[int, object]] = []
    app.root = type("Root", (), {"after": staticmethod(lambda delay, job: jobs.append((delay, job)))})()
    app.engine_status = type("Status", (), {"restart": lambda self: None})()
    using = [old]
    app.meeting = type("Meeting", (), {"uses": lambda self, engine: engine in using})()

    app.apply_settings(app.settings.with_changes(engine_url="http://127.0.0.1:9090"))
    delay, job = jobs.pop()
    assert delay == 150_000
    job()
    assert not old._client.is_closed  # the Besprechung still delivers to the old URL
    delay, job = jobs.pop()
    assert delay == 60_000

    using.clear()  # the Besprechung is done
    job()
    assert old._client.is_closed and jobs == []
    assert not app.engine._client.is_closed
    app.engine.close()


def test_recovery_closes_the_engine_clients_it_created(tmp_path, monkeypatch):
    app = ClientApp(tmp_path / "client.json")
    app.engine = EngineClient(app.settings.engine_url)
    app.tray = type("Tray", (), {"notify": lambda self, text: None})()
    used: list[EngineClient] = []

    def recover(*, root, engine_for, notify):
        used.append(engine_for("http://127.0.0.1:9191"))  # journal of an older engine URL
        used.append(engine_for(app.engine.base_url))
        assert not used[0]._client.is_closed

    monkeypatch.setattr(app_module, "meetings_root", lambda: tmp_path / "besprechungen")
    monkeypatch.setattr(app_module, "recover_meetings", recover)
    app._recover_meetings()

    assert used[0] is not app.engine and used[0]._client.is_closed
    assert used[1] is app.engine and not app.engine._client.is_closed  # shared, stays open
    app.engine.close()


# -- single instance -------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 mutex")
def test_second_claim_of_the_mutex_finds_the_first_instance():
    name = f"Local\\VOXA-Test-{uuid.uuid4()}"
    assert claim_single_instance(name) is True
    assert claim_single_instance(name) is False
    assert claim_single_instance(f"Local\\VOXA-Test-{uuid.uuid4()}") is True


def test_second_start_says_so_and_ends(monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(app_module, "claim_single_instance", lambda name: False)
    monkeypatch.setattr(app_module, "show_message", shown.append)
    monkeypatch.setattr(app_module, "ClientApp", lambda: pytest.fail("second instance started"))
    assert app_module.main() == 0
    assert shown == [ALREADY_RUNNING] == ["VOXA läuft bereits (Symbol im Infobereich der Taskleiste)."]


# -- log file ----------------------------------------------------------------------


@pytest.fixture
def log_handlers():
    added: list[logging.Handler] = []
    root = logging.getLogger()
    levels = root.level, logging.getLogger("httpx").level
    yield added
    root.setLevel(levels[0])
    logging.getLogger("httpx").setLevel(levels[1])
    for handler in added:
        root.removeHandler(handler)
        handler.close()


def test_log_file_is_written_without_stderr_and_rotates(tmp_path, monkeypatch, log_handlers):
    monkeypatch.setattr(sys, "stderr", None)  # pythonw
    monkeypatch.setattr(app_module, "LOG_MAX_BYTES", 2000)
    log_handlers += setup_logging(tmp_path / "VOXA")
    assert len(log_handlers) == 1  # file only
    logger = logging.getLogger("voxa_client.test")
    for number in range(100):
        logger.warning("Zeile %d mit etwas Text, damit die Datei wächst", number)
    log_handlers[0].flush()
    files = sorted(path.name for path in (tmp_path / "VOXA").iterdir())
    assert files == ["client.log", "client.log.1", "client.log.2", "client.log.3"]
    assert "Zeile 99" in (tmp_path / "VOXA" / "client.log").read_text(encoding="utf-8")


def test_log_directory_follows_localappdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert app_module.log_directory() == tmp_path / "VOXA"


def test_diktat_text_never_reaches_the_log(tmp_path, log_handlers):
    from test_client_dictation import Setup, ok

    log_handlers += setup_logging(tmp_path / "VOXA")
    secret = "Geheimer Diktattext Zebra"
    s = Setup(ok(secret))
    s.controller.start()
    s.devices.speak(0.5)
    s.controller.stop()
    assert s.clipboard.text == secret  # the Diktat really ran

    def fails(request):
        return httpx.Response(502, json={"detail": "Spracherkennung fehlgeschlagen"})

    s = Setup(fails)
    s.controller.start()
    s.devices.speak(0.5)
    s.controller.stop()
    for handler in log_handlers:
        handler.flush()
    log = (tmp_path / "VOXA" / "client.log").read_text(encoding="utf-8")
    assert "Engine-Fehler 502" in log  # the log works ...
    assert "Zebra" not in log  # ... but holds no Diktat


@pytest.mark.parametrize("helper", [True, False])
def test_settings_dialog_reads_portaudio_only_through_the_diktat_flow(helper):
    """The dialog's loader thread never re-initialises PortAudio itself."""
    from types import SimpleNamespace

    from voxa_client.audio import InputDevice

    calls = []
    app = ClientApp.__new__(ClientApp)
    app.dictation = SimpleNamespace(
        device_list=lambda: calls.append("audio worker") or [InputDevice(None, "Webcam", True)]
    )
    app.directory = SimpleNamespace(
        refresh=lambda: [InputDevice("{id}", "Webcam", True)] if helper else None
    )
    app.backend = SimpleNamespace(
        inputs=lambda refresh=True: pytest.fail("PortAudio read on the dialog thread"),
        device_list=lambda: pytest.fail("PortAudio read on the dialog thread"),
    )
    devices = app._load_devices()
    assert calls == ["audio worker"]
    assert devices == [InputDevice("{id}" if helper else None, "Webcam", True)]


MODEL_MISSING_HEALTH = {
    "status": "degraded",
    "speaches": {"reachable": True, "model_available": False,
                 "detail": "Modell fehlt oder wird noch geladen (erster Start)"},
}


def test_status_reports_a_missing_model_while_the_engine_is_reachable():
    documents = [MODEL_MISSING_HEALTH]
    engine = EngineClient("http://engine:8080", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=documents[-1])))
    timers, changes = Timers(), []
    status = EngineStatus(lambda: engine, lambda *change: changes.append(change),
                          run=lambda job: job(), schedule=timers)
    status.restart()
    assert status.reachable is True and changes == [(True, None, True)]
    assert status.ready()  # the Diktat start is not refused
    documents.append({"status": "ok", "speaches": {"reachable": True, "model_available": True}})
    timers.fire()  # model loaded: same reachability, new tooltip
    assert changes[-1] == (True, True, False)
    documents.append({"status": "degraded", "speaches": {"reachable": False, "model_available": False}})
    timers.fire()  # speaches away: not a missing model
    assert len(changes) == 2


def test_tray_says_the_model_is_missing():
    app = ClientApp.__new__(ClientApp)
    app.ui = type("Ui", (), {"call": staticmethod(lambda job: job())})()
    app.tray = FakeTray()
    app._engine_status_changed(True, None, True)
    assert app.tray.titles == [TITLE_MODEL_MISSING] == ["VOXA – Engine erreichbar, Modell fehlt"]
    assert app.tray.notes == []
    app._engine_status_changed(True, True, False)
    assert app.tray.titles[-1] == TITLE_REACHABLE

def test_engine_status_changes_are_logged(caplog):
    app = ClientApp.__new__(ClientApp)
    app.ui = type("Ui", (), {"call": staticmethod(lambda job: job())})()
    app.tray = FakeTray()
    with caplog.at_level(logging.INFO, logger=app_module.__name__):
        app._engine_status_changed(False, None)
        app._engine_status_changed(True, False, True)
    assert [r.getMessage() for r in caplog.records] == [
        "Engine-Status: Engine nicht erreichbar",
        "Engine-Status: Engine erreichbar, Modell fehlt",
    ]
