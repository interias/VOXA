from __future__ import annotations

import json
import re
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

import voxa_engine.hochladen as hochladen_modul
from voxa_engine.app import create_app
from voxa_engine.config import EngineConfig
from voxa_engine.transcriber import FakeTranscriber, Segment

DAUER = 2.5


def segments_for(filename: str) -> tuple[Segment, ...]:
    nummer = int(re.search(r"(\d{5})", filename).group(1))
    return (Segment(0.1, 0.6, f"Satz {nummer}."),)


@pytest.fixture(scope="module")
def aufnahmen(tmp_path_factory) -> dict[str, bytes]:
    """Synthetic recordings made by ffmpeg from a sine: WAV, M4A (AAC), OGG (Opus, as WhatsApp) and MP4 with video."""
    directory = tmp_path_factory.mktemp("aufnahmen")
    sine = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={DAUER}"]
    commands = {
        ".wav": sine + ["-ar", "44100", "-ac", "2"],
        ".m4a": sine + ["-c:a", "aac"],
        ".ogg": sine + ["-c:a", "libopus"],
        ".mp4": ["-f", "lavfi", "-i", f"color=c=black:s=64x64:d={DAUER}"]
        + sine
        + ["-c:v", "mpeg4", "-c:a", "aac", "-shortest"],
    }
    files = {}
    for endung, args in commands.items():
        target = directory / f"aufnahme{endung}"
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args, str(target)],
            check=True,
        )
        files[endung] = target.read_bytes()
    return files


def make_client(tmp_path, **overrides):
    overrides.setdefault("audio_aufbewahrung_tage", 0)  # tests of the retention set it
    config = EngineConfig(database_path=tmp_path / "data" / "engine.sqlite3", **overrides)
    app = create_app(config, FakeTranscriber(segments_for=segments_for))
    app.state.hochladen.abschnitt_sekunden = 1
    return TestClient(app, base_url="http://127.0.0.1"), app


def anlegen(client, titel="Hochgeladen") -> str:
    return client.post(
        "/api/besprechungen", json={"titel": titel, "spuren": ["gemischt"]}
    ).json()["id"]


def hochladen(client, besprechung_id, audio, dateiname):
    return client.put(
        f"/api/besprechungen/{besprechung_id}/datei",
        params={"dateiname": dateiname},
        content=audio,
    )


def fertig_warten(app, besprechung_id):
    app.state.hochladen.warten(besprechung_id, 30)
    app.state.besprechungen.wait_idle()


class HaengendesFfmpeg:
    """Stands in for ffmpeg: a real process that never finishes on its own."""

    def __init__(self):
        self.gestartet = threading.Event()
        self.prozess = None

    def __call__(self, command, **kwargs):
        self.prozess = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"], **kwargs
        )
        self.gestartet.set()
        return self.prozess


@pytest.mark.parametrize("endung", [".mp4", ".wav", ".m4a", ".ogg"])
def test_upload_becomes_gemischte_spur_with_one_column(tmp_path, aufnahmen, endung):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)

    response = hochladen(client, besprechung_id, aufnahmen[endung], f"Teams Termin{endung}")

    assert response.status_code == 202
    assert response.json()["umwandlung"]["status"] in ("laeuft", "fertig")
    assert response.json()["umwandlung"]["sekunden_gesamt"] == pytest.approx(DAUER, abs=0.1)
    fertig_warten(app, besprechung_id)

    besprechung = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert besprechung["status"] == "fertig"
    assert besprechung["umwandlung"]["status"] == "fertig"
    assert besprechung["abschnitte_eingegangen"] == 3  # 1 s Abschnitte of 2.5 s
    assert besprechung["dauer_sekunden"] == pytest.approx(DAUER, abs=0.1)

    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    segmente = transkript["segmente"]
    assert [s["text"] for s in segmente] == ["Satz 0.", "Satz 1.", "Satz 2."]
    assert {(s["spur"], s["sprecher"]) for s in segmente} == {("gemischt", None)}
    assert [s["start"] for s in segmente] == pytest.approx([0.1, 1.1, 2.1], abs=0.05)

    wellenform = client.get(f"/api/besprechungen/{besprechung_id}/wellenform").json()
    assert [spur["spur"] for spur in wellenform["spuren"]] == ["gemischt"]
    assert max(wellenform["spuren"][0]["werte"]) > 0

    # Original, Umwandlung and Abschnitte are gone once the Transkript is done.
    assert not (app.state.config.audio_dir / besprechung_id).exists()

    page = client.get(f"/besprechungen/{besprechung_id}").text
    assert "transkript transkript--eine" in page and "GEGENÜBER" not in page
    assert "Audio gelöscht" in page


def test_rejected_format_and_wrong_besprechung(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)

    response = hochladen(client, besprechung_id, b"ID3 not allowed", "lied.mp3")
    assert response.status_code == 400
    assert response.json()["detail"] == "Nur MP4-, WAV-, M4A- und OGG-Dateien können hochgeladen werden."
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "laeuft"
    assert not (app.state.config.audio_dir / besprechung_id).exists()

    aufgenommen = client.post("/api/besprechungen").json()["id"]
    assert hochladen(client, aufgenommen, aufnahmen[".wav"], "a.wav").status_code == 409
    assert hochladen(client, "unbekannt", aufnahmen[".wav"], "a.wav").status_code == 404


def test_broken_file_sets_fehler_and_deletes_it(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)

    response = hochladen(client, besprechung_id, b"\x00\x01kein Video" * 100, "kaputt.mp4")

    assert response.status_code == 400
    assert "beschädigt" in response.json()["detail"]
    besprechung = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert besprechung["status"] == "fehler"
    assert besprechung["fehlergrund"] == response.json()["detail"]
    assert besprechung["umwandlung"]["status"] == "fehler"
    assert not (app.state.config.audio_dir / besprechung_id).exists()
    page = client.get(f"/besprechungen/{besprechung_id}").text
    assert "Die hochgeladene Datei ist gelöscht" in page

    # A file without a Tonspur is refused the same way.
    leer_id = anlegen(client)
    assert hochladen(client, leer_id, b"", "leer.wav").status_code == 400
    assert client.get(f"/api/besprechungen/{leer_id}").json()["fehlergrund"] == "Die Datei ist leer."


def test_missing_ffmpeg_sets_fehler(tmp_path, aufnahmen):
    client, app = make_client(tmp_path, ffmpeg="voxa-ffmpeg-fehlt")
    besprechung_id = anlegen(client)

    assert hochladen(client, besprechung_id, aufnahmen[".wav"], "a.wav").status_code == 202
    fertig_warten(app, besprechung_id)

    besprechung = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert besprechung["status"] == "fehler"
    assert besprechung["fehlergrund"] == "ffmpeg ist nicht verfügbar (voxa-ffmpeg-fehlt)."
    assert not (app.state.config.audio_dir / besprechung_id).exists()


def test_abbrechen_during_umwandlung_stops_ffmpeg_and_deletes_everything(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    ffmpeg = HaengendesFfmpeg()
    app.state.hochladen.prozess_starten = ffmpeg
    besprechung_id = anlegen(client)

    assert hochladen(client, besprechung_id, aufnahmen[".mp4"], "a.mp4").status_code == 202
    assert ffmpeg.gestartet.wait(10)
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["umwandlung"]["status"] == "laeuft"
    # The Transkript cannot be queued while the file is still being converted.
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 409

    response = client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")

    assert response.status_code == 200
    assert response.json()["status"] == "abgebrochen"
    assert response.json()["umwandlung"]["status"] == "abgebrochen"
    assert ffmpeg.prozess.poll() is not None  # killed, not left running
    app.state.hochladen.warten(besprechung_id, 10)
    assert besprechung_id not in app.state.hochladen._threads  # ended and forgotten
    assert besprechung_id not in app.state.hochladen._umwandlungen
    assert not (app.state.config.audio_dir / besprechung_id).exists()
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["abschnitte_eingegangen"] == 0


def test_abbrechen_during_ffprobe_deletes_everything(tmp_path, aufnahmen, monkeypatch):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)
    audiodauer = hochladen_modul.audiodauer

    def abbrechen_waehrend_ffprobe(ffprobe, pfad):
        client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")
        return audiodauer(ffprobe, pfad)

    monkeypatch.setattr(hochladen_modul, "audiodauer", abbrechen_waehrend_ffprobe)

    response = hochladen(client, besprechung_id, aufnahmen[".wav"], "a.wav")

    assert response.status_code == 202
    assert response.json()["status"] == "abgebrochen"
    assert response.json()["umwandlung"]["status"] == "abgebrochen"
    assert besprechung_id not in app.state.hochladen._threads
    assert not (app.state.config.audio_dir / besprechung_id).exists()


def test_no_abschnitte_from_outside_into_an_upload(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    ffmpeg = HaengendesFfmpeg()
    app.state.hochladen.prozess_starten = ffmpeg
    besprechung_id = anlegen(client)
    assert hochladen(client, besprechung_id, aufnahmen[".wav"], "a.wav").status_code == 202
    assert ffmpeg.gestartet.wait(10)

    response = client.put(
        f"/api/besprechungen/{besprechung_id}/spuren/gemischt/abschnitte/0",
        files={"file": ("abschnitt.wav", aufnahmen[".wav"])},
        data={"start_seconds": "0"},
    )

    assert response.status_code == 409
    assert client.post(f"/api/besprechungen/{besprechung_id}/abbrechen").status_code == 200
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["abschnitte_eingegangen"] == 0


def test_shutdown_stops_ffmpeg_and_sets_fehler(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    ffmpeg = HaengendesFfmpeg()
    app.state.hochladen.prozess_starten = ffmpeg
    with client:
        besprechung_id = anlegen(client)
        assert hochladen(client, besprechung_id, aufnahmen[".mp4"], "a.mp4").status_code == 202
        assert ffmpeg.gestartet.wait(10)

    assert ffmpeg.prozess.poll() is not None
    restarted = TestClient(create_app(app.state.config, FakeTranscriber(segments_for=segments_for)), base_url="http://127.0.0.1")
    besprechung = restarted.get(f"/api/besprechungen/{besprechung_id}").json()
    assert besprechung["status"] == "fehler"
    assert "Neustart" in besprechung["fehlergrund"]
    assert not (app.state.config.audio_dir / besprechung_id).exists()


def test_status_sse_reports_umwandlung_progress(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)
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

    assert hochladen(client, besprechung_id, aufnahmen[".m4a"], "a.m4a").status_code == 202
    fertig_warten(app, besprechung_id)
    reader.join(10)
    assert not reader.is_alive()

    blocks = [b for b in result["response"].text.split("\n\n") if b.strip()]
    events = [json.loads(block.split("data: ", 1)[1]) for block in blocks]
    umwandlung = [event["umwandlung"] for event in events]
    assert umwandlung[0] is None
    assert umwandlung[1]["status"] == "wartet"
    laeuft = [u for u in umwandlung if u and u["status"] == "laeuft"]
    assert laeuft and laeuft[0]["sekunden_gesamt"] == pytest.approx(DAUER, abs=0.1)
    verarbeitet = [u["sekunden_verarbeitet"] for u in umwandlung if u]
    assert verarbeitet == sorted(verarbeitet) and verarbeitet[-1] == laeuft[0]["sekunden_gesamt"]
    assert events[-1]["status"] == "fertig" and umwandlung[-1]["status"] == "fertig"


def test_upload_interrupted_by_restart_becomes_fehler(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)
    directory = app.state.config.audio_dir / besprechung_id
    directory.mkdir(parents=True)
    (directory / "original.mp4").write_bytes(b"halb")

    restarted = TestClient(
        create_app(app.state.config, FakeTranscriber(segments_for=segments_for)),
        base_url="http://127.0.0.1",
    )

    besprechung = restarted.get(f"/api/besprechungen/{besprechung_id}").json()
    assert besprechung["status"] == "fehler"
    assert "Neustart" in besprechung["fehlergrund"]
    assert not directory.exists()


def test_config_reads_ffmpeg_paths():
    assert EngineConfig.from_env({}).ffmpeg == "ffmpeg"
    config = EngineConfig.from_env({"VOXA_FFMPEG": "/opt/ffmpeg", "VOXA_FFPROBE": "/opt/ffprobe"})
    assert (config.ffmpeg, config.ffprobe) == ("/opt/ffmpeg", "/opt/ffprobe")


def test_hochladen_page_and_status_text(tmp_path):
    client, _ = make_client(tmp_path)
    page = client.get("/hochladen").text
    nav = re.search(r'<nav class="hauptnavigation".*?</nav>', page, re.S).group()
    assert re.findall(r">([^<]+)</a>", nav) == ["Besprechungen", "Hochladen", "Fachbegriffe", "Diagnose"]
    assert '<a href="/hochladen" aria-current="page">' in nav
    assert 'accept=".mp4,.wav,.m4a,.ogg' in page
    assert "data-abbrechen" in page and "Zum Transkript" in page

    besprechung_id = anlegen(client, "Upload läuft")
    detail = client.get(f"/besprechungen/{besprechung_id}").text
    assert "Wird hochgeladen" in detail and "Wird aufgenommen" not in detail
    assert "punkt--rec" not in detail


def test_loeschen_during_umwandlung_stops_ffmpeg_and_deletes_everything(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    ffmpeg = HaengendesFfmpeg()
    app.state.hochladen.prozess_starten = ffmpeg
    besprechung_id = anlegen(client)
    assert hochladen(client, besprechung_id, aufnahmen[".mp4"], "a.mp4").status_code == 202
    assert ffmpeg.gestartet.wait(10)

    assert client.delete(f"/api/besprechungen/{besprechung_id}").status_code == 204

    assert ffmpeg.prozess.poll() is not None  # killed, not left running
    app.state.hochladen.warten(besprechung_id, 10)
    assert besprechung_id not in app.state.hochladen._threads  # ended and forgotten
    assert besprechung_id not in app.state.hochladen._umwandlungen
    assert not (app.state.config.audio_dir / besprechung_id).exists()
    assert client.get(f"/api/besprechungen/{besprechung_id}").status_code == 404
    count = app.state.database.execute("SELECT COUNT(*) FROM besprechungen").fetchone()[0]
    assert count == 0


def test_failed_upload_page_has_no_erneut_transkribieren(tmp_path, aufnahmen):
    # #18: nothing left to transcribe, so no button that would end in an empty Transkript.
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)
    assert hochladen(client, besprechung_id, b"kein audio", "kaputt.wav").status_code == 400

    page = client.get(f"/besprechungen/{besprechung_id}").text
    assert "Die hochgeladene Datei ist gelöscht" in page
    assert "Erneut transkribieren" not in page and "data-erneut" not in page
    assert "Das Audio bleibt erhalten" not in page
    assert client.post(f"/api/besprechungen/{besprechung_id}/beenden").status_code == 409


def test_finished_umwandlung_is_forgotten(tmp_path, aufnahmen):
    client, app = make_client(tmp_path)
    besprechung_id = anlegen(client)
    assert hochladen(client, besprechung_id, aufnahmen[".wav"], "a.wav").status_code == 202
    fertig_warten(app, besprechung_id)

    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["status"] == "fertig"
    assert besprechung_id not in app.state.hochladen._threads
    assert besprechung_id not in app.state.hochladen._umwandlungen


def test_upload_keeps_its_abschnitt_files_but_not_the_original(tmp_path, aufnahmen):
    client, app = make_client(tmp_path, audio_aufbewahrung_tage=7)
    besprechung_id = anlegen(client)

    assert hochladen(client, besprechung_id, aufnahmen[".wav"], "Teams Termin.wav").status_code == 202
    fertig_warten(app, besprechung_id)

    verzeichnis = app.state.config.audio_dir / besprechung_id
    assert sorted(path.name for path in verzeichnis.iterdir()) == [
        "gemischt-00000.wav", "gemischt-00001.wav", "gemischt-00002.wav",
    ]
    page = client.get(f"/besprechungen/{besprechung_id}").text
    assert "Audio bis " in page and "aufbewahrt" in page


def test_upload_is_transcribed_again_from_its_abschnitt_files(tmp_path, aufnahmen):
    client, app = make_client(tmp_path, audio_aufbewahrung_tage=7)
    besprechung_id = anlegen(client, "Teams Termin")
    assert hochladen(client, besprechung_id, aufnahmen[".wav"], "aufnahme.wav").status_code == 202
    fertig_warten(app, besprechung_id)
    namen = ["gemischt-00000.wav", "gemischt-00001.wav", "gemischt-00002.wav"]
    with app.state.database_lock:
        dateien = app.state.database.execute("SELECT datei FROM abschnitte ORDER BY nummer").fetchall()
    assert [row["datei"] for row in dateien] == namen  # still there after the first Transkript
    assert f'data-aktion="/api/besprechungen/{besprechung_id}/neu-transkribieren"' in client.get(
        f"/besprechungen/{besprechung_id}"
    ).text
    fake = app.state.transcriber
    fake.calls.clear()

    assert client.post(f"/api/besprechungen/{besprechung_id}/neu-transkribieren").status_code == 202
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fertig" and state["titel"] == "Teams Termin"
    assert [call.filename for call in fake.calls] == namen
    transkript = client.get(f"/api/besprechungen/{besprechung_id}/transkript").json()
    assert [s["text"] for s in transkript["segmente"]] == ["Satz 0.", "Satz 1.", "Satz 2."]
