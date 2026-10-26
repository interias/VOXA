from __future__ import annotations

import io
import json
import math
import random
import sqlite3
import struct
import threading
import time
import uuid
import wave
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import voxa_engine.besprechung as besprechung_modul
from voxa_engine.app import create_app
from voxa_engine.besprechung import doppelte_ich_segmente, markieren, unsichere_segmente, verzahnen
from voxa_engine.config import EngineConfig
from voxa_engine.db import _SCHEMA, DEFAULT_USER_ID, initialize_database, open_database
from voxa_engine.transcriber import FakeTranscriber, Segment, TranscriberError


def sine_wav(seconds: float, rate: int, frequency: float = 440.0) -> bytes:
    """Synthetic mono 16-bit WAV, like one Abschnitt of a Spur."""
    frames = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * frequency * i / rate)))
        for i in range(int(seconds * rate))
    )
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(frames)
    return buffer.getvalue()


# Eigene Spur at 48 kHz, Gegenüber-Spur at 16 kHz, two Abschnitte each.
EIGENE = [sine_wav(0.2, 48000, 440.0), sine_wav(0.2, 48000, 550.0)]
GEGENUEBER = [sine_wav(0.2, 16000, 330.0), sine_wav(0.2, 16000, 660.0)]
# An Abschnitt long enough for all of its segments: one that starts after the
# end of its Abschnitt is unsicher.
LANG = sine_wav(10.0, 1000)

# Segments relative to each Abschnitt, keyed by the stored file name.
SEGMENTS = {
    "eigene-00000.wav": (Segment(0.5, 2.0, "Hallo zusammen."), Segment(6.0, 8.0, "Gut, danke.")),
    "eigene-00001.wav": (Segment(1.0, 3.0, "Dann machen wir das so."),),
    "gegenueber-00000.wav": (Segment(2.5, 5.5, "Hallo, wie geht es?"), Segment(9.0, 9.5, " ")),
    "gegenueber-00001.wav": (Segment(0.0, 0.8, "Einverstanden."),),
}


def make_config(tmp_path, **overrides) -> EngineConfig:
    values = {
        "database_path": tmp_path / "data" / "engine.sqlite3",
        "vocabulary": ("Kubernetes", "VOXA"),
        "audio_aufbewahrung_tage": 0,  # tests of the retention set it
    }
    values.update(overrides)
    return EngineConfig(**values)


def make_client(tmp_path, transcriber=None, **overrides) -> tuple[TestClient, object]:
    transcriber = transcriber or FakeTranscriber(segments_for=SEGMENTS.__getitem__)
    app = create_app(make_config(tmp_path, **overrides), transcriber)
    return TestClient(app, base_url="http://127.0.0.1"), app


def upload(client, besprechung_id, spur, nummer, start_seconds, audio):
    return client.put(
        f"/api/besprechungen/{besprechung_id}/spuren/{spur}/abschnitte/{nummer}",
        data={"start_seconds": str(start_seconds)},
        files={"file": (f"{spur}-{nummer}.wav", audio, "audio/wav")},
    )


def upload_fixture(client, besprechung_id):
    # Gegenüber first, out of order: the Transkript must not depend on arrival.
    assert upload(client, besprechung_id, "gegenueber", 1, 10.0, GEGENUEBER[1]).status_code == 202
    assert upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0]).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0]).status_code == 202
    assert upload(client, besprechung_id, "eigene", 1, 9.95, EIGENE[1]).status_code == 202


def test_transkript_interleaves_both_spuren_by_time(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = client.post("/api/besprechungen", json={"titel": "Abstimmung"}).json()
    assert besprechung["status"] == "laeuft"
    assert [spur["spur"] for spur in besprechung["spuren"]] == ["eigene", "gegenueber"]

    upload_fixture(client, besprechung["id"])
    assert client.post(f"/api/besprechungen/{besprechung['id']}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung['id']}").json()
    assert state["status"] == "fertig"
    assert state["abschnitte_eingegangen"] == state["abschnitte_transkribiert"] == 4
    assert len(app.state.transcriber.calls) == 4  # requeued jobs from beenden are skipped
    transkript =client.get(f"/api/besprechungen/{besprechung['id']}/transkript").json()
    assert [
        (s["sprecher"], s["spur"], s["start"], s["end"], s["text"])
        for s in transkript["segmente"]
    ] == [
        ("Ich", "eigene", 0.5, 2.0, "Hallo zusammen."),
        ("Gegenüber", "gegenueber", 2.5, 5.5, "Hallo, wie geht es?"),
        ("Ich", "eigene", 6.0, 8.0, "Gut, danke."),
        ("Gegenüber", "gegenueber", 10.0, 10.8, "Einverstanden."),
        ("Ich", "eigene", 10.95, 12.95, "Dann machen wir das so."),
    ]


def test_live_transkript_is_the_final_transkript_so_far(tmp_path):
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    leer = pipeline.live_transkript(besprechung_id)
    assert leer["segmente"] == [] and leer["stand_sekunden"] is None
    assert leer["abschnitte_transkribiert"] == 0

    # Three of four Abschnitte are transcribed, the Besprechung still runs.
    assert upload(client, besprechung_id, "gegenueber", 1, 10.0, GEGENUEBER[1]).status_code == 202
    assert upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0]).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0]).status_code == 202
    pipeline.wait_idle()
    teil = pipeline.live_transkript(besprechung_id)
    assert teil["abschnitte_transkribiert"] == 3
    assert [(s["sprecher"], s["text"]) for s in teil["segmente"]] == [
        ("Ich", "Hallo zusammen."),
        ("Gegenüber", "Hallo, wie geht es?"),
        ("Ich", "Gut, danke."),
        ("Gegenüber", "Einverstanden."),
    ]
    # Eigene Spur is transcribed to 0.2 s, Gegenüber-Spur to 10.2 s: the Stand is the slower one.
    assert teil["stand_sekunden"] == 0.2

    assert upload(client, besprechung_id, "eigene", 1, 9.95, EIGENE[1]).status_code == 202
    pipeline.wait_idle()
    voll = pipeline.live_transkript(besprechung_id)
    assert voll["stand_sekunden"] == 10.15
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 202
    pipeline.wait_idle()
    fertig = pipeline.transkript(besprechung_id)

    # Positive: all transcribed means exactly the stored Transkript, flags and rounding included.
    assert voll["segmente"] == fertig["segmente"]
    # Counter-check: the partial state is shorter, but in the same order.
    assert len(teil["segmente"]) < len(fertig["segmente"])
    reihenfolge = [fertig["segmente"].index(segment) for segment in teil["segmente"]]
    assert reihenfolge == sorted(reihenfolge)
    # Once `fertig` there is no live Transkript any more.
    try:
        pipeline.live_transkript(besprechung_id)
    except besprechung_modul.BesprechungError as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("live_transkript of a fertig Besprechung must fail")


def test_live_transkript_rounds_times_like_the_stored_one(tmp_path):
    client, app = make_client(
        tmp_path, FakeTranscriber(segments_for=lambda name: (Segment(0.1, 0.7, "Zeitnah."),))
    )
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.2, EIGENE[0]).status_code == 202
    pipeline.wait_idle()
    live = pipeline.live_transkript(besprechung_id)["segmente"]
    assert (live[0]["start"], live[0]["end"]) == (0.3, 0.9)  # not 0.30000000000000004
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()
    assert live == pipeline.transkript(besprechung_id)["segmente"]


def test_live_transkript_marks_doppelte_ich_segmente_like_the_final_one(tmp_path):
    echo = {
        "eigene-00000.wav": (
            Segment(0.2, 1.5, "Hallo zusammen."),
            Segment(3.1, 5.0, "Wir verschieben das Release auf Freitag."),
        ),
        "gegenueber-00000.wav": (Segment(3.0, 5.0, "Wir verschieben das Release auf Freitag."),),
    }
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=echo.__getitem__))
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, LANG).status_code == 202
    pipeline.wait_idle()
    # Without the Gegenüber the Ich segment stands alone: not doppelt yet.
    assert [s["doppelt"] for s in pipeline.live_transkript(besprechung_id)["segmente"]] == [False, False]
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, LANG).status_code == 202
    pipeline.wait_idle()
    live = pipeline.live_transkript(besprechung_id)
    assert [(s["sprecher"], s["doppelt"]) for s in live["segmente"]] == [
        ("Ich", False),
        ("Gegenüber", False),
        ("Ich", True),
    ]
    assert pipeline._doppelte == {}  # the cache of the stored Transkript is not touched
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()
    assert live["segmente"] == pipeline.transkript(besprechung_id)["segmente"]


def test_live_transkript_is_computed_again_only_for_a_new_abschnitt(tmp_path, monkeypatch):
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    aufrufe = []
    original = besprechung_modul.doppelte_ich_segmente
    monkeypatch.setattr(
        besprechung_modul,
        "doppelte_ich_segmente",
        lambda segmente: aufrufe.append(len(segmente)) or original(segmente),
    )
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, LANG)
    pipeline.wait_idle()

    erste = pipeline.live_transkript(besprechung_id)
    pipeline.live_transkript(besprechung_id)
    assert aufrufe == [2]
    # The caller gets a copy: changing it does not change what the next call returns.
    erste["segmente"][0]["text"] = "verändert"
    erste["segmente"].clear()
    assert pipeline.live_transkript(besprechung_id)["segmente"][0]["text"] == "Hallo zusammen."
    assert aufrufe == [2]

    upload(client, besprechung_id, "gegenueber", 0, 0.0, LANG)
    pipeline.wait_idle()
    assert len(pipeline.live_transkript(besprechung_id)["segmente"]) == 3
    assert aufrufe == [2, 3]


def test_status_sse_reports_each_transcribed_abschnitt_while_running(tmp_path):
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]

    subscribed = threading.Event()
    subscribe = pipeline.subscribe

    def spy(*args, **kwargs):
        events = subscribe(*args, **kwargs)
        subscribed.set()
        return events

    pipeline.subscribe = spy
    result = {}
    reader = threading.Thread(
        target=lambda: result.update(
            response=client.get(f"/api/besprechungen/{besprechung_id}/status")
        )
    )
    reader.start()
    assert subscribed.wait(10)

    for spur, nummer, start, audio in (
        ("eigene", 0, 0.0, EIGENE[0]),
        ("gegenueber", 0, 0.0, GEGENUEBER[0]),
        ("eigene", 1, 9.95, EIGENE[1]),
    ):
        assert upload(client, besprechung_id, spur, nummer, start, audio).status_code == 202
        pipeline.wait_idle()
    client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")  # ends the stream
    reader.join(10)
    assert not reader.is_alive()

    blocks = [b for b in result["response"].text.split("\n\n") if b.startswith("event: status")]
    events = [json.loads(block.split("data: ", 1)[1]) for block in blocks]
    laufend = [e["abschnitte_transkribiert"] for e in events if e["status"] == "laeuft"]
    assert {1, 2, 3} <= set(laufend)  # one event per transcribed Abschnitt, before the Besprechung ends
    assert laufend == sorted(laufend)


def test_audio_is_deleted_once_transkript_is_done(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    app.state.besprechungen.wait_idle()

    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    assert sorted(path.name for path in audio_dir.iterdir()) == sorted(SEGMENTS)
    assert (audio_dir / "eigene-00000.wav").read_bytes() == EIGENE[0]

    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert not audio_dir.exists()
    assert list((tmp_path / "data" / "audio").iterdir()) == []
    files = app.state.database.execute("SELECT datei FROM abschnitte").fetchall()
    assert [row["datei"] for row in files] == [None] * 4
    assert client.post(f"/api/besprechungen/{besprechung_id}/abbrechen").status_code == 409


def test_stored_file_name_ignores_path_parts_of_the_upload(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber())
    besprechung_id = client.post("/api/besprechungen").json()["id"]

    for nummer, filename in enumerate(["../../boese.mp3", "..\\x.wav\\..", "a.b/c"]):
        response = client.put(
            f"/api/besprechungen/{besprechung_id}/spuren/eigene/abschnitte/{nummer}",
            data={"start_seconds": "0"},
            files={"file": (filename, EIGENE[0], "audio/wav")},
        )
        assert response.status_code == 202
    app.state.besprechungen.wait_idle()

    audio_dir = tmp_path / "data" / "audio"
    assert [path.name for path in audio_dir.iterdir()] == [besprechung_id]
    assert sorted(path.name for path in (audio_dir / besprechung_id).iterdir()) == [
        "eigene-00000.mp3",
        "eigene-00001.wav",
        "eigene-00002.wav",
    ]


def test_work_dir_is_configurable(tmp_path):
    client, app = make_client(tmp_path, work_dir=tmp_path / "arbeit")
    besprechung_id = client.post("/api/besprechungen").json()["id"]

    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    app.state.besprechungen.wait_idle()

    assert (tmp_path / "arbeit" / besprechung_id / "eigene-00000.wav").exists()


class GatedTranscriber(FakeTranscriber):
    """Blocks inside `transcribe` until the test releases it."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.started = threading.Event()
        self.release = threading.Event()

    def transcribe(self, audio, filename, *, language, prompt):
        self.started.set()
        assert self.release.wait(10), "test never released the transcriber"
        return super().transcribe(audio, filename, language=language, prompt=prompt)


def test_abbrechen_mitten_in_der_besprechung_discards_everything(tmp_path):
    fake = GatedTranscriber(segments_for=SEGMENTS.__getitem__)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0])
    assert fake.started.wait(10)

    # The worker is stuck in the first transcription; abbrechen must not wait for it.
    response = client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")
    assert response.status_code == 200
    assert response.json()["status"] == "abgebrochen"
    assert not (tmp_path / "data" / "audio" / besprechung_id).exists()

    fake.release.set()
    app.state.besprechungen.wait_idle()

    assert len(fake.calls) == 1  # the waiting Abschnitt was dropped
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "abgebrochen"
    assert client.get(f"/api/besprechungen/{besprechung_id}/transkript").status_code == 409
    db = app.state.database
    assert db.execute("SELECT COUNT(*) FROM abschnitt_segmente").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM transkripte").fetchone()[0] == 0
    assert {row["status"] for row in db.execute("SELECT status FROM abschnitte")} == {"verworfen"}
    assert upload(client, besprechung_id, "eigene", 1, 60.0, EIGENE[1]).status_code == 409
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 409


def test_duplicate_abschnitt_is_idempotent(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]

    first = upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    app.state.besprechungen.wait_idle()
    second = upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    app.state.besprechungen.wait_idle()

    assert first.status_code == 202
    assert first.json()["doppelt"] is False
    assert second.status_code == 200
    assert second.json()["doppelt"] is True
    assert second.json()["status"] == "transkribiert"
    assert len(fake.calls) == 1
    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["abschnitte_eingegangen"] == 1


def test_status_sse_reports_progress_until_fertig(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    pipeline = app.state.besprechungen

    # TestClient buffers the response, so read it in a thread and start once subscribed.
    subscribed = threading.Event()
    subscribe = pipeline.subscribe

    def spy(*args, **kwargs):
        events = subscribe(*args, **kwargs)
        subscribed.set()
        return events

    pipeline.subscribe = spy
    result = {}
    reader = threading.Thread(
        target=lambda: result.update(
            response=client.get(f"/api/besprechungen/{besprechung_id}/status")
        )
    )
    reader.start()
    assert subscribed.wait(10)

    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()
    reader.join(10)
    assert not reader.is_alive()

    response = result["response"]
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    blocks = [block for block in response.text.split("\n\n") if block.strip()]
    assert all(block.startswith("event: status\ndata: ") for block in blocks)
    events = [json.loads(block.split("data: ", 1)[1]) for block in blocks]
    statuses = [event["status"] for event in events]
    assert [s for i, s in enumerate(statuses) if i == 0 or s != statuses[i - 1]] == [
        "laeuft",
        "wird_transkribiert",
        "fertig",
    ]
    assert events[0]["abschnitte_eingegangen"] == 0
    progress = [event["abschnitte_transkribiert"] for event in events]
    assert progress == sorted(progress) and progress[-1] == 4
    assert events[-1]["abschnitte_eingegangen"] == 4


def test_status_sse_ends_immediately_for_finished_besprechung(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")

    response = client.get(f"/api/besprechungen/{besprechung_id}/status")

    assert response.text.count("event: status") == 1
    assert '"status": "abgebrochen"' in response.text
    assert client.get("/api/besprechungen/unbekannt/status").status_code == 404


def test_fachbegriffe_setting_applies_to_diktat_and_besprechung(tmp_path):
    fake = FakeTranscriber()
    client, app = make_client(tmp_path, fake)

    assert client.get("/api/fachbegriffe").json() == {"fachbegriffe": ["Kubernetes", "VOXA"]}
    response = client.put(
        "/api/fachbegriffe", json={"fachbegriffe": [" Speaches ", "WASAPI", "", "Speaches"]}
    )
    assert response.json() == {"fachbegriffe": ["Speaches", "WASAPI"]}

    client.post("/api/diktat", files={"file": ("diktat.wav", EIGENE[0], "audio/wav")})
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0])
    app.state.besprechungen.wait_idle()

    assert [call.prompt for call in fake.calls] == ["Speaches, WASAPI"] * 2

    # Seeded from VOXA_VOCABULARY on the first start only; later starts keep the setting.
    restarted = TestClient(
        create_app(make_config(tmp_path, vocabulary=("Anders",)), FakeTranscriber()),
        base_url="http://127.0.0.1",
    )
    assert restarted.get("/api/fachbegriffe").json() == {"fachbegriffe": ["Speaches", "WASAPI"]}


def test_failed_transcription_sets_fehler_keeps_audio_and_beenden_retries(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, reachable=False)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fehler"
    assert state["abschnitte_fehler"] == 4
    assert "offline" in state["fehlergrund"]
    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    assert len(list(audio_dir.iterdir())) == 4

    fake.reachable = True
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert len(client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()["segmente"]) == 5
    assert not audio_dir.exists()


def test_beenden_requeues_abschnitte_left_waiting_without_job(tmp_path, monkeypatch):
    import voxa_engine.besprechung as besprechung_module

    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]

    # An error outside the transcriber (here: reading the settings) drops the job,
    # the Abschnitte stay `wartet` with nothing left in the queue.
    def broken(_connection):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(besprechung_module, "read_fachbegriffe", broken)
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fehler"
    statuses = app.state.database.execute("SELECT status FROM abschnitte").fetchall()
    assert {row["status"] for row in statuses} == {"wartet"}
    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    assert len(list(audio_dir.iterdir())) == 4

    monkeypatch.undo()
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert len(client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()["segmente"]) == 5
    assert len(fake.calls) == 4  # every Abschnitt transcribed exactly once
    assert not audio_dir.exists()


def test_worker_survives_unexpected_transcriber_errors(tmp_path):
    class Broken(FakeTranscriber):
        def transcribe(self, audio, filename, *, language, prompt):
            raise TranscriberError("speaches returned 500")

    client, app = make_client(tmp_path, Broken())
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fehler"
    assert "500" in state["fehlergrund"]


def test_restart_resumes_pending_work(tmp_path):
    client, app = make_client(tmp_path)
    app.state.besprechungen.close()  # engine stops before the worker gets to anything
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.database.close()

    restarted_client, restarted = make_client(tmp_path)
    restarted.state.besprechungen.wait_idle()

    assert restarted_client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert not (tmp_path / "data" / "audio" / besprechung_id).exists()


def test_data_model_and_validation(tmp_path):
    config = make_config(tmp_path)
    client = TestClient(create_app(config, FakeTranscriber()), base_url="http://127.0.0.1")
    besprechung_id = client.post("/api/besprechungen", json={"titel": "Eins"}).json()["id"]
    gemischt = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()

    assert [spur["sprecher"] for spur in gemischt["spuren"]] == [None]
    liste = client.get("/api/besprechungen").json()["besprechungen"]
    assert {item["id"] for item in liste} == {besprechung_id, gemischt["id"]}
    assert client.post("/api/besprechungen", json={"spuren": ["kanal"]}).status_code == 400
    assert client.post("/api/besprechungen", json={"spuren": ["eigene"]}).status_code == 400
    assert (
        client.post("/api/besprechungen", json={"spuren": ["eigene", "gemischt"]}).status_code
        == 400
    )
    assert client.get("/api/besprechungen/unbekannt").status_code == 404
    assert upload(client, besprechung_id, "gemischt", 0, 0.0, EIGENE[0]).status_code == 404
    assert upload(client, besprechung_id, "eigene", 0, -1.0, EIGENE[0]).status_code == 400
    assert upload(client, besprechung_id, "eigene", 0, 0.0, b"").status_code == 400
    assert client.get(f"/api/besprechungen/{besprechung_id}/transkript").status_code == 409

    connection = sqlite3.connect(config.database_path)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    owners = connection.execute("SELECT DISTINCT user_id FROM besprechungen").fetchall()
    connection.close()
    assert {"besprechungen", "spuren", "abschnitte", "transkripte", "transkript_segmente", "settings"} <= tables
    assert owners == [(DEFAULT_USER_ID,)]


def test_config_reads_work_dir_and_defaults_next_to_database():
    assert str(EngineConfig.from_env({"VOXA_WORK_DIR": "/data/arbeit"}).audio_dir).replace(
        "\\", "/"
    ) == "/data/arbeit"
    default = EngineConfig.from_env({"VOXA_DATABASE_PATH": "/data/voxa-engine.sqlite3"})
    assert str(default.audio_dir).replace("\\", "/") == "/data/audio"


def zeilen(db, besprechung_id) -> dict[str, int]:
    """Rows that belong to one Besprechung, per table."""
    abschnitte = """SELECT a.id FROM abschnitte a JOIN spuren s ON s.id = a.spur_id
                    WHERE s.besprechung_id = :id"""
    queries = {
        "besprechungen": "SELECT COUNT(*) FROM besprechungen WHERE id = :id",
        "spuren": "SELECT COUNT(*) FROM spuren WHERE besprechung_id = :id",
        "abschnitte": f"SELECT COUNT(*) FROM ({abschnitte})",
        "abschnitt_segmente": f"SELECT COUNT(*) FROM abschnitt_segmente WHERE abschnitt_id IN ({abschnitte})",
        "abschnitt_huellkurven": f"SELECT COUNT(*) FROM abschnitt_huellkurven WHERE abschnitt_id IN ({abschnitte})",
        "transkripte": "SELECT COUNT(*) FROM transkripte WHERE besprechung_id = :id",
        "transkript_segmente": """SELECT COUNT(*) FROM transkript_segmente WHERE transkript_id IN (
                                      SELECT id FROM transkripte WHERE besprechung_id = :id)""",
    }
    return {table: db.execute(sql, {"id": besprechung_id}).fetchone()[0] for table, sql in queries.items()}


def test_loeschen_removes_every_row_of_a_finished_besprechung(tmp_path):
    client, app = make_client(tmp_path)
    ids = []
    for _ in range(2):
        besprechung_id = client.post("/api/besprechungen", json={"titel": "Weg"}).json()["id"]
        upload_fixture(client, besprechung_id)
        client.post(f"/api/besprechungen/{besprechung_id}/beenden")
        ids.append(besprechung_id)
    app.state.besprechungen.wait_idle()
    geloescht, bleibt = ids
    db = app.state.database
    vorher = zeilen(db, bleibt)
    assert all(vorher.values())  # every table has rows for a finished Besprechung

    response = client.delete(f"/api/besprechungen/{geloescht}")

    assert response.status_code == 204
    assert set(zeilen(db, geloescht).values()) == {0}
    assert zeilen(db, bleibt) == vorher  # the other Besprechung is untouched
    assert client.get(f"/api/besprechungen/{geloescht}").status_code == 404
    assert client.get(f"/api/besprechungen/{geloescht}/transkript").status_code == 404
    assert client.delete(f"/api/besprechungen/{geloescht}").status_code == 404
    assert [b["id"] for b in client.get("/api/besprechungen").json()["besprechungen"]] == [bleibt]


def test_loeschen_removes_the_audio_kept_after_fehler(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, reachable=False)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()
    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fehler"
    assert len(list(audio_dir.iterdir())) == 4

    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204

    assert not audio_dir.exists()
    assert set(zeilen(app.state.database, besprechung_id).values()) == {0}


def test_loeschen_stops_a_running_transcription(tmp_path):
    fake = GatedTranscriber(segments_for=SEGMENTS.__getitem__)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0])
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    assert fake.started.wait(10)

    # The worker is stuck in the first transcription; loeschen must not wait for it.
    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204
    assert not (tmp_path / "data" / "audio" / besprechung_id).exists()

    fake.release.set()
    app.state.besprechungen.wait_idle()

    assert len(fake.calls) == 1  # the waiting Abschnitt was dropped
    assert set(zeilen(app.state.database, besprechung_id).values()) == {0}
    assert client.get(f"/api/besprechungen/{besprechung_id}").status_code == 404


def test_beenden_after_failed_upload_without_audio_is_refused(tmp_path):
    # #18: a failed upload has no audio left; beenden must not produce an empty "fertig".
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()["id"]
    pipeline.umwandlung_fehlgeschlagen(besprechung_id, "Die Datei ist leer.")
    assert not pipeline.erneut_transkribierbar(besprechung_id)

    response = client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()

    assert response.status_code == 409
    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fehler"
    assert state["fehlergrund"] == "Die Datei ist leer."
    assert client.get(f"/api/besprechungen/{besprechung_id}/transkript").status_code == 409


def test_beenden_from_fehler_with_abschnitte_transcribes_again(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, reachable=False)
    client, app = make_client(tmp_path, fake)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    assert not pipeline.erneut_transkribierbar(besprechung_id)  # still running
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()
    assert pipeline.erneut_transkribierbar(besprechung_id)

    fake.reachable = True
    response = client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    assert response.status_code == 202
    assert response.json()["status"] == "wird_transkribiert"
    pipeline.wait_idle()

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert not pipeline.erneut_transkribierbar(besprechung_id)


def test_beenden_without_any_abschnitt_is_refused(tmp_path):
    # #18: a running Besprechung without Abschnitte must not become an empty "fertig".
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    leer_id = client.post("/api/besprechungen").json()["id"]

    response = client.post(f"/api/besprechungen/{leer_id}/beenden")
    pipeline.wait_idle()

    assert response.status_code == 409
    assert response.json()["detail"] == "Die Besprechung hat keine Abschnitte – verwerfen statt beenden."
    assert client.get(f"/api/besprechungen/{leer_id}").json()["status"] == "laeuft"
    assert client.post(f"/api/besprechungen/{leer_id}/abbrechen").json()["status"] == "abgebrochen"

    # Counter-check: one Abschnitt is enough to end it.
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0])
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 202
    pipeline.wait_idle()
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"


def test_start_removes_audio_left_by_a_failed_deletion(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, reachable=False)
    client, app = make_client(tmp_path, fake)
    pipeline = app.state.besprechungen
    audio_dir = tmp_path / "data" / "audio"

    fehler_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, fehler_id)
    client.post(f"/api/besprechungen/{fehler_id}/beenden")
    pipeline.wait_idle()
    fake.reachable = True
    fertig_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, fertig_id)
    client.post(f"/api/besprechungen/{fertig_id}/beenden")
    laeuft_id = client.post("/api/besprechungen").json()["id"]
    upload(client, laeuft_id, "eigene", 0, 0.0, EIGENE[0])
    abgebrochen_id = client.post("/api/besprechungen").json()["id"]
    client.post(f"/api/besprechungen/{abgebrochen_id}/abbrechen")
    geloescht_id = client.post("/api/besprechungen").json()["id"]
    client.delete(f"/api/besprechungen/{geloescht_id}")
    pipeline.wait_idle()
    states = {b["id"]: b["status"] for b in client.get("/api/besprechungen").json()["besprechungen"]}
    assert states == {
        fehler_id: "fehler", fertig_id: "fertig", laeuft_id: "laeuft", abgebrochen_id: "abgebrochen",
    }
    # Deleting failed for these (e.g. a file was still open): their audio is still there.
    for besprechung_id in (fertig_id, abgebrochen_id, geloescht_id):
        (audio_dir / besprechung_id).mkdir()
        (audio_dir / besprechung_id / "eigene-00000.wav").write_bytes(EIGENE[0])
    (audio_dir / "notizen").mkdir()  # not a Besprechung: the work directory is configurable
    pipeline.close()
    app.state.database.close()

    _, restarted = make_client(tmp_path, fake)
    restarted.state.besprechungen.wait_idle()

    for besprechung_id in (fertig_id, abgebrochen_id, geloescht_id):
        assert not (audio_dir / besprechung_id).exists()
    assert len(list((audio_dir / fehler_id).iterdir())) == 4
    assert (audio_dir / laeuft_id / "eigene-00000.wav").exists()
    assert (audio_dir / "notizen").is_dir()


class LangsamerAbbruch:
    """Umwandlung whose ffmpeg takes its time to stop after the kill."""

    def __init__(self):
        self.status = "laeuft"
        self.kill_begonnen = threading.Event()
        self.kill_fertig = threading.Event()

    @property
    def aktiv(self):
        return self.status in ("wartet", "laeuft")

    def zustand(self):
        return {"status": self.status, "sekunden_verarbeitet": 0.0, "sekunden_gesamt": None}

    def abbrechen(self):
        self.status = "abgebrochen"
        self.kill_begonnen.set()
        assert self.kill_fertig.wait(10), "test never let ffmpeg stop"


def test_abbrechen_does_not_hold_the_lock_while_ffmpeg_stops(tmp_path):
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()["id"]
    umwandlung = LangsamerAbbruch()
    pipeline.umwandlung_anmelden(besprechung_id, umwandlung)
    ergebnisse = {}
    abbrechen = threading.Thread(
        target=lambda: ergebnisse.setdefault("abbrechen", pipeline.abbrechen(besprechung_id))
    )
    liste = threading.Thread(
        target=lambda: ergebnisse.setdefault("liste", client.get("/api/besprechungen").json())
    )
    try:
        abbrechen.start()
        assert umwandlung.kill_begonnen.wait(10)
        liste.start()
        liste.join(2)
        assert not liste.is_alive(), "GET /api/besprechungen waited for ffmpeg"
        # The status was set before the kill.
        assert ergebnisse["liste"]["besprechungen"][0]["status"] == "abgebrochen"
    finally:
        umwandlung.kill_fertig.set()
        abbrechen.join(10)
        liste.join(10)
    assert ergebnisse["abbrechen"]["status"] == "abgebrochen"
    assert ergebnisse["abbrechen"]["umwandlung"]["status"] == "abgebrochen"
    assert not (tmp_path / "data" / "audio" / besprechung_id).exists()


def test_abbrechen_succeeds_when_the_besprechung_is_deleted_while_ffmpeg_stops(tmp_path):
    client, app = make_client(tmp_path)
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()["id"]
    umwandlung = LangsamerAbbruch()
    pipeline.umwandlung_anmelden(besprechung_id, umwandlung)
    ergebnisse = {}

    def abbrechen():
        try:
            ergebnisse["abbrechen"] = pipeline.abbrechen(besprechung_id)
        except Exception as exc:  # e.g. a 404 BesprechungError
            ergebnisse["fehler"] = exc

    thread = threading.Thread(target=abbrechen)
    try:
        thread.start()
        assert umwandlung.kill_begonnen.wait(10)
        assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204
    finally:
        umwandlung.kill_fertig.set()
        thread.join(10)
    assert "fehler" not in ergebnisse, ergebnisse.get("fehler")
    assert ergebnisse["abbrechen"]["status"] == "abgebrochen"
    assert client.get(f"/api/besprechungen/{besprechung_id}").status_code == 404


def test_missing_model_sets_fehler_with_a_plain_reason_and_beenden_retries(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, model_available=False)
    client, app = make_client(tmp_path, fake)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fehler"
    assert state["fehlergrund"] == (
        "4 Abschnitt(e) nicht transkribiert: Modell fehlt oder wird noch geladen (erster Start)"
    )

    fake.model_available = True
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"


# -- Verzahnung and doppelte Ich segments ---------------------------------------


def test_verzahnen_orders_by_start_then_spur_abschnitt_and_position(tmp_path):
    # Equal starts everywhere: the tie-breakers decide the whole order.
    segments = {
        "eigene-00000.wav": (Segment(1.0, 1.5, "Ich 0/0"), Segment(1.0, 1.2, "Ich 0/1")),
        "eigene-00001.wav": (Segment(0.5, 1.0, "Ich 1/0"),),
        "gegenueber-00000.wav": (Segment(1.0, 2.0, "Gegenüber 0/0"), Segment(0.2, 0.4, "Gegenüber früh")),
    }
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=segments.__getitem__))
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0]).status_code == 202
    assert upload(client, besprechung_id, "eigene", 1, 0.5, EIGENE[1]).status_code == 202
    assert upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0]).status_code == 202
    app.state.besprechungen.wait_idle()
    expected = [
        ("gegenueber", 0.2, "Gegenüber früh"),
        ("eigene", 1.0, "Ich 0/0"),
        ("eigene", 1.0, "Ich 0/1"),
        ("eigene", 1.0, "Ich 1/0"),
        ("gegenueber", 1.0, "Gegenüber 0/0"),
    ]

    # Running Besprechung: what is transcribed so far, already interleaved.
    with app.state.database_lock:
        rows = verzahnen(app.state.database, besprechung_id)
    assert [(row["spur"], row["start"], row["text"]) for row in rows] == expected

    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()
    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    assert [(s["spur"], s["start"], s["text"]) for s in transkript["segmente"]] == expected


def ich(start, end, text):
    return {"spur": "eigene", "start": start, "end": end, "text": text}


def gegenueber(start, end, text):
    return {"spur": "gegenueber", "start": start, "end": end, "text": text}


SATZ = "Wir verschieben das Release auf Freitag."


def test_doppeltes_ich_segment_overlapping_in_time_and_text():
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(10.3, 14.2, SATZ)]) == {1}
    # The echo is a little late, and each Spur cuts its segments on its own.
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(10.4, 14.3, SATZ)]) == {1}
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(9.6, 12.5, SATZ)]) == {1}
    # Upper/lower case, punctuation and spaces do not count.
    echo = "wir VERSCHIEBEN, das  Release – auf freitag!"
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(10.3, 14.2, echo)]) == {1}
    # A recognition slip in the echo still matches at about 80 %.
    assert doppelte_ich_segmente(
        [gegenueber(10.0, 14.0, SATZ), ich(10.3, 14.2, "Wir verschieben das Relief auf Freitag.")]
    ) == {1}


def test_ich_segment_apart_in_time_or_different_text_stays():
    # Said after the Gegenüber, right away or while it ends: an answer, not an echo.
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(14.0, 17.0, SATZ)]) == set()
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(15.5, 18.0, SATZ)]) == set()
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(13.0, 16.0, SATZ)]) == set()
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(16.5, 19.0, SATZ)]) == set()
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, SATZ), ich(40.0, 44.0, SATZ)]) == set()
    assert doppelte_ich_segmente(
        [gegenueber(10.0, 14.0, SATZ), ich(10.3, 14.2, "Montag passt mir besser als Freitag.")]
    ) == set()


def test_ich_segment_inside_a_longer_or_across_several_gegenueber_segments():
    lang = "Also, ich denke wir verschieben das Release auf Freitag, weil der Test noch fehlt."
    assert doppelte_ich_segmente([gegenueber(10.0, 18.0, lang), ich(11.0, 14.0, SATZ)]) == {1}
    geteilt = [
        gegenueber(10.0, 12.0, "Wir verschieben das"),
        ich(10.2, 14.1, SATZ),
        gegenueber(12.0, 14.0, "Release auf Freitag."),
    ]
    assert doppelte_ich_segmente(geteilt) == {1}


def test_ich_segment_must_lie_at_least_half_within_the_gegenueber():
    angebot = "Wir sollten das Angebot morgen schicken."
    # 3 s long, 1.8 s within the Gegenüber (with the edge of 0.3 s): doppelt.
    assert doppelte_ich_segmente([gegenueber(10.0, 13.0, angebot), ich(11.5, 14.5, angebot)]) == {1}
    # 0.8 s of 3 s: the Nutzerin repeats it after the Gegenüber.
    assert doppelte_ich_segmente([gegenueber(10.0, 13.0, angebot), ich(12.5, 15.5, angebot)]) == set()
    # The edge bridges a short pause the Gegenüber Spur was cut at.
    pause = [
        gegenueber(10.0, 11.5, "Wir verschieben das"),
        ich(11.3, 12.5, "verschieben das Release"),
        gegenueber(12.3, 14.0, "Release auf Freitag."),
    ]
    assert doppelte_ich_segmente(pause) == {1}


ANGEBOT = "Wir sollten das Angebot morgen schicken."


def test_answers_after_the_gegenueber_stay_and_the_same_sentences_as_echo_go():
    for antwort in (
        "Nein, wir sollten das Angebot nicht morgen schicken.",
        "Wir sollten das Angebot übermorgen schicken.",
        "Du meinst, wir sollen das Angebot morgen schicken?",
    ):
        # The Nutzerin answers 0.5 s after the Gegenüber.
        nachher = [gegenueber(10.0, 13.0, ANGEBOT), ich(13.5, 16.0, antwort)]
        assert doppelte_ich_segmente(nachher) == set(), antwort
        # The Gegenüber says that very sentence and the Besprechungs-Mikrofon picks it up.
        echo = [gegenueber(10.0, 13.0, antwort), ich(10.05, 13.1, antwort)]
        assert doppelte_ich_segmente(echo) == {1}, antwort


LANGER_SATZ = "Wir sollten das Angebot für den Kunden in Hamburg morgen früh per Post schicken."


def test_ich_segment_that_changes_the_meaning_stays_although_said_at_the_same_time():
    def zeitgleich(gesagt, ich_text):
        return doppelte_ich_segmente([gegenueber(10.0, 15.0, gesagt), ich(10.05, 15.1, ich_text)])

    assert zeitgleich(LANGER_SATZ, LANGER_SATZ) == {1}
    # Most words match, but a Verneinung the Gegenüber did not say turns it around.
    nein = "Nein, wir sollten das Angebot für den Kunden in Hamburg nicht morgen früh per Post schicken."
    assert zeitgleich(LANGER_SATZ, nein) == set()
    assert zeitgleich(nein, nein) == {1}
    assert zeitgleich(LANGER_SATZ, LANGER_SATZ.replace("für den", "für keinen")) == set()
    assert zeitgleich(LANGER_SATZ, LANGER_SATZ.replace("morgen", "nie morgen")) == set()  # no part of a word
    # A word that differs by a Vorsilbe: übermorgen is not morgen, nor the other way round.
    uebermorgen = LANGER_SATZ.replace("morgen", "übermorgen")
    assert zeitgleich(LANGER_SATZ, uebermorgen) == set()
    assert zeitgleich(uebermorgen, LANGER_SATZ) == set()
    wichtig = "Das Angebot für den Kunden in Hamburg ist wichtig und muss morgen früh raus."
    assert zeitgleich(wichtig, wichtig.replace("wichtig", "unwichtig")) == set()
    assert zeitgleich(wichtig.replace("wichtig", "unwichtig"), wichtig) == set()


def test_slips_of_the_recognition_in_an_echo_do_not_change_the_meaning():
    def zeitgleich(gesagt, ich_text):
        return doppelte_ich_segmente([gegenueber(10.0, 15.0, gesagt), ich(10.05, 15.1, ich_text)])

    for gesagt, gehoert in (
        ("Hamburg", "Homburg"),
        ("Kunden", "Kunde"),  # an ending
        ("das Angebot", "dass Angebot"),
        ("für den", "für einen"),  # contains "in", but no Vorsilbe
        ("Post", "Posten"),
        ("schicken", "verschicken"),  # "ver" is no Vorsilbe of DOPPELT_VORSILBEN
    ):
        assert zeitgleich(LANGER_SATZ, LANGER_SATZ.replace(gesagt, gehoert)) == {1}, gehoert
    # A Vorsilbe in front of a short word is a slip, too: "nachdem" for "nach dem".
    termin = "Wir schicken das Angebot nach dem Termin mit dem Kunden."
    assert zeitgleich(termin, termin.replace("nach dem", "nachdem")) == {1}


def test_scattered_words_and_short_ich_segments_stay():
    # Every word of the Ich segment occurs, but not as one stretch.
    verstreut = "Das Ding ist, wir haben gut gearbeitet, so sehe ich das."
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, verstreut), ich(10.3, 13.0, "Das ist gut so.")]) == set()
    # Too short to tell an echo from an answer.
    assert doppelte_ich_segmente([gegenueber(10.0, 14.0, "Ja, genau."), ich(10.1, 11.0, "Ja, genau.")]) == set()


def test_gegenueber_and_gemischte_segments_are_never_marked():
    segmente = [ich(10.0, 14.0, SATZ), gegenueber(10.2, 14.1, SATZ), gegenueber(10.3, 14.0, SATZ)]
    assert doppelte_ich_segmente(segmente) == {0}
    gemischt = [{"spur": "gemischt", "start": 10.0, "end": 14.0, "text": SATZ}] * 2
    assert doppelte_ich_segmente(gemischt) == set()


def test_doppelte_ich_segmente_stay_stored_and_are_marked_in_the_api(tmp_path):
    segments = {
        "eigene-00000.wav": (Segment(0.0, 2.0, "Hallo zusammen."), Segment(5.1, 8.0, SATZ)),
        "gegenueber-00000.wav": (Segment(0.0, 3.0, SATZ),),
    }
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=segments.__getitem__))
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, LANG).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 5.0, GEGENUEBER[0]).status_code == 202
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    stored = app.state.database.execute(
        """SELECT t.sprecher, t.text FROM transkript_segmente t JOIN transkripte k
           ON k.id = t.transkript_id WHERE k.besprechung_id = ? ORDER BY t.position""",
        (besprechung_id,),
    ).fetchall()
    assert [tuple(row) for row in stored] == [
        ("Ich", "Hallo zusammen."),
        ("Gegenüber", SATZ),
        ("Ich", SATZ),
    ]
    assert zeilen(app.state.database, besprechung_id)["abschnitt_segmente"] == 3
    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    assert [(s["sprecher"], s["doppelt"]) for s in transkript["segmente"]] == [
        ("Ich", False),
        ("Gegenüber", False),
        ("Ich", True),
    ]


def test_doppelte_are_found_once_per_transkript(tmp_path, monkeypatch):
    aufrufe = []
    finden = besprechung_modul.doppelte_ich_segmente
    monkeypatch.setattr(
        besprechung_modul,
        "doppelte_ich_segmente",
        lambda segmente: aufrufe.append(len(segmente)) or finden(segmente),
    )
    segments = {
        "eigene-00000.wav": (Segment(0.1, 3.0, SATZ),),
        "gegenueber-00000.wav": (Segment(0.0, 3.0, SATZ),),
    }
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=segments.__getitem__))
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0]).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0]).status_code == 202
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    for _ in range(3):
        transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
        assert [s["doppelt"] for s in transkript["segmente"]] == [False, True]
    assert aufrufe == [2]  # a stored Transkript never changes
    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204


def test_doppelte_ich_segmente_of_a_two_hour_besprechung_are_quick():
    # 2 h of long segments in both Spuren that overlap all the time but differ.
    zufall = random.Random(2)
    woerter = (
        "das ist ein wir sollten angebot morgen schicken quartal umsatz prozent markt "
        "entwicklung test release freitag montag denke weil noch fehlt gut also ja genau"
    ).split()
    segmente = []
    for i in range(360):
        start = i * 20.0
        segmente.append(gegenueber(start, start + 20.0, " ".join(zufall.choices(woerter, k=50))))
        segmente.append(ich(start + 0.3, start + 20.2, " ".join(zufall.choices(woerter, k=50))))
    begonnen = time.perf_counter()
    assert doppelte_ich_segmente(segmente) == set()
    assert time.perf_counter() - begonnen < 3.0  # about 0.2 s; generous for slow machines


# -- Unsichere segments ------------------------------------------------------------


def test_a_loop_of_the_same_text_in_one_spur_is_unsicher_from_its_second_segment():
    # Without any confidence values, as in a Transkript stored before they were.
    schleife = [
        ich(1.0, 2.0, "Danke."),
        gegenueber(1.5, 3.0, "Gern geschehen."),
        ich(2.0, 3.0, "danke"),  # case and punctuation do not count
        ich(3.0, 4.0, "Danke …"),  # nor ellipses
        gegenueber(3.5, 4.0, "Danke."),  # another Spur: neither part of the loop nor breaking it
        ich(4.0, 5.0, "Danke..."),
    ]
    assert unsichere_segmente(schleife) == {2, 3, 5}
    untertitel = "Untertitel im Auftrag des ZDF."
    gemischt = [{"spur": "gemischt", "start": float(i), "end": i + 1.0, "text": untertitel} for i in range(3)]
    assert unsichere_segmente(gemischt) == {1, 2}


def test_a_repetition_shorter_than_a_loop_or_broken_by_another_text_stays():
    assert unsichere_segmente([ich(1.0, 2.0, "Danke."), ich(2.0, 3.0, "Danke.")]) == set()
    unterbrochen = [
        ich(1.0, 2.0, "Danke."),
        ich(2.0, 3.0, "Danke."),
        ich(3.0, 4.0, "Bitte."),
        ich(4.0, 5.0, "Danke."),
    ]
    assert unsichere_segmente(unterbrochen) == set()
    # The same text in both Spuren is a matter of the doppelte Ich segments, not a loop.
    beide = [ich(1.0, 2.0, "Danke."), gegenueber(1.1, 2.0, "Danke."), gegenueber(2.0, 3.0, "Danke.")]
    assert unsichere_segmente(beide) == set()


def mit(segment, **werte):
    return {**segment, **werte}


def test_a_segment_whose_text_repeats_itself_is_unsicher():
    satz = ich(1.0, 4.0, SATZ)
    assert unsichere_segmente([mit(satz, compression_ratio=2.41)]) == {0}
    assert unsichere_segmente([mit(satz, compression_ratio=2.4)]) == set()  # the threshold itself stays
    assert unsichere_segmente([mit(satz, compression_ratio=None), satz]) == set()


def test_a_segment_without_speech_is_unsicher_only_when_the_recognition_is_unsure_too():
    satz = ich(1.0, 4.0, SATZ)
    assert unsichere_segmente([mit(satz, no_speech_prob=0.7, avg_logprob=-1.2)]) == {0}
    # One of both is not enough: faster-whisper keeps such a segment, too.
    assert unsichere_segmente([mit(satz, no_speech_prob=0.7, avg_logprob=-0.4)]) == set()
    assert unsichere_segmente([mit(satz, no_speech_prob=0.3, avg_logprob=-1.2)]) == set()
    assert unsichere_segmente([mit(satz, no_speech_prob=0.6, avg_logprob=-1.2)]) == set()
    assert unsichere_segmente([mit(satz, no_speech_prob=0.7, avg_logprob=None)]) == set()


def test_a_segment_that_starts_after_the_end_of_its_abschnitt_is_unsicher():
    assert unsichere_segmente([mit(ich(60.5, 62.0, SATZ), abschnitt_ende=60.0)]) == {0}
    # Reaching beyond the end, or starting right at it, is no reason.
    assert unsichere_segmente([mit(ich(58.0, 62.0, SATZ), abschnitt_ende=60.0)]) == set()
    assert unsichere_segmente([mit(ich(60.0, 62.0, SATZ), abschnitt_ende=60.0)]) == set()
    # Without an envelope (not WAV) the end is unknown.
    assert unsichere_segmente([mit(ich(60.5, 62.0, SATZ), abschnitt_ende=None)]) == set()


def test_an_unsicheres_segment_is_never_doppelt_nor_makes_an_ich_segment_doppelt():
    # The Gegenüber segment is made up: the Ich segment it would duplicate stays.
    segmente = [mit(gegenueber(10.0, 14.0, SATZ), compression_ratio=3.0), ich(10.3, 14.2, SATZ)]
    assert markieren(segmente) == ({0}, set())
    # An Ich segment that is unsicher and an echo counts only as unsicher.
    segmente = [gegenueber(10.0, 14.0, SATZ), mit(ich(10.3, 14.2, SATZ), compression_ratio=3.0)]
    assert markieren(segmente) == ({1}, set())
    # Counter-check: without the reason both rules see the echo.
    assert markieren([gegenueber(10.0, 14.0, SATZ), ich(10.3, 14.2, SATZ)]) == (set(), {1})


# 0.2 s of audio per Abschnitt (EIGENE, GEGENUEBER); confidence values as speaches reports them.
UNSICHER_SEGMENTS = {
    "eigene-00000.wav": (
        Segment(0.0, 0.5, "Reicht über das Ende.", avg_logprob=-0.2, compression_ratio=1.2, no_speech_prob=0.01),
        Segment(0.3, 1.0, "Beginnt nach dem Ende."),
    ),
    "gegenueber-00000.wav": (
        Segment(0.0, 0.1, "Ja ja ja ja ja ja ja ja ja ja.", compression_ratio=3.1),
        Segment(0.1, 0.2, "Hm.", avg_logprob=-1.4, no_speech_prob=0.9),
    ),
}


def test_unsichere_segmente_stay_stored_and_are_marked_in_the_api_and_live(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=UNSICHER_SEGMENTS.__getitem__))
    pipeline = app.state.besprechungen
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE[0]).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, GEGENUEBER[0]).status_code == 202
    pipeline.wait_idle()
    live = pipeline.live_transkript(besprechung_id)["segmente"]
    assert [(s["text"], s["unsicher"]) for s in live] == [
        ("Reicht über das Ende.", False),
        ("Ja ja ja ja ja ja ja ja ja ja.", True),
        ("Hm.", True),
        ("Beginnt nach dem Ende.", True),
    ]
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    pipeline.wait_idle()

    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    assert transkript["segmente"] == live
    assert set(transkript["segmente"][0]) == {"spur", "sprecher", "start", "end", "text", "doppelt", "unsicher"}
    db = app.state.database
    gespeichert = db.execute(
        """SELECT t.text, t.avg_logprob, t.compression_ratio, t.no_speech_prob
           FROM transkript_segmente t JOIN transkripte k ON k.id = t.transkript_id
           WHERE k.besprechung_id = ? ORDER BY t.position""",
        (besprechung_id,),
    ).fetchall()
    assert [tuple(row) for row in gespeichert] == [
        ("Reicht über das Ende.", -0.2, 1.2, 0.01),
        ("Ja ja ja ja ja ja ja ja ja ja.", None, 3.1, None),
        ("Hm.", -1.4, None, 0.9),
        ("Beginnt nach dem Ende.", None, None, None),
    ]
    assert db.execute(
        "SELECT COUNT(*) FROM abschnitt_segmente WHERE compression_ratio = 3.1"
    ).fetchone()[0] == 1


def test_unsichere_are_found_once_per_transkript_and_the_doppelte_among_the_others(tmp_path, monkeypatch):
    aufrufe = []
    finden = besprechung_modul.unsichere_segmente
    monkeypatch.setattr(
        besprechung_modul,
        "unsichere_segmente",
        lambda segmente: aufrufe.append(len(segmente)) or finden(segmente),
    )
    # The Gegenüber says the sentence once, the recognition loops on the echo.
    segments = {
        "eigene-00000.wav": (Segment(0.1, 3.0, SATZ), Segment(3.0, 4.0, SATZ), Segment(4.0, 5.0, SATZ)),
        "gegenueber-00000.wav": (Segment(0.0, 3.0, SATZ),),
    }
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=segments.__getitem__))
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, LANG).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, LANG).status_code == 202
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    for _ in range(3):
        transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
        assert [(s["spur"], s["doppelt"], s["unsicher"]) for s in transkript["segmente"]] == [
            ("gegenueber", False, False),
            ("eigene", True, False),
            ("eigene", False, True),
            ("eigene", False, True),
        ]
    assert aufrufe == [4]  # a stored Transkript never changes
    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204
    assert app.state.besprechungen._unsichere == {}


# The tables as they were before the confidence values were stored.
ALTES_SCHEMA = _SCHEMA.replace(",\n    avg_logprob REAL,\n    compression_ratio REAL,\n    no_speech_prob REAL", "")


def test_an_existing_database_gets_the_confidence_columns_and_its_transkripte_lose_their_loops(tmp_path):
    pfad = tmp_path / "data" / "engine.sqlite3"
    alt = open_database(pfad)
    alt.executescript(ALTES_SCHEMA)
    assert "avg_logprob" not in {row["name"] for row in alt.execute("PRAGMA table_info(transkript_segmente)")}
    besprechung_id = "0" * 32
    with alt:
        alt.execute("INSERT INTO users (id, name) VALUES (?, 'Standardbenutzer')", (DEFAULT_USER_ID,))
        alt.execute(
            "INSERT INTO besprechungen (id, user_id, status) VALUES (?, ?, 'fertig')",
            (besprechung_id, DEFAULT_USER_ID),
        )
        eigene = alt.execute(
            "INSERT INTO spuren (besprechung_id, art) VALUES (?, 'eigene')", (besprechung_id,)
        ).lastrowid
        gegenueber_spur = alt.execute(
            "INSERT INTO spuren (besprechung_id, art) VALUES (?, 'gegenueber')", (besprechung_id,)
        ).lastrowid
        transkript_id = alt.execute(
            "INSERT INTO transkripte (besprechung_id) VALUES (?)", (besprechung_id,)
        ).lastrowid
        alt.executemany(
            """INSERT INTO transkript_segmente (transkript_id, position, spur_id, sprecher, start, end, text)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (transkript_id, 0, eigene, "Ich", 1.0, 2.0, "Vielen Dank."),
                (transkript_id, 1, gegenueber_spur, "Gegenüber", 1.5, 3.0, "Gern."),
                (transkript_id, 2, eigene, "Ich", 2.0, 3.0, "Vielen Dank."),
                (transkript_id, 3, eigene, "Ich", 3.0, 4.0, "Vielen Dank!"),
            ],
        )
    alt.close()

    client, app = make_client(tmp_path, database_path=pfad)
    db = app.state.database
    for table in ("abschnitt_segmente", "transkript_segmente"):
        spalten = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        assert {"avg_logprob", "compression_ratio", "no_speech_prob"} <= spalten, table
    assert db.execute(
        """SELECT COUNT(*) FROM transkript_segmente
           WHERE avg_logprob IS NULL AND compression_ratio IS NULL AND no_speech_prob IS NULL"""
    ).fetchone()[0] == 4
    initialize_database(db)  # a second start changes nothing

    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    assert [(s["text"], s["unsicher"]) for s in transkript["segmente"]] == [
        ("Vielen Dank.", False),
        ("Gern.", False),
        ("Vielen Dank.", True),
        ("Vielen Dank!", True),
    ]
    assert db.execute("SELECT COUNT(*) FROM transkript_segmente").fetchone()[0] == 4  # nothing deleted


# -- Audio-Aufbewahrung --------------------------------------------------------


def fertig_mit_audio(tmp_path, tage=7):
    client, app = make_client(tmp_path, audio_aufbewahrung_tage=tage)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload_fixture(client, besprechung_id)
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()
    return client, app, besprechung_id, tmp_path / "data" / "audio" / besprechung_id


def fertig_am(app, besprechung_id) -> datetime:
    row = app.state.database.execute(
        "SELECT transkript_fertig_am FROM besprechungen WHERE id = ?", (besprechung_id,)
    ).fetchone()
    return datetime.strptime(row[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def test_audio_is_kept_until_the_retention_is_over(tmp_path):
    client, app, besprechung_id, audio_dir = fertig_mit_audio(tmp_path)
    pipeline = app.state.besprechungen
    fertig = fertig_am(app, besprechung_id)

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert sorted(path.name for path in audio_dir.iterdir()) == sorted(SEGMENTS)
    assert pipeline.audio_bis(besprechung_id) == (fertig + timedelta(days=7)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    with app.state.database_lock:
        pipeline.audio_aufraeumen(fertig + timedelta(days=7) - timedelta(seconds=1))
    assert audio_dir.exists()

    with app.state.database_lock:
        pipeline.audio_aufraeumen(fertig + timedelta(days=7))
    assert not audio_dir.exists()
    assert pipeline.audio_bis(besprechung_id) is None
    files = app.state.database.execute("SELECT datei FROM abschnitte").fetchall()
    assert [row["datei"] for row in files] == [None] * 4
    assert client.get(f"/api/besprechungen/{besprechung_id}/transkript").status_code == 200


def test_retention_of_zero_deletes_the_audio_at_once(tmp_path):
    client, app, besprechung_id, audio_dir = fertig_mit_audio(tmp_path, tage=0)

    assert not audio_dir.exists()
    assert app.state.besprechungen.audio_bis(besprechung_id) is None


def test_loeschen_and_abbrechen_delete_kept_audio_at_once(tmp_path):
    client, app, besprechung_id, audio_dir = fertig_mit_audio(tmp_path)
    assert audio_dir.exists()
    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204
    assert not audio_dir.exists()

    other = client.post("/api/besprechungen").json()["id"]
    upload(client, other, "eigene", 0, 0.0, EIGENE[0])
    app.state.besprechungen.wait_idle()
    assert client.post(f"/api/besprechungen/{other}/abbrechen").status_code == 200
    assert not (tmp_path / "data" / "audio" / other).exists()


def test_cleanup_on_start_removes_audio_past_retention_and_of_deleted_besprechungen(tmp_path):
    client, app, besprechung_id, audio_dir = fertig_mit_audio(tmp_path)
    fertig = fertig_am(app, besprechung_id)
    orphan = audio_dir.parent / uuid.uuid4().hex
    orphan.mkdir()
    (orphan / "eigene-00000.wav").write_bytes(b"x")
    pipeline = app.state.besprechungen

    def started(jetzt):
        neu = besprechung_modul.BesprechungPipeline(
            app.state.database, app.state.database_lock, FakeTranscriber(), audio_dir.parent,
            language="de", user_id=app.state.user_id, audio_aufbewahrung_tage=7,
            aufraeum_intervall=3600, clock=lambda: jetzt,
        )
        neu.start()
        neu.close()

    started(fertig + timedelta(days=6))
    assert audio_dir.exists() and not orphan.exists()
    started(fertig + timedelta(days=8))
    assert not audio_dir.exists()
    assert pipeline.audio_bis(besprechung_id) is None


def test_periodic_cleanup_runs_without_waiting_an_hour(tmp_path):
    client, app, besprechung_id, audio_dir = fertig_mit_audio(tmp_path)
    fertig = fertig_am(app, besprechung_id)
    jetzt = [fertig + timedelta(days=1)]
    neu = besprechung_modul.BesprechungPipeline(
        app.state.database, app.state.database_lock, FakeTranscriber(), audio_dir.parent,
        language="de", user_id=app.state.user_id, audio_aufbewahrung_tage=7,
        aufraeum_intervall=0.01, clock=lambda: jetzt[0],
    )
    neu.start()
    try:
        time.sleep(0.1)
        assert audio_dir.exists()
        jetzt[0] = fertig + timedelta(days=8)
        for _ in range(500):
            if not audio_dir.exists():
                break
            time.sleep(0.01)
        assert not audio_dir.exists()
    finally:
        neu.close()


def test_config_reads_audio_aufbewahrung_tage():
    assert EngineConfig.from_env({}).audio_aufbewahrung_tage == 7
    assert EngineConfig.from_env({"VOXA_AUDIO_AUFBEWAHRUNG_TAGE": "0"}).audio_aufbewahrung_tage == 0
    assert EngineConfig.from_env({"VOXA_AUDIO_AUFBEWAHRUNG_TAGE": "30"}).audio_aufbewahrung_tage == 30


# -- Neu transkribieren --------------------------------------------------------


class AnhaltenderTranscriber(FakeTranscriber):
    """Waits in each call until `weiter` is set, so a test can look at the state in between."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.weiter = threading.Event()
        self.weiter.set()
        self.wartet = threading.Event()

    def transcribe(self, audio, filename, *, language, prompt):
        self.wartet.set()
        assert self.weiter.wait(10)
        return super().transcribe(audio, filename, language=language, prompt=prompt)


def neu_fixture(tmp_path, texte, tage=7):
    """A `fertig` Besprechung of two 10 s Abschnitte whose segments come from `texte` (changeable)."""
    fake = AnhaltenderTranscriber(segments_for=lambda name: texte[name])
    client, app = make_client(tmp_path, fake, audio_aufbewahrung_tage=tage)
    besprechung_id = client.post("/api/besprechungen", json={"titel": "Abstimmung"}).json()["id"]
    assert upload(client, besprechung_id, "eigene", 0, 0.0, LANG).status_code == 202
    assert upload(client, besprechung_id, "gegenueber", 0, 0.0, LANG).status_code == 202
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    return client, app, fake, besprechung_id


def markiert(client, besprechung_id) -> list[tuple]:
    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    return [(s["sprecher"], s["text"], s["doppelt"], s["unsicher"]) for s in transkript["segmente"]]


def angehalten(fake):
    """The next transcription waits until `fake.weiter` is set again."""
    fake.weiter.clear()
    fake.wartet.clear()


ALT = {
    "eigene-00000.wav": (Segment(1.0, 3.0, "Wir treffen uns morgen früh."),),
    "gegenueber-00000.wav": (Segment(1.0, 3.0, "Wir treffen uns morgen früh."),),
}
NEU = {
    "eigene-00000.wav": (Segment(1.0, 3.0, "Ich nehme Kubernetes dafür."),),
    "gegenueber-00000.wav": (
        Segment(1.0, 3.0, "Wir treffen uns morgen früh."),
        Segment(12.0, 13.0, "Untertitel im Auftrag des ZDF."),  # after the 10 s of audio
    ),
}


def test_neu_transkribieren_replaces_the_transkript_with_current_fachbegriffe_and_marks(tmp_path):
    texte = dict(ALT)
    client, app, fake, besprechung_id = neu_fixture(tmp_path, texte)
    basis = f"/api/besprechungen/{besprechung_id}"
    # Reading the old Transkript caches its marks.
    assert markiert(client, besprechung_id) == [
        ("Ich", "Wir treffen uns morgen früh.", True, False),
        ("Gegenüber", "Wir treffen uns morgen früh.", False, False),
    ]
    client.put("/api/fachbegriffe", json={"fachbegriffe": ["Kubernetes", "Speaches"]})
    texte.update(NEU)
    with app.state.database_lock, app.state.database:
        app.state.database.execute(
            "UPDATE besprechungen SET transkript_fertig_am = '2026-01-01T00:00:00Z' WHERE id = ?",
            (besprechung_id,),
        )
    fake.calls.clear()

    response = client.post(f"{basis}/neu-transkribieren")
    assert response.status_code == 202
    assert response.json()["status"] == "wird_transkribiert"
    app.state.besprechungen.wait_idle()

    state = client.get(basis).json()
    assert state["status"] == "fertig" and state["fehlergrund"] is None
    assert state["titel"] == "Abstimmung"
    assert state["abschnitte_transkribiert"] == 2
    assert [call.prompt for call in fake.calls] == ["Kubernetes, Speaches"] * 2
    # The new Transkript with its own marks: the cached ones of the old Transkript are gone.
    assert markiert(client, besprechung_id) == [
        ("Ich", "Ich nehme Kubernetes dafür.", False, False),
        ("Gegenüber", "Wir treffen uns morgen früh.", False, False),
        ("Gegenüber", "Untertitel im Auftrag des ZDF.", False, True),
    ]
    with app.state.database_lock:
        assert app.state.database.execute("SELECT COUNT(*) FROM transkripte").fetchone()[0] == 1
    treffer = client.get("/api/besprechungen", params={"q": "Kubernetes"}).json()["besprechungen"]
    assert [b["id"] for b in treffer] == [besprechung_id]
    # The retention starts again with the new Transkript.
    assert state["transkript_fertig_am"] > "2026-01-01T00:00:00Z"
    assert app.state.besprechungen.audio_bis(besprechung_id) is not None


def test_neu_transkribieren_keeps_the_old_transkript_readable_and_the_audio_until_done(tmp_path):
    texte = dict(ALT)
    client, app, fake, besprechung_id = neu_fixture(tmp_path, texte)
    basis = f"/api/besprechungen/{besprechung_id}"
    pipeline = app.state.besprechungen
    alt = markiert(client, besprechung_id)
    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    texte.update(NEU)
    angehalten(fake)

    assert client.post(f"{basis}/neu-transkribieren").status_code == 202
    try:
        assert fake.wartet.wait(10)  # the worker hangs in the first Abschnitt
        state = client.get(basis).json()
        assert state["status"] == "wird_transkribiert"
        assert state["abschnitte_transkribiert"] == 0 and state["abschnitte_eingegangen"] == 2
        assert markiert(client, besprechung_id) == alt
        assert pipeline.live_transkript(besprechung_id)["segmente"] == []
        # A second request and Verwerfen are refused; the cleanup, far past the retention, keeps the audio.
        assert client.post(f"{basis}/neu-transkribieren").status_code == 409
        assert client.post(f"{basis}/abbrechen").status_code == 409
        with app.state.database_lock:
            pipeline.audio_aufraeumen(datetime.now(timezone.utc) + timedelta(days=365))
        assert sorted(path.name for path in audio_dir.iterdir()) == sorted(ALT)
    finally:
        fake.weiter.set()
    pipeline.wait_idle()

    assert client.get(basis).json()["status"] == "fertig"
    assert markiert(client, besprechung_id)[0][1] == "Ich nehme Kubernetes dafür."


def test_live_transkript_of_neu_transkribieren_is_not_the_one_of_the_first_run(tmp_path):
    texte = dict(ALT)
    client, app, fake, besprechung_id = neu_fixture(tmp_path, texte)
    pipeline = app.state.besprechungen
    # The live Transkript of the first run, cached under 2 transcribed Abschnitte.
    with app.state.database_lock, app.state.database:
        app.state.database.execute(
            "UPDATE besprechungen SET status = 'wird_transkribiert' WHERE id = ?", (besprechung_id,)
        )
    assert pipeline.live_transkript(besprechung_id)["abschnitte_transkribiert"] == 2
    with app.state.database_lock, app.state.database:
        app.state.database.execute(
            "UPDATE besprechungen SET status = 'fertig' WHERE id = ?", (besprechung_id,)
        )
    texte.update(NEU)

    assert client.post(f"/api/besprechungen/{besprechung_id}/neu-transkribieren").status_code == 202
    pipeline.wait_idle()
    with app.state.database_lock, app.state.database:
        app.state.database.execute(
            "UPDATE besprechungen SET status = 'wird_transkribiert' WHERE id = ?", (besprechung_id,)
        )
    # Again at 2 transcribed Abschnitte: the segments of the new run.
    live = pipeline.live_transkript(besprechung_id)
    assert live["abschnitte_transkribiert"] == 2
    assert live["segmente"][0]["text"] == "Ich nehme Kubernetes dafür."


def test_neu_transkribieren_is_refused_without_audio_or_unless_fertig(tmp_path):
    client, app, fake, besprechung_id = neu_fixture(tmp_path, dict(ALT), tage=0)
    response = client.post(f"/api/besprechungen/{besprechung_id}/neu-transkribieren")
    assert response.status_code == 409 and "Audio" in response.json()["detail"]

    laeuft = client.post("/api/besprechungen").json()["id"]
    upload(client, laeuft, "eigene", 0, 0.0, LANG)
    app.state.besprechungen.wait_idle()
    assert client.post(f"/api/besprechungen/{laeuft}/neu-transkribieren").status_code == 409
    client.post(f"/api/besprechungen/{laeuft}/abbrechen")
    assert client.post(f"/api/besprechungen/{laeuft}/neu-transkribieren").status_code == 409
    assert client.post(f"/api/besprechungen/{uuid.uuid4().hex}/neu-transkribieren").status_code == 404


def test_neu_transkribieren_after_the_retention_is_refused(tmp_path):
    client, app, fake, besprechung_id = neu_fixture(tmp_path, dict(ALT))
    with app.state.database_lock:
        app.state.besprechungen.audio_aufraeumen(datetime.now(timezone.utc) + timedelta(days=8))
    response = client.post(f"/api/besprechungen/{besprechung_id}/neu-transkribieren")
    assert response.status_code == 409


def test_failed_neu_transkribieren_keeps_the_old_transkript_and_says_why(tmp_path):
    texte = dict(ALT)
    client, app, fake, besprechung_id = neu_fixture(tmp_path, texte)
    basis = f"/api/besprechungen/{besprechung_id}"
    alt = markiert(client, besprechung_id)
    vorher = client.get(basis).json()
    texte.update(NEU)
    fake.reachable = False

    assert client.post(f"{basis}/neu-transkribieren").status_code == 202
    app.state.besprechungen.wait_idle()

    # Back to `fertig` with the old Transkript and its retention, the reason as a hint.
    state = client.get(basis).json()
    assert state["status"] == "fertig"
    assert "offline" in state["fehlergrund"]
    assert state["abschnitte_fehler"] == 2
    assert state["transkript_fertig_am"] == vorher["transkript_fertig_am"]
    assert markiert(client, besprechung_id) == alt
    assert app.state.besprechungen.audio_bis(besprechung_id) is not None

    # The audio is still there: it can be tried again.
    fake.reachable = True
    assert client.post(f"{basis}/neu-transkribieren").status_code == 202
    app.state.besprechungen.wait_idle()
    state = client.get(basis).json()
    assert state["status"] == "fertig" and state["fehlergrund"] is None
    assert markiert(client, besprechung_id)[0][1] == "Ich nehme Kubernetes dafür."


def test_loeschen_during_neu_transkribieren_deletes_everything(tmp_path):
    client, app, fake, besprechung_id = neu_fixture(tmp_path, dict(ALT))
    angehalten(fake)
    assert client.post(f"/api/besprechungen/{besprechung_id}/neu-transkribieren").status_code == 202
    try:
        assert fake.wartet.wait(10)
        assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204
    finally:
        fake.weiter.set()
    app.state.besprechungen.wait_idle()

    assert client.get(f"/api/besprechungen/{besprechung_id}").status_code == 404
    assert not (tmp_path / "data" / "audio" / besprechung_id).exists()
    with app.state.database_lock:
        for table in ("transkripte", "transkript_segmente", "abschnitte", "abschnitt_segmente"):
            assert app.state.database.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_neu_transkribieren_resumes_after_a_restart(tmp_path):
    texte = dict(ALT)
    client, app, fake, besprechung_id = neu_fixture(tmp_path, texte)
    pipeline = app.state.besprechungen
    texte.update(NEU)
    pipeline.close()  # the engine stops before the worker takes the jobs
    pipeline.neu_transkribieren(besprechung_id)

    neu = besprechung_modul.BesprechungPipeline(
        app.state.database, app.state.database_lock, FakeTranscriber(segments_for=texte.__getitem__),
        tmp_path / "data" / "audio", language="de", user_id=app.state.user_id,
        audio_aufbewahrung_tage=7,
    )
    neu.start()
    try:
        neu.wait_idle()
        assert neu.abrufen(besprechung_id)["status"] == "fertig"
        assert neu.transkript(besprechung_id)["segmente"][0]["text"] == "Ich nehme Kubernetes dafür."
    finally:
        neu.close()
