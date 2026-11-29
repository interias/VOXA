from __future__ import annotations

import hashlib
import html
import io
import json
import math
import re
import shutil
import subprocess
import wave
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from voxa_engine.app import create_app
from voxa_engine.config import EngineConfig
from voxa_engine.huellkurve import berechne_huellkurve
from voxa_engine.transcriber import FakeTranscriber, Segment
from voxa_engine.web import seiten
from voxa_engine.web.export import aeusserungen, datum_text, lokale_zeit, sichtbare_aeusserungen


def tone_wav(seconds: float, rate: int = 8000, amplitude: int = 16384, *, width: int = 2, channels: int = 1) -> bytes:
    """Synthetic PCM WAV with a constant-level sine."""
    full = 1 << (8 * width - 1)
    frames = bytearray()
    for i in range(int(seconds * rate)):
        value = int(amplitude / 32768 * (full - 1) * math.sin(2 * math.pi * 200 * i / rate))
        if width == 1:
            sample = bytes([value + 128])
        else:
            sample = value.to_bytes(width, "little", signed=True)
        frames += sample * channels
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(width)
        wav_file.setframerate(rate)
        wav_file.writeframes(bytes(frames))
    return buffer.getvalue()


# Eigene Spur: 2 s from 0 s; Gegenüber-Spur: 1 s from 3 s -> Dauer 4 s.
EIGENE = tone_wav(2.0)
GEGENUEBER = tone_wav(1.0)
# Long enough for the segments below: one that starts after the end of its
# Abschnitt is unsicher and hidden. From 3 s the Gegenüber-Spur ends at 8 s.
EIGENE_LANG = tone_wav(66.0, rate=1000)
GEGENUEBER_LANG = tone_wav(5.0, rate=1000)

SEGMENTS = {
    "eigene-00000.wav": (Segment(0.2, 1.5, "Hallo zusammen."), Segment(65.0, 66.0, "Gut, danke.")),
    "gegenueber-00000.wav": (Segment(0.5, 0.9, "Hallo, wie geht es?"),),
    "gemischt-00000.wav": (Segment(1.0, 2.0, "Erster Satz."), Segment(3.0, 4.0, "Zweiter Satz.")),
    "eigene-00000.mp3": (Segment(0.0, 1.0, "Ohne Hüllkurve."),),
}


def make_client(tmp_path, transcriber=None, **overrides):
    overrides.setdefault("audio_aufbewahrung_tage", 0)  # tests of the retention set it
    config = EngineConfig(
        database_path=tmp_path / "data" / "engine.sqlite3",
        vocabulary=("Kubernetes", "VOXA"),
        **overrides,
    )
    app = create_app(config, transcriber or FakeTranscriber(segments_for=SEGMENTS.__getitem__))
    return TestClient(app, base_url="http://127.0.0.1"), app


def upload(client, besprechung_id, spur, nummer, start_seconds, audio, filename=None):
    return client.put(
        f"/api/besprechungen/{besprechung_id}/spuren/{spur}/abschnitte/{nummer}",
        data={"start_seconds": str(start_seconds)},
        files={"file": (filename or f"{spur}.wav", audio, "audio/wav")},
    )


def fertige_besprechung(client, app, titel="Abstimmung Release") -> dict:
    besprechung = client.post("/api/besprechungen", json={"titel": titel}).json()
    assert upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG).status_code == 202
    assert upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG).status_code == 202
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    return client.get(f"/api/besprechungen/{besprechung['id']}").json()


def gemischte_besprechung(client, app) -> dict:
    besprechung = client.post("/api/besprechungen", json={"titel": "Interview", "spuren": ["gemischt"]}).json()
    assert upload(client, besprechung["id"], "gemischt", 0, 0.0, EIGENE_LANG).status_code == 202
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    return client.get(f"/api/besprechungen/{besprechung['id']}").json()


# -- Hüllkurve and Dauer -------------------------------------------------------


def test_huellkurve_of_synthetic_wavs():
    huellkurve = berechne_huellkurve(tone_wav(1.2, amplitude=16384))
    assert huellkurve.schritt == 0.5
    assert huellkurve.dauer == 1.2
    assert len(huellkurve.werte) == 3
    assert all(abs(value - 0.5) < 0.01 for value in huellkurve.werte)

    # 8, 24 and 32 bit, stereo: same level.
    for width, channels in ((1, 1), (3, 2), (4, 1)):
        other = berechne_huellkurve(tone_wav(1.0, amplitude=16384, width=width, channels=channels))
        assert other.dauer == 1.0
        assert all(abs(value - 0.5) < 0.02 for value in other.werte), (width, channels, other.werte)

    assert berechne_huellkurve(tone_wav(0.6, amplitude=0)).werte == (0.0, 0.0)
    assert berechne_huellkurve(b"ID3 kein WAV") is None


def test_huellkurve_is_stored_before_the_audio_is_deleted_and_gives_the_dauer(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE)
    upload(client, besprechung_id, "gegenueber", 0, 3.0, GEGENUEBER)
    app.state.besprechungen.wait_idle()

    audio_dir = tmp_path / "data" / "audio" / besprechung_id
    assert len(list(audio_dir.iterdir())) == 2  # audio still there ...
    db = app.state.database
    assert db.execute("SELECT COUNT(*) FROM abschnitt_huellkurven").fetchone()[0] == 2  # ... envelope stored
    assert client.get(f"/api/besprechungen/{besprechung_id}").json()["dauer_sekunden"] == 4.0

    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    assert not audio_dir.exists()
    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fertig"
    assert state["dauer_sekunden"] == 4.0
    wellenform = client.get(f"/api/besprechungen/{besprechung_id}/wellenform").json()
    assert wellenform["schritt"] == 0.5
    assert wellenform["dauer_sekunden"] == 4.0
    eigene, gegenueber = wellenform["spuren"]
    assert (eigene["spur"], eigene["sprecher"]) == ("eigene", "Ich")
    assert [round(v, 1) for v in eigene["werte"]] == [0.5] * 4 + [0.0] * 4
    assert [round(v, 1) for v in gegenueber["werte"]] == [0.0] * 6 + [0.5] * 2
    assert client.get("/api/besprechungen/unbekannt/wellenform").status_code == 404


def test_abschnitt_without_wav_has_no_huellkurve_and_no_waveform(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, b"ID3 kein WAV", filename="a.mp3")
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fertig"
    assert state["dauer_sekunden"] is None
    page = client.get(f"/besprechungen/{besprechung_id}").text
    assert "Ohne Hüllkurve." in page
    assert 'class="wellen"' not in page


def test_broken_wav_header_does_not_fail_the_transkript(tmp_path):
    broken = bytearray(EIGENE)
    broken[19] = 0xC1  # fmt chunk size far beyond the file: `wave` raises RuntimeError
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, bytes(broken))
    client.post(f"/api/besprechungen/{besprechung_id}/beenden")
    app.state.besprechungen.wait_idle()

    state = client.get(f"/api/besprechungen/{besprechung_id}").json()
    assert state["status"] == "fertig"
    assert state["dauer_sekunden"] is None


def test_abbrechen_discards_the_huellkurve(tmp_path):
    client, app = make_client(tmp_path)
    besprechung_id = client.post("/api/besprechungen").json()["id"]
    upload(client, besprechung_id, "eigene", 0, 0.0, EIGENE)
    app.state.besprechungen.wait_idle()
    client.post(f"/api/besprechungen/{besprechung_id}/abbrechen")

    assert app.state.database.execute("SELECT COUNT(*) FROM abschnitt_huellkurven").fetchone()[0] == 0
    assert "abgebrochen" in client.get(f"/besprechungen/{besprechung_id}").text


def test_existing_database_without_huellkurven_table_still_starts(tmp_path):
    client, app = make_client(tmp_path)
    app.state.database.execute("DROP TABLE abschnitt_huellkurven")
    app.state.database.commit()
    app.state.database.close()

    restarted, _ = make_client(tmp_path)
    assert restarted.get("/besprechungen").status_code == 200
    assert restarted.post("/api/besprechungen").status_code == 201


# -- Pages -----------------------------------------------------------------------


def test_list_shows_status_with_progress_and_dauer(tmp_path):
    client, app = make_client(tmp_path)
    fertig = fertige_besprechung(client, app)
    app.state.besprechungen.close()  # the worker stops: the next Besprechung stays in progress
    offen = client.post("/api/besprechungen", json={"titel": "Planung"}).json()
    upload(client, offen["id"], "eigene", 0, 0.0, EIGENE)
    client.post(f"/api/besprechungen/{offen['id']}/beenden")

    assert client.get("/", follow_redirects=False).headers["location"] == "/besprechungen"
    response = client.get("/besprechungen")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    assert "Abstimmung Release" in page and "Planung" in page
    assert page.index("Planung") < page.index("Abstimmung Release")  # newest first
    assert "Wird transkribiert" in page
    assert 'role="progressbar"' in page and 'aria-valuenow="0"' in page
    assert f'data-live="{offen["id"]}" data-status="wird_transkribiert"' in page
    assert "Fertig" in page
    assert f'data-live="{fertig["id"]}"' not in page
    assert '<span class="mono" title="Dauer">01:06</span>' in page
    assert datum_text(fertig["erstellt_am"]) in page
    assert f'datetime="{fertig["erstellt_am"]}"' in page

    filtered = client.get("/besprechungen", params={"q": "plan"}).text
    assert "Planung" in filtered and "Abstimmung Release" not in filtered
    assert "Keine Besprechung passt zu „xyz“" in client.get("/besprechungen?q=xyz").text


def test_navigation_and_status_pill(tmp_path):
    client, _ = make_client(tmp_path)
    page = client.get("/fachbegriffe").text
    nav = re.search(r'<nav class="hauptnavigation".*?</nav>', page, re.S).group()
    assert re.findall(r">([^<]+)</a>", nav) == ["Besprechungen", "Hochladen", "Fachbegriffe", "Diagnose"]
    assert '<a href="/fachbegriffe" aria-current="page">' in nav
    assert 'id="status-pille"' in page
    assert "DIKTAT · TRANSKRIPT" in page
    assert '<link rel="stylesheet" href="/static/voxa.css' in page
    assert client.get("/static/voxa.css").status_code == 200
    assert client.get("/static/voxa.js").status_code == 200
    assert client.get("/static/logo.svg").status_code == 200


def test_static_links_change_with_the_file_content(tmp_path):
    # The browser caches /static; the query must change whenever the file does, not only with the version.
    client, _ = make_client(tmp_path)
    page = client.get("/fachbegriffe").text
    for name in ("voxa.js", "voxa.css", "logo.svg"):
        inhalt = client.get(f"/static/{name}").content
        assert f"/static/{name}?v={hashlib.sha256(inhalt).hexdigest()[:12]}" in page


def test_transkript_page_has_two_spuren_columns(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = fertige_besprechung(client, app)

    response = client.get(f"/besprechungen/{besprechung['id']}")
    assert response.status_code == 200
    page = response.text
    assert "<h1>Abstimmung Release</h1>" in page
    assert '<span class="versal spur--eigene">ICH</span>' in page
    assert '<span class="versal spur--gegenueber">GEGENÜBER</span>' in page
    assert "Ich · Mikrofon" in page and "Gegenüber · Systemaudio" in page
    assert "Transkript kopieren" in page
    assert "Audio gelöscht" in page
    assert f'href="/api/besprechungen/{besprechung["id"]}/transkript.md"' in page
    assert f'href="/api/besprechungen/{besprechung["id"]}/transkript.txt"' in page
    assert 'aria-label="Im Transkript suchen"' in page
    assert 'aria-label="Transkript herunterladen"' in page
    # Each Äußerung sits in the column of its Spur, the other one stays empty.
    rows = re.findall(r'<div class="zeile">(.*?)</div></div>', page)
    assert '<span class="zeit mono">00:00</span><div class="zelle zelle--eigene">' in rows[0]
    assert "Hallo zusammen." in rows[0]
    assert '<span class="zeit mono">00:03</span><div class="zelle-leer"></div><div class="zelle zelle--gegenueber">' in rows[1]
    assert "Hallo, wie geht es?" in rows[1]
    assert '<span class="zeit mono">01:05</span>' in rows[2] and "Gut, danke." in rows[2]
    # Doppelte Wellenform: one row per Spur.
    assert "wellen__zeile--eigene" in page and "wellen__zeile--gegenueber" in page
    assert 'aria-current="page"' in page  # selected in the Seitenleiste
    assert 'class="eintrag eintrag--ausgewaehlt"' in page


def test_gemischte_spur_has_one_column_without_sprecher(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = gemischte_besprechung(client, app)

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert 'class="transkript transkript--eine"' in page
    assert "GEGENÜBER" not in page and ">ICH<" not in page
    assert "sprecher-chip" not in page
    assert "Erster Satz." in page and "Zweiter Satz." in page
    assert '<div class="zelle zelle--gemischt">' in page
    assert "wellen__zeile--gemischt" in page and "wellen__zeile--eigene" not in page
    assert '<span class="chip">Gemischte Spur</span>' in page


def test_pages_for_unfinished_and_unknown_besprechungen(tmp_path):
    client, app = make_client(tmp_path)
    laeuft = client.post("/api/besprechungen", json={"titel": "Läuft noch"}).json()
    page = client.get(f"/besprechungen/{laeuft['id']}").text
    assert "Wird aufgenommen" in page and "Transkript kopieren" not in page
    assert f'data-live="{laeuft["id"]}" data-status="laeuft"' in page

    missing = client.get("/besprechungen/unbekannt")
    assert missing.status_code == 404
    assert "Nicht gefunden" in missing.text


def test_transkript_search_highlights_and_filters(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = fertige_besprechung(client, app)

    page = client.get(f"/besprechungen/{besprechung['id']}", params={"q": "HALLO"}).text
    assert "<mark>Hallo</mark> zusammen." in page
    assert "<mark>Hallo</mark>, wie geht es?" in page
    assert "2 Treffer" in page
    assert '<div class="zeile" hidden><span class="zeit mono">01:05</span>' in page
    assert 'value="HALLO"' in page
    # Without a search the search bar is closed and nothing is hidden.
    plain = client.get(f"/besprechungen/{besprechung['id']}").text
    assert '<form id="suche" class="suchleiste" role="search" method="get" hidden>' in plain
    assert '<div class="zeile" hidden>' not in plain


def test_titles_and_segment_texts_are_escaped(tmp_path):
    evil = '<img src=x onerror="alert(1)">'
    fake = FakeTranscriber(segments_for=lambda _name: (Segment(0.0, 1.0, "<script>alert(2)</script> & Co"),))
    client, app = make_client(tmp_path, fake)
    besprechung = fertige_besprechung(client, app, titel=evil)

    for url in ("/besprechungen", f"/besprechungen/{besprechung['id']}", f"/besprechungen/{besprechung['id']}?q=<script>"):
        page = client.get(url).text
        assert "<img src=x" not in page
        assert "<script>alert" not in page
        assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in page
    detail = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "&lt;script&gt;alert(2)&lt;/script&gt; &amp; Co" in detail
    assert "<mark>&lt;script&gt;</mark>alert(2)" in client.get(
        f"/besprechungen/{besprechung['id']}", params={"q": "<script>"}
    ).text


def test_fachbegriffe_page_lists_the_terms(tmp_path):
    client, _ = make_client(tmp_path)
    client.put("/api/fachbegriffe", json={"fachbegriffe": ["Kubernetes", "<VOXA>"]})

    page = client.get("/fachbegriffe").text
    assert "<h1>Fachbegriffe</h1>" in page
    assert ">Kubernetes\n&lt;VOXA&gt;</textarea>" in page
    assert "2 Fachbegriffe" in page
    assert 'type="submit"' in page and "Speichern" in page
    client.put("/api/fachbegriffe", json={"fachbegriffe": ["Kubernetes"]})
    assert "1 Fachbegriff</span>" in client.get("/fachbegriffe").text


def test_diagnose_page_reports_engine_speaches_device_and_counts(tmp_path):
    client, app = make_client(tmp_path)
    fertige_besprechung(client, app)
    client.post("/api/besprechungen")

    page = client.get("/diagnose").text
    assert "<h1>Diagnose</h1>" in page
    assert "<dt>Version</dt><dd>0.1.0</dd>" in page
    assert "<dt>Erreichbar</dt><dd>Ja</dd>" in page
    assert "<dt>Modell</dt><dd>fake-model</dd>" in page
    assert "<dt>Modell vorhanden</dt><dd>Ja</dd>" in page
    assert "speaches meldet kein Gerät" in page
    assert "<dt>GPU</dt><dd>nicht ermittelbar</dd>" in page
    assert "engine.sqlite3" in page
    assert "<dt>Fertig</dt><dd>1</dd>" in page
    assert "<dt>Wird aufgenommen</dt><dd>1</dd>" in page
    assert "<dt>Gesamt</dt><dd>2</dd>" in page

    app.state.transcriber.reachable = False
    offline = client.get("/diagnose").text
    assert "<dt>Erreichbar</dt><dd>Nein</dd>" in offline
    assert "fake transcriber offline" in offline


# -- Downloads -------------------------------------------------------------------


def test_download_md_and_txt(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = fertige_besprechung(client, app, titel="Übergabe: Größe/Test")
    datum = datum_text(besprechung["erstellt_am"])
    tag = lokale_zeit(besprechung["erstellt_am"]).strftime("%Y-%m-%d-%H%M")

    txt = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt")
    assert txt.status_code == 200
    assert txt.headers["content-type"] == "text/plain; charset=utf-8"
    assert txt.headers["content-disposition"] == f'attachment; filename="{tag}-uebergabe-groesse-test.txt"'
    assert txt.text == (
        f"Übergabe: Größe/Test\n{datum}\n\n"
        "[00:00] Ich: Hallo zusammen.\n"
        "[00:03] Gegenüber: Hallo, wie geht es?\n"
        "[01:05] Ich: Gut, danke.\n"
    )

    md = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.md")
    assert md.headers["content-type"] == "text/markdown; charset=utf-8"
    assert md.headers["content-disposition"] == f'attachment; filename="{tag}-uebergabe-groesse-test.md"'
    assert md.text == (
        f"# Übergabe: Größe/Test\n\n{datum}\n\n"
        "**[00:00] Ich:** Hallo zusammen.\n\n"
        "**[00:03] Gegenüber:** Hallo, wie geht es?\n\n"
        "**[01:05] Ich:** Gut, danke.\n"
    )
    # The copy text on the page is the .txt form.
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "[00:03] Gegenüber: Hallo, wie geht es?" in page


def test_download_gemischte_spur_and_errors(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = gemischte_besprechung(client, app)
    tag = lokale_zeit(besprechung["erstellt_am"]).strftime("%Y-%m-%d-%H%M")

    txt = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt")
    assert txt.text.endswith("\n\n[00:01] Erster Satz.\n[00:03] Zweiter Satz.\n")
    assert txt.headers["content-disposition"] == f'attachment; filename="{tag}-interview.txt"'
    md = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.md")
    assert md.text.endswith("**[00:01]** Erster Satz.\n\n**[00:03]** Zweiter Satz.\n")

    ohne_titel = client.post("/api/besprechungen").json()
    response = client.get(f"/api/besprechungen/{ohne_titel['id']}/transkript.txt")
    assert response.status_code == 409
    assert response.json() == {"detail": "Das Transkript liegt noch nicht vor."}
    assert client.get("/api/besprechungen/unbekannt/transkript.md").status_code == 404
    assert client.get(f"/api/besprechungen/{besprechung['id']}/transkript.pdf").status_code == 404


def test_untitled_besprechung_gets_a_date_title_and_file_name(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = client.post("/api/besprechungen").json()
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE)
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    tag = lokale_zeit(besprechung["erstellt_am"])

    txt = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt")
    assert txt.text.startswith(f"Besprechung vom {tag.strftime('%d.%m.%Y')}\n")
    assert txt.headers["content-disposition"] == (
        f'attachment; filename="{tag.strftime("%Y-%m-%d-%H%M")}-besprechung.txt"'
    )
    # JJJJ-MM-TT-HHMM: two Besprechungen of one day get different names
    assert re.fullmatch(
        r'attachment; filename="\d{4}-\d{2}-\d{2}-\d{4}-besprechung\.txt"', txt.headers["content-disposition"]
    )
    assert f"<h1>Besprechung vom {tag.strftime('%d.%m.%Y')}</h1>" in client.get(
        f"/besprechungen/{besprechung['id']}"
    ).text


# -- Löschen, Erneut transkribieren ------------------------------------------------


def test_detail_has_delete_button_and_deleted_besprechung_is_gone(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = fertige_besprechung(client, app)
    laeuft = client.post("/api/besprechungen", json={"titel": "Läuft"}).json()

    for item in (besprechung, laeuft):
        page = client.get(f"/besprechungen/{item['id']}").text
        assert f'data-loeschen="/api/besprechungen/{item["id"]}"' in page
        assert 'aria-label="Besprechung löschen"' in page
    assert "data-loeschen" not in client.get("/besprechungen").text

    assert client.delete(f"/api/besprechungen/{besprechung['id']}").status_code == 204
    missing = client.get(f"/besprechungen/{besprechung['id']}")
    assert missing.status_code == 404 and "Nicht gefunden" in missing.text
    assert besprechung["id"] not in client.get("/besprechungen").text


def test_fehler_with_audio_offers_erneut_transkribieren(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__, reachable=False)
    client, app = make_client(tmp_path, fake)
    besprechung = fertige_besprechung(client, app)
    assert besprechung["status"] == "fehler"

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert f'data-erneut="/api/besprechungen/{besprechung["id"]}/beenden"' in page
    assert "Erneut transkribieren" in page
    assert "Das Audio bleibt erhalten, bis das Transkript fertig ist." in page

    fake.reachable = True
    assert client.post(f"/api/besprechungen/{besprechung['id']}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "Transkript kopieren" in page and "Erneut transkribieren" not in page


# -- Besprechungen verwalten: Beenden/Verwerfen, Umbenennen, Suche -------------------


AKTION = re.compile(r'data-aktion="([^"]+)" data-frage="([^"]*)"')


def test_running_besprechung_offers_beenden_and_verwerfen_with_a_warning(tmp_path):
    client, app = make_client(tmp_path)
    laeuft = client.post("/api/besprechungen", json={"titel": "Verwaist"}).json()
    page = client.get(f"/besprechungen/{laeuft['id']}").text
    aktionen = dict(AKTION.findall(page))
    basis = f"/api/besprechungen/{laeuft['id']}"
    assert set(aktionen) == {f"{basis}/beenden", f"{basis}/abbrechen"}
    assert ">Beenden</span>" in page and ">Verwerfen</span>" in page
    for frage in aktionen.values():
        assert "„Verwaist“" in frage
        assert "lehnt die Engine seine weiteren Abschnitte danach ab" in frage
    assert "kein Transkript" in aktionen[f"{basis}/abbrechen"]

    # What the buttons call: Verwerfen discards, Beenden transcribes; afterwards they are gone.
    assert client.post(f"{basis}/abbrechen").status_code == 200
    assert "data-aktion" not in client.get(f"/besprechungen/{laeuft['id']}").text
    zweite = client.post("/api/besprechungen", json={"titel": "Ohne Client"}).json()
    upload(client, zweite["id"], "eigene", 0, 0.0, EIGENE)
    beenden = dict(AKTION.findall(client.get(f"/besprechungen/{zweite['id']}").text))
    assert f"/api/besprechungen/{zweite['id']}/beenden" in beenden
    assert client.post(f"/api/besprechungen/{zweite['id']}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()
    assert "data-aktion" not in client.get(f"/besprechungen/{zweite['id']}").text


def test_beenden_and_verwerfen_only_while_running(tmp_path):
    client, app = make_client(tmp_path)
    fertig = fertige_besprechung(client, app)
    hochgeladen = client.post("/api/besprechungen", json={"titel": 'Datei "<b>"', "spuren": ["gemischt"]}).json()
    assert "data-aktion" not in client.get(f"/besprechungen/{fertig['id']}").text
    gemischt = dict(AKTION.findall(client.get(f"/besprechungen/{hochgeladen['id']}").text))
    assert len(gemischt) == 2
    assert all("Läuft das Hochladen noch" in frage for frage in gemischt.values())
    assert all("„Datei &quot;&lt;b&gt;&quot;“" in frage for frage in gemischt.values())  # escaped


def test_detail_has_inline_rename_in_every_status(tmp_path):
    client, app = make_client(tmp_path)
    fertig = fertige_besprechung(client, app, titel='Alt <"neu">')
    laeuft = client.post("/api/besprechungen").json()
    for item in (fertig, laeuft):
        page = client.get(f"/besprechungen/{item['id']}").text
        assert 'data-umbenennen aria-controls="umbenennen"' in page
        assert 'aria-label="Titel ändern" title="Titel ändern"' in page
        assert f'data-umbenennen-formular="/api/besprechungen/{item["id"]}" hidden' in page
        assert 'maxlength="200" required' in page
    page = client.get(f"/besprechungen/{fertig['id']}").text
    assert 'value="Alt &lt;&quot;neu&quot;&gt;"' in page

    client.patch(f"/api/besprechungen/{fertig['id']}", json={"titel": "Neu benannt"})
    page = client.get(f"/besprechungen/{fertig['id']}").text
    assert "<h1>Neu benannt</h1>" in page
    assert "Neu benannt\n" in page  # copy text
    txt = client.get(f"/api/besprechungen/{fertig['id']}/transkript.txt")
    assert txt.text.startswith("Neu benannt\n")
    assert txt.headers["content-disposition"].endswith('-neu-benannt.txt"')


def test_list_search_finds_a_word_that_is_only_in_the_transkript(tmp_path):
    client, app = make_client(tmp_path)
    treffer = fertige_besprechung(client, app, titel="Abstimmung Release")
    andere = client.post("/api/besprechungen", json={"titel": "Planung 100% fertig_neu"}).json()

    # "hallo" is in two segments of one Besprechung: listed once, case-insensitive
    for wort in ("zusammen", "HALLO", "Wie Geht"):
        ids = [b["id"] for b in client.get("/api/besprechungen", params={"q": wort}).json()["besprechungen"]]
        assert ids == [treffer["id"]], wort
        page = client.get("/besprechungen", params={"q": wort}).text
        assert "Abstimmung Release" in page and "Planung" not in page, wort
    # Title still counts; % and _ are literal characters, not wildcards.
    for wort in ("planung", "100%", "ng_1"):
        ids = [b["id"] for b in client.get("/api/besprechungen", params={"q": wort}).json()["besprechungen"]]
        assert ids == ([andere["id"]] if wort != "ng_1" else []), wort
    assert client.get("/api/besprechungen", params={"q": "%"}).json()["besprechungen"][0]["id"] == andere["id"]
    assert len(client.get("/api/besprechungen", params={"q": "%"}).json()["besprechungen"]) == 1
    assert len(client.get("/api/besprechungen").json()["besprechungen"]) == 2
    page = client.get("/besprechungen", params={"q": "nirgends"}).text
    assert "Keine Besprechung passt zu „nirgends“." in page
    assert f'data-id="{treffer["id"]}"' in client.get("/besprechungen").text
    assert 'placeholder="Titel oder Transkript suchen"' in page


def test_list_search_folds_umlauts(tmp_path):
    fake = FakeTranscriber(segments_for=lambda _name: (Segment(0.0, 1.0, "Die ÜBERGABE ist erledigt."),))
    client, app = make_client(tmp_path, fake)
    besprechung = fertige_besprechung(client, app, titel="Größe")
    for wort in ("übergabe", "GRÖSSE", "größe"):
        ids = [b["id"] for b in client.get("/api/besprechungen", params={"q": wort}).json()["besprechungen"]]
        assert ids == [besprechung["id"]], wort


def test_upload_page_has_the_close_hint_and_the_title_limit(tmp_path):
    client, _ = make_client(tmp_path)
    page = client.get("/hochladen").text
    assert '<p class="meta" data-schliessen-hinweis hidden>Die Datei ist übertragen. Du kannst diese Seite schließen' in page
    assert 'id="titel" class="feld" type="text" name="titel" maxlength="200"' in page
    script = client.get("/static/voxa.js").text
    assert "Hochladen abbrechen?" in script and "schliessenHinweis.hidden = false" in script


# -- No requests to other servers ---------------------------------------------------


EXTERN = re.compile(r"""(?:href|src|action)\s*=\s*["']?\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//|@import""", re.I)


def test_pages_load_nothing_from_other_servers(tmp_path):
    client, app = make_client(tmp_path)
    fertig = fertige_besprechung(client, app)
    gemischt = gemischte_besprechung(client, app)
    seiten = [
        "/besprechungen",
        f"/besprechungen/{fertig['id']}",
        f"/besprechungen/{gemischt['id']}",
        "/hochladen",
        "/fachbegriffe",
        "/diagnose",
        "/gibt-es-nicht",
    ]
    lokale = set()
    for url in seiten:
        page = client.get(url).text
        assert not EXTERN.search(page), url
        lokale.update(re.findall(r'(?:href|src)="(/static/[^"?]+)', page))
    css = client.get("/static/voxa.css").text
    js = client.get("/static/voxa.js").text
    assert not EXTERN.search(css) and not EXTERN.search(js)
    assert "googleapis" not in css + js and "gstatic" not in css + js

    # Every local asset exists, including the self-hosted fonts named in the CSS.
    schriften = re.findall(r'url\("(fonts/[^"]+\.woff2)"\)', css)
    assert sorted(schriften) == ["fonts/geist-latin.woff2", "fonts/geist-mono-latin.woff2"]
    for pfad in sorted(lokale) + [f"/static/{s}" for s in schriften] + ["/static/fonts/OFL.txt"]:
        response = client.get(pfad)
        assert response.status_code == 200, pfad
    assert client.get("/static/fonts/geist-latin.woff2").content[:4] == b"wOF2"


# -- 404 ---------------------------------------------------------------------------


def test_unknown_page_shows_voxa_page_but_api_keeps_json(tmp_path):
    client, _ = make_client(tmp_path)

    page = client.get("/gibt-es-nicht")
    assert page.status_code == 404
    assert page.headers["content-type"].startswith("text/html")
    assert "<h1>Nicht gefunden</h1>" in page.text
    assert "Diese Seite gibt es nicht." in page.text
    assert '<a href="/besprechungen">Zu den Besprechungen</a>' in page.text
    assert 'class="navleiste"' in page.text and "· VOXA</title>" in page.text

    for url in ("/api/gibt-es-nicht", "/api", "/static/fehlt.css"):
        response = client.get(url)
        assert response.status_code == 404, url
        assert response.json() == {"detail": "Not Found"}, url
    assert client.get("/api/besprechungen/unbekannt").json() == {"detail": "Besprechung nicht gefunden."}


def test_api_docs_pages_are_off(tmp_path):
    # FastAPI's /docs and /redoc load scripts and fonts from other servers.
    client, _ = make_client(tmp_path)
    for pfad in ("/docs", "/redoc"):
        assert client.get(pfad).status_code == 404
    assert client.get("/openapi.json").status_code == 200


def test_diagnose_page_says_what_to_do_when_the_model_is_missing(tmp_path):
    client, app = make_client(tmp_path)
    assert "model-init" not in client.get("/diagnose").text

    app.state.transcriber.model_available = False
    page = client.get("/diagnose").text
    assert "<dt>Modell vorhanden</dt><dd>Nein</dd>" in page
    assert "Modell fehlt oder wird noch geladen (erster Start)" in page
    assert "<code>docker compose logs model-init</code>" in page
    assert "erneut starten" in page


# -- Doppelte Ich segments --------------------------------------------------------

# Without a headset the Besprechungs-Mikrofon picks up two sentences of the Gegenüber.
ECHO_SEGMENTS = {
    "eigene-00000.wav": (
        Segment(0.2, 1.5, "Hallo zusammen."),
        Segment(3.1, 5.0, "Wir verschieben das Release auf Freitag."),
        Segment(6.2, 8.0, "der Test fehlt noch komplett"),
        Segment(9.0, 10.0, "Klingt gut, machen wir."),
    ),
    "gegenueber-00000.wav": (
        Segment(0.0, 2.0, "Wir verschieben das Release auf Freitag."),
        Segment(3.0, 5.0, "Denn der Test fehlt noch komplett."),
    ),
}


def echo_besprechung(client, app) -> dict:
    besprechung = client.post("/api/besprechungen", json={"titel": "Ohne Headset"}).json()
    assert upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG).status_code == 202
    assert upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG).status_code == 202
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    return client.get(f"/api/besprechungen/{besprechung['id']}").json()


def test_doppelte_ich_segmente_are_hidden_behind_a_hint(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=ECHO_SEGMENTS.__getitem__))
    besprechung = echo_besprechung(client, app)
    pfad = f"/besprechungen/{besprechung['id']}"

    page = client.get(pfad).text
    rows = re.findall(r'<div class="zeile(?: zeile--doppelt)?"[^>]*>(.*?)</div></div>', page)
    assert len(rows) == 4
    assert "zeile--doppelt" not in page
    assert sum("zelle--eigene" in row for row in rows) == 2  # Hallo zusammen., Klingt gut
    assert (
        f'<p class="hinweis-doppelt">2 doppelte Ich-Segmente ausgeblendet · '
        f'<a href="{pfad}?doppelte=zeigen">Anzeigen</a></p>'
    ) in page
    assert 'name="doppelte"' not in page

    shown = client.get(pfad, params={"doppelte": "zeigen"}).text
    rows = re.findall(r'<div class="zeile(?: zeile--doppelt)?"[^>]*>(.*?)</div></div>', shown)
    assert len(rows) == 6
    doppelt = re.findall(r'<div class="zeile zeile--doppelt">(.*?)</div></div>', shown)
    assert len(doppelt) == 2 and all("zelle--eigene" in row for row in doppelt)
    assert "Wir verschieben das Release auf Freitag." in doppelt[0]
    assert "Doppelt, steht auch beim Gegenüber" in doppelt[1]
    assert (
        f'<p class="hinweis-doppelt">2 doppelte Ich-Segmente eingeblendet · '
        f'<a href="{pfad}">Ausblenden</a></p>'
    ) in shown
    assert '<input type="hidden" name="doppelte" value="zeigen">' in shown  # search keeps them
    # The live search writes its term into the link, too.
    script = client.get("/static/voxa.js").text
    assert 'document.querySelectorAll(".hinweis-doppelt a, .hinweis-unsicher a")' in script
    assert 'ziel.searchParams.set("q", suchfeld.value.trim())' in script

    # The search keeps its term in the link and counts only what is shown.
    gesucht = client.get(pfad, params={"q": "freitag"}).text
    assert f'<a href="{pfad}?doppelte=zeigen&amp;q=freitag">Anzeigen</a>' in gesucht
    assert "1 Treffer" in gesucht
    gesucht = client.get(pfad, params={"q": "freitag", "doppelte": "zeigen"}).text
    assert f'<a href="{pfad}?q=freitag">Ausblenden</a>' in gesucht
    assert "2 Treffer" in gesucht


def test_one_doppeltes_ich_segment_and_none(tmp_path):
    segments = {**ECHO_SEGMENTS, "eigene-00000.wav": ECHO_SEGMENTS["eigene-00000.wav"][:2]}
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=segments.__getitem__))
    page = client.get(f"/besprechungen/{echo_besprechung(client, app)['id']}").text
    assert "1 doppeltes Ich-Segment ausgeblendet" in page

    client, app = make_client(tmp_path / "ohne")
    for besprechung in (fertige_besprechung(client, app), gemischte_besprechung(client, app)):
        page = client.get(f"/besprechungen/{besprechung['id']}").text
        assert "hinweis-doppelt" not in page and "zeile--doppelt" not in page


def test_copy_text_and_download_follow_the_switch(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=ECHO_SEGMENTS.__getitem__))
    besprechung = echo_besprechung(client, app)
    datum = datum_text(besprechung["erstellt_am"])
    basis = f"/api/besprechungen/{besprechung['id']}"
    ohne = (
        f"Ohne Headset\n{datum}\n\n"
        "[00:00] Ich: Hallo zusammen.\n"
        "[00:03] Gegenüber: Wir verschieben das Release auf Freitag.\n"
        "[00:06] Gegenüber: Denn der Test fehlt noch komplett.\n"
        "[00:09] Ich: Klingt gut, machen wir.\n"
    )
    mit = (
        f"Ohne Headset\n{datum}\n\n"
        "[00:00] Ich: Hallo zusammen.\n"
        "[00:03] Gegenüber: Wir verschieben das Release auf Freitag.\n"
        "[00:03] Ich: Wir verschieben das Release auf Freitag.\n"
        "[00:06] Gegenüber: Denn der Test fehlt noch komplett.\n"
        "[00:06] Ich: der Test fehlt noch komplett\n"
        "[00:09] Ich: Klingt gut, machen wir.\n"
    )

    # Hidden on the page (the default): copy and download leave them out.
    assert client.get(f"{basis}/transkript.txt").text == ohne
    md = client.get(f"{basis}/transkript.md").text
    assert "Ich:** Wir verschieben" not in md and "Ich:** der Test" not in md
    assert "**[00:03] Gegenüber:** Wir verschieben das Release auf Freitag." in md
    assert "**[00:09] Ich:** Klingt gut, machen wir." in md
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    kopiertext = re.search(r'<textarea id="kopiertext"[^>]*>(.*?)</textarea>', page, re.S).group(1)
    assert html.unescape(kopiertext) == ohne
    assert f'<a href="{basis}/transkript.md" download>' in page
    assert f'<a href="{basis}/transkript.txt" download>' in page
    assert "transkript.txt?doppelte" not in page

    # Shown on the page: copy and download contain them, too.
    zeigen = {"doppelte": "zeigen"}
    assert client.get(f"{basis}/transkript.txt", params=zeigen).text == mit
    md = client.get(f"{basis}/transkript.md", params=zeigen).text
    assert "**[00:03] Ich:** Wir verschieben das Release auf Freitag." in md
    assert "**[00:06] Ich:** der Test fehlt noch komplett" in md
    page = client.get(f"/besprechungen/{besprechung['id']}", params=zeigen).text
    kopiertext = re.search(r'<textarea id="kopiertext"[^>]*>(.*?)</textarea>', page, re.S).group(1)
    assert html.unescape(kopiertext) == mit
    assert f'<a href="{basis}/transkript.md?doppelte=zeigen" download>' in page
    assert f'<a href="{basis}/transkript.txt?doppelte=zeigen" download>' in page
    assert f'<a href="{basis}/transkript.txt?doppelte=zeigen" download>.txt</a>' in page  # noscript


def test_unsichere_segmente_are_neither_shown_nor_copied_nor_downloaded(tmp_path):
    client, app = make_client(tmp_path)
    besprechung = client.post("/api/besprechungen", json={"titel": "Kurz"}).json()
    # 2 s of the Eigene Spur: "Gut, danke." at 65 s starts after the end of its Abschnitt.
    assert upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE).status_code == 202
    assert upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER).status_code == 202
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    basis = f"/api/besprechungen/{besprechung['id']}"
    segmente = client.get(f"{basis}/transkript").json()["segmente"]
    assert [(s["text"], s["unsicher"]) for s in segmente] == [
        ("Hallo zusammen.", False),
        ("Hallo, wie geht es?", False),
        ("Gut, danke.", True),
    ]

    for params in ({}, {"doppelte": "zeigen"}):
        page = client.get(f"/besprechungen/{besprechung['id']}", params=params).text
        assert "Hallo zusammen." in RASTER.search(page).group(0)
        assert "Gut, danke." not in page
        for endung in ("txt", "md"):
            text = client.get(f"{basis}/transkript.{endung}", params=params).text
            assert "Hallo zusammen." in text and "Gut, danke." not in text


# -- Live Transkript while the Besprechung runs -------------------------------------

LIVE_BEREICH = re.compile(r'<div class="live" data-live-bereich=.*?</textarea>\s*</div>', re.S)
RASTER = re.compile(r'<section class="transkript[^>]*>.*?</section>', re.S)
KOPIERTEXT = re.compile(r'<textarea id="kopiertext"[^>]*>(.*?)</textarea>', re.S)


def laufende_besprechung(client, titel="Läuft gerade") -> dict:
    return client.post("/api/besprechungen", json={"titel": titel}).json()


def echo_client(tmp_path):
    return make_client(
        tmp_path, FakeTranscriber(segments_for=lambda name: ECHO_SEGMENTS.get(name, ()))
    )


def stand_um(besprechung: dict, sekunden: float) -> str:
    return (lokale_zeit(besprechung["erstellt_am"]) + timedelta(seconds=sekunden)).strftime("%H:%M")


def test_running_besprechung_without_text_shows_the_hint_and_an_empty_state(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    page = client.get(f"/besprechungen/{besprechung['id']}").text

    assert '<p class="hinweis-live">Live – wird während der Aufnahme ergänzt</p>' in page
    assert "Noch kein Text. Der erste Abschnitt erscheint nach etwa ein bis zwei Minuten." in page
    assert "zelle--" not in page and "Stand bis" not in page
    # Nothing to copy yet: the button is there but disabled.
    assert re.search(r"<button[^>]*data-kopieren disabled>", page)
    assert '<span class="knopf__text">Bisherigen Stand kopieren</span>' in page
    assert 'data-transkribiert="0"' in page and "data-kopier-leer" in page
    assert f'data-live="{besprechung["id"]}" data-status="laeuft"' in page  # Beenden and Verwerfen stay
    assert "data-aktion" in page

    # An Abschnitt without recognised text is not "no Abschnitt yet".
    leer = laufende_besprechung(client, "Stille")
    app.state.transcriber.segments_for = lambda name: ()
    upload(client, leer["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    page = client.get(f"/besprechungen/{leer['id']}").text
    assert "Bisher wurde kein Text erkannt." in page and "Noch kein Text" not in page


def test_running_besprechung_shows_the_transkript_so_far_like_the_final_one(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()

    page = client.get(pfad).text
    assert page.count("zelle zelle--eigene") == 4 and "zelle zelle--gegenueber" not in page
    assert f'<p class="hinweis-live">Live – wird während der Aufnahme ergänzt · Stand bis {stand_um(besprechung, 66.0)}</p>' in page
    assert 'data-transkribiert="1"' in page and "Noch kein Text" not in page
    assert 'class="zeile zeile--kopf"' in page  # two columns, as in the final Transkript

    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    live = RASTER.search(client.get(pfad).text).group(0)
    assert 'data-transkribiert="2"' in client.get(pfad).text
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    fertig = client.get(pfad).text
    assert "data-live-bereich" not in fertig and "hinweis-live" not in fertig
    # The same markup, segment by segment: the live Transkript is built like the final one.
    assert RASTER.search(fertig).group(0) == live


def test_running_besprechung_hides_the_doppelte_ich_segmente_like_the_final_one(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()

    page = client.get(pfad).text
    assert page.count("zelle zelle--eigene") == 2 and "zeile--doppelt" not in page
    assert (
        f'<p class="hinweis-doppelt">2 doppelte Ich-Segmente ausgeblendet · '
        f'<a href="{pfad}?doppelte=zeigen">Anzeigen</a></p>'
    ) in page
    zeigen = client.get(pfad, params={"doppelte": "zeigen"}).text
    assert zeigen.count("zelle zelle--eigene") == 4 and zeigen.count("zeile zeile--doppelt") == 2
    assert "Doppelt, steht auch beim Gegenüber" in zeigen
    assert f'<a href="{pfad}">Ausblenden</a>' in zeigen
    assert '<input type="hidden" name="doppelte" value="zeigen">' in zeigen
    # Hidden ones are not in the text to copy; shown ones are.
    assert "Wir verschieben das Release auf Freitag.\n[00:03] Ich" not in html.unescape(
        KOPIERTEXT.search(page).group(1)
    )
    assert "[00:03] Ich: Wir verschieben das Release auf Freitag." in html.unescape(
        KOPIERTEXT.search(zeigen).group(1)
    )

    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    assert RASTER.search(client.get(pfad).text).group(0) == RASTER.search(page).group(0)
    assert RASTER.search(client.get(pfad, params={"doppelte": "zeigen"}).text).group(0) == RASTER.search(zeigen).group(0)


def test_live_copy_text_has_the_stand_the_button_names_and_the_final_one_has_none(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client, "Wochenplanung")
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    # Eigene Spur is transcribed to 66 s, Gegenüber to 8 s: the Stand is the slower one.
    stand = stand_um(besprechung, 8.0)
    datum = datum_text(besprechung["erstellt_am"])
    pfad = f"/besprechungen/{besprechung['id']}"

    page = client.get(pfad).text
    assert f'<span class="knopf__text">Stand bis {stand} kopieren</span>' in page
    assert f'data-kopier-text="Stand bis {stand} kopieren"' in page
    assert "data-kopier-leer" not in page
    assert html.unescape(KOPIERTEXT.search(page).group(1)) == (
        f"Wochenplanung\n{datum}\nStand: {stand}\n\n"
        "[00:00] Ich: Hallo zusammen.\n"
        "[00:03] Gegenüber: Wir verschieben das Release auf Freitag.\n"
        "[00:06] Gegenüber: Denn der Test fehlt noch komplett.\n"
        "[00:09] Ich: Klingt gut, machen wir.\n"
    )

    # The final Transkript: the same format without "Stand", the usual button text.
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    fertig = client.get(pfad).text
    kopiert = html.unescape(KOPIERTEXT.search(fertig).group(1))
    assert "Stand" not in kopiert and kopiert.startswith(f"Wochenplanung\n{datum}\n\n[00:00] Ich:")
    assert '<span class="knopf__text">Transkript kopieren</span>' in fertig
    assert "Stand bis" not in fertig


def test_live_area_is_served_as_a_fragment_for_voxa_js(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}/live"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()

    antwort = client.get(pfad)
    assert antwort.status_code == 200
    assert antwort.text.startswith(f'<div class="live" data-live-bereich="{besprechung["id"]}" data-transkribiert="2"')
    assert "<html" not in antwort.text and "Verwerfen" not in antwort.text
    assert antwort.text == LIVE_BEREICH.search(client.get(f"/besprechungen/{besprechung['id']}").text).group(0)
    assert client.get(pfad, params={"doppelte": "zeigen"}).text.count("zeile zeile--doppelt") == 2

    # Only while it runs, only for a recorded Besprechung.
    assert client.get("/besprechungen/unbekannt/live").status_code == 404
    gemischt = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()
    assert client.get(f"/besprechungen/{gemischt['id']}/live").status_code == 409
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    assert client.get(pfad).status_code == 409


def test_running_besprechung_offers_no_download_and_an_uploaded_one_no_live_area(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "transkript.md" not in page and "transkript.txt" not in page and "data-download" not in page
    assert client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt").status_code == 409

    gemischt = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()
    page = client.get(f"/besprechungen/{gemischt['id']}").text
    assert "data-live-bereich" not in page and "hinweis-live" not in page and "data-kopieren" not in page


def test_live_hint_says_so_while_the_rest_is_transcribed(tmp_path):
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    live = app.state.besprechungen.live_transkript(besprechung["id"])
    beim_aufnehmen = seiten.live_bereich(besprechung, live)
    beim_transkribieren = seiten.live_bereich({**besprechung, "status": "wird_transkribiert"}, live)
    assert "Live – wird während der Aufnahme ergänzt" in beim_aufnehmen
    assert "Live – wird beim Transkribieren ergänzt" in beim_transkribieren
    assert "während der Aufnahme" not in beim_transkribieren


def test_live_area_escapes_text_and_title_everywhere(tmp_path):
    boese = "</textarea><script>alert(1)</script> & <img src=x onerror=1>"
    client, app = make_client(
        tmp_path, FakeTranscriber(segments_for=lambda name: (Segment(0.0, 1.0, boese),))
    )
    besprechung = laufende_besprechung(client, boese)
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    pfad = f"/besprechungen/{besprechung['id']}"
    for antwort in (client.get(pfad).text, client.get(pfad + "/live").text):
        assert "<script>" not in antwort and "<img" not in antwort
        assert antwort.count("</textarea>") == 1  # the one that closes the text to copy
        assert boese in html.unescape(KOPIERTEXT.search(antwort).group(1))


# The script runs against a small fake DOM in node (engine/tests/live_harness.js).
HARNESS = Path(__file__).with_name("live_harness.js")
VOXA_JS = Path(__file__).parents[1] / "voxa_engine" / "web" / "static" / "voxa.js"


def node_lauf(tmp_path, name, **szenario) -> dict:
    datei = tmp_path / f"{name}.json"
    datei.write_text(json.dumps(szenario), encoding="utf-8")
    ergebnis = subprocess.run(
        ["node", str(HARNESS), str(VOXA_JS), str(datei)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    return json.loads(ergebnis.stdout)


def test_script_swaps_the_live_area_without_reloading_and_keeps_the_position(tmp_path):
    script = VOXA_JS.read_text(encoding="utf-8")
    # The pieces, also checked where node is not at hand.
    assert '"/live"' in script and "[data-live-bereich]" in script
    assert "snapshot.abschnitte_transkribiert !== Number(bereich.dataset.transkribiert)" in script
    assert "window.scrollTo(0, hoehe)" in script and "voxa-scroll:" in script
    assert "if (liveHolt) { liveNochmal = true; return; }" in script
    assert 'document.getElementById("kopiertext")' in script  # the text area is swapped, look it up on click

    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    start = LIVE_BEREICH.search(client.get(pfad).text).group(0)
    fragmente = []
    for spur, nummer, beginn, audio in (
        ("eigene", 0, 0.0, EIGENE_LANG), ("gegenueber", 0, 3.0, GEGENUEBER_LANG), ("eigene", 1, 10.0, EIGENE_LANG),
    ):
        upload(client, besprechung["id"], spur, nummer, beginn, audio)
        app.state.besprechungen.wait_idle()
        fragmente.append(client.get(pfad + "/live").text)

    lauf = node_lauf(
        tmp_path, "ergaenzen", start=start, fragmente=fragmente, scroll=400, gemerkt=None,
        phasen=["ergaenzen", "schub"],
    )
    assert lauf["quelleUrl"] == f"/api/besprechungen/{besprechung['id']}/status"
    live_url = f"/besprechungen/{besprechung['id']}/live"
    # One event for a new Abschnitt: one fetch, the area is swapped, the page is not reloaded.
    assert lauf["fetchesNachErstem"] == [live_url]
    erste = lauf["nachErstem"]
    assert erste["bereich"] == "1" and erste["neuGeladen"] == 0
    assert erste["label"].startswith("Stand bis ") and erste["deaktiviert"] is False
    assert erste["scrollTo"] == [400]  # the reading position is put back
    assert erste["zahlen"] == {"abschnitte_eingegangen": 2, "abschnitte_transkribiert": 1}
    assert erste["replaceState"] == 1  # the running search is applied to the new rows
    assert lauf["fetchesNachGleichem"] == 1  # same count again: nothing to do
    # A burst while a request is open: never two at once, one follow-up, ends on the latest.
    assert lauf["maxGleichzeitig"] == 1
    assert lauf["fetchesNachSchub"] == [live_url] * 3 and lauf["bereichNachSchub"] == "3"
    assert lauf["neuGeladen"] == 0

    # Story 4: the Besprechung ends, the page loads the final Transkript and goes back to the position.
    ende = node_lauf(tmp_path, "fertig", start=start, fragmente=fragmente, scroll=400, gemerkt=None, phasen=["fertig"])
    assert ende["neuGeladen"] == 1 and ende["quellenGeschlossen"] == 1
    assert ende["gespeichert"] == {"voxa-scroll:/besprechungen/abc": "400"}
    danach = node_lauf(tmp_path, "danach", start=start, fragmente=fragmente, scroll=0, gemerkt="321", phasen=[])
    assert danach["beimStartScrollTo"] == [321] and danach["gemerktNachStart"] is False
    ohne = node_lauf(tmp_path, "ohne", start=start, fragmente=fragmente, scroll=0, gemerkt=None, phasen=[])
    assert ohne["beimStartScrollTo"] == []


def test_script_follows_the_rows_in_view_when_rows_arrive_above_them(tmp_path):
    script = VOXA_JS.read_text(encoding="utf-8")
    assert "function zeilenImBild()" in script and "zeilenHalten(vorher, hoehe)" in script
    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = echo_client(tmp_path)
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    # The Gegenüber's Abschnitt covers the same minute: its rows land between the Ich rows.
    zeigen = {"doppelte": "zeigen"}
    start = LIVE_BEREICH.search(client.get(pfad, params=zeigen).text).group(0)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    fragment = client.get(pfad + "/live", params=zeigen).text
    # 380 px down, the rows are 50 px apart: Ich 00:03 is the first row in view. It and Ich 00:06
    # are doppelt now (their text changes), Ich 00:09 is two rows further down: so is the position.
    lauf = node_lauf(
        tmp_path, "zeilen", start=start, fragmente=[fragment], scroll=380, gemerkt=None,
        suche="?doppelte=zeigen", phasen=["zeilen"],
    )
    assert lauf["nachZeilen"]["fetches"] == [pfad + "/live?doppelte=zeigen"]
    assert lauf["nachZeilen"]["bereich"] == "2" and lauf["nachZeilen"]["neuGeladen"] == 0
    assert lauf["nachZeilen"]["scrollTo"] == [480]
    # Without the doppelte rows nothing is inserted above the one in view: the position stays.
    versteckt = client.get(pfad + "/live").text
    lauf = node_lauf(
        tmp_path, "zeilen-versteckt", start=start, fragmente=[versteckt], scroll=380, gemerkt=None,
        phasen=["zeilen"],
    )
    assert lauf["nachZeilen"]["scrollTo"] == [380]


# -- Unsichere segments: the switch, copy and download, the Spur without text ------------

# The Gegenüber's Abschnitt ends at 8 s: "Spuk im Nirgendwo." at 8.5 s starts after it, so it is unsicher.
UNSICHERE_SEGMENTS = {
    **ECHO_SEGMENTS,
    "gegenueber-00000.wav": ECHO_SEGMENTS["gegenueber-00000.wav"] + (Segment(5.5, 7.0, "Spuk im Nirgendwo."),),
}
ZEILEN = re.compile(r'<div class="zeile(?: zeile--doppelt)?(?: zeile--unsicher)?"[^>]*>(.*?)</div></div>')
UNSICHERE_ZEILE = '[00:08] Gegenüber: Spuk im Nirgendwo.\n'
DOPPELTE_ZEILEN = (
    "[00:03] Ich: Wir verschieben das Release auf Freitag.\n",
    "[00:06] Ich: der Test fehlt noch komplett\n",
)


def unsichere_echo_besprechung(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=UNSICHERE_SEGMENTS.__getitem__))
    return client, echo_besprechung(client, app)


def test_unsichere_segmente_can_be_shown_like_the_doppelten_and_both_switches_combine(tmp_path):
    client, besprechung = unsichere_echo_besprechung(tmp_path)
    pfad = f"/besprechungen/{besprechung['id']}"
    d, u = "doppelte=zeigen", "unsichere=zeigen"

    def hinweise(page):
        return re.findall(r'<p class="(hinweis-(?:doppelt|unsicher))">(.*?)</p>', page)

    # Default: both hidden, each link switches only its own kind.
    page = client.get(pfad).text
    assert len(ZEILEN.findall(page)) == 4 and "Spuk im Nirgendwo." not in page
    assert hinweise(page) == [
        ("hinweis-doppelt", f'2 doppelte Ich-Segmente ausgeblendet · <a href="{pfad}?{d}">Anzeigen</a>'),
        ("hinweis-unsicher", f'1 unsicheres Segment ausgeblendet · <a href="{pfad}?{u}">Anzeigen</a>'),
    ]
    assert 'name="doppelte"' not in page and 'name="unsichere"' not in page

    # Only the unsicheren shown: muted row with its line; the link of the doppelten keeps the switch.
    page = client.get(pfad, params={"unsichere": "zeigen"}).text
    zeilen = re.findall(r'<div class="zeile zeile--unsicher">(.*?)</div></div>', page)
    assert len(ZEILEN.findall(page)) == 5 and len(zeilen) == 1
    assert "Spuk im Nirgendwo." in zeilen[0] and '<span class="meta">Unsicher erkannt</span>' in zeilen[0]
    assert "zelle--gegenueber" in zeilen[0] and "zeile--doppelt" not in page
    assert hinweise(page) == [
        ("hinweis-doppelt", f'2 doppelte Ich-Segmente ausgeblendet · <a href="{pfad}?{d}&amp;{u}">Anzeigen</a>'),
        ("hinweis-unsicher", f'1 unsicheres Segment eingeblendet · <a href="{pfad}">Ausblenden</a>'),
    ]
    assert '<input type="hidden" name="unsichere" value="zeigen">' in page and 'name="doppelte"' not in page

    # Only the doppelten shown: the unsicheren stay hidden, their link keeps the other switch.
    page = client.get(pfad, params={"doppelte": "zeigen"}).text
    assert len(ZEILEN.findall(page)) == 6 and "Spuk im Nirgendwo." not in page
    assert hinweise(page) == [
        ("hinweis-doppelt", f'2 doppelte Ich-Segmente eingeblendet · <a href="{pfad}">Ausblenden</a>'),
        ("hinweis-unsicher", f'1 unsicheres Segment ausgeblendet · <a href="{pfad}?{d}&amp;{u}">Anzeigen</a>'),
    ]

    # Both shown: every link hides its own kind, the search form keeps both, the search keeps its term.
    page = client.get(pfad, params={"doppelte": "zeigen", "unsichere": "zeigen"}).text
    assert len(ZEILEN.findall(page)) == 7
    assert hinweise(page) == [
        ("hinweis-doppelt", f'2 doppelte Ich-Segmente eingeblendet · <a href="{pfad}?{u}">Ausblenden</a>'),
        ("hinweis-unsicher", f'1 unsicheres Segment eingeblendet · <a href="{pfad}?{d}">Ausblenden</a>'),
    ]
    assert '<input type="hidden" name="doppelte" value="zeigen">' in page
    assert '<input type="hidden" name="unsichere" value="zeigen">' in page
    gesucht = client.get(pfad, params={"doppelte": "zeigen", "unsichere": "zeigen", "q": "spuk"}).text
    assert f'<a href="{pfad}?{u}&amp;q=spuk">Ausblenden</a>' in gesucht
    assert f'<a href="{pfad}?{d}&amp;q=spuk">Ausblenden</a>' in gesucht
    assert "1 Treffer" in gesucht
    assert "1 Treffer" not in client.get(pfad, params={"q": "spuk"}).text.replace("0 Treffer", "")

    # The live search of voxa.js updates the links of both hints.
    script = client.get("/static/voxa.js").text
    assert 'document.querySelectorAll(".hinweis-doppelt a, .hinweis-unsicher a")' in script

    # One unsicheres Segment says so in the singular, none shows no hint.
    client, app = make_client(tmp_path / "ohne")
    page = client.get(f"/besprechungen/{fertige_besprechung(client, app)['id']}").text
    assert "hinweis-unsicher" not in page and "zeile--unsicher" not in page


def test_copy_text_and_download_follow_the_unsichere_switch_alone_and_combined(tmp_path):
    client, besprechung = unsichere_echo_besprechung(tmp_path)
    datum = datum_text(besprechung["erstellt_am"])
    basis = f"/api/besprechungen/{besprechung['id']}"
    kopf = f"Ohne Headset\n{datum}\n\n"
    ich0, g3, g6, ich9 = (
        "[00:00] Ich: Hallo zusammen.\n",
        "[00:03] Gegenüber: Wir verschieben das Release auf Freitag.\n",
        "[00:06] Gegenüber: Denn der Test fehlt noch komplett.\n",
        "[00:09] Ich: Klingt gut, machen wir.\n",
    )
    erwartet = {
        (False, False): kopf + ich0 + g3 + g6 + ich9,
        (False, True): kopf + ich0 + g3 + g6 + UNSICHERE_ZEILE + ich9,
        (True, False): kopf + ich0 + g3 + DOPPELTE_ZEILEN[0] + g6 + DOPPELTE_ZEILEN[1] + ich9,
        (True, True): kopf + ich0 + g3 + DOPPELTE_ZEILEN[0] + g6 + DOPPELTE_ZEILEN[1] + UNSICHERE_ZEILE + ich9,
    }
    for (doppelte, unsichere), text in erwartet.items():
        params = {**({"doppelte": "zeigen"} if doppelte else {}), **({"unsichere": "zeigen"} if unsichere else {})}
        query = "".join(f"{'?' if i == 0 else '&amp;'}{name}=zeigen" for i, name in enumerate(params))
        assert client.get(f"{basis}/transkript.txt", params=params).text == text
        md = client.get(f"{basis}/transkript.md", params=params).text
        assert ("Spuk im Nirgendwo." in md) is unsichere
        assert ("**[00:03] Ich:** Wir verschieben" in md) is doppelte
        if unsichere:
            assert "**[00:08] Gegenüber:** Spuk im Nirgendwo." in md
        page = client.get(f"/besprechungen/{besprechung['id']}", params=params).text
        assert html.unescape(KOPIERTEXT.search(page).group(1)) == text
        for endung in ("md", "txt"):
            assert f'<a href="{basis}/transkript.{endung}{query.replace("&amp;", "&")}" download>' in page
        assert f'<a href="{basis}/transkript.txt{query.replace("&amp;", "&")}" download>.txt</a>' in page


def test_running_besprechung_follows_the_unsichere_switch_in_view_copy_and_fragment(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: UNSICHERE_SEGMENTS.get(name, ())))
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    u = "unsichere=zeigen"

    page = client.get(pfad).text
    assert "Spuk im Nirgendwo." not in page and "Spuk im Nirgendwo." not in KOPIERTEXT.search(page).group(1)
    assert f'1 unsicheres Segment ausgeblendet · <a href="{pfad}?{u}">Anzeigen</a>' in page
    zeigen = client.get(pfad, params={"unsichere": "zeigen"}).text
    assert zeigen.count("zeile zeile--unsicher") == 1 and "Unsicher erkannt" in zeigen
    assert UNSICHERE_ZEILE in html.unescape(KOPIERTEXT.search(zeigen).group(1))
    assert f'<a href="{pfad}">Ausblenden</a>' in zeigen
    assert '<input type="hidden" name="unsichere" value="zeigen">' in zeigen

    # The fragment voxa.js fetches follows the parameter, alone and with the other switch.
    fragment = f"{pfad}/live"
    assert "zeile--unsicher" not in client.get(fragment).text
    assert client.get(fragment, params={"unsichere": "zeigen"}).text.count("zeile zeile--unsicher") == 1
    beide = client.get(fragment, params={"unsichere": "zeigen", "doppelte": "zeigen"}).text
    assert beide.count("zeile zeile--unsicher") == 1 and beide.count("zeile zeile--doppelt") == 2

    # Once finished, the final Transkript shows the same rows.
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    assert RASTER.search(client.get(pfad, params={"unsichere": "zeigen"}).text).group(0) == RASTER.search(zeigen).group(0)


def test_live_copy_button_is_disabled_when_every_segment_is_hidden(tmp_path):
    only_unsicher = {"gegenueber-00000.wav": (Segment(5.0, 6.0, "Nur Spuk."),)}
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: only_unsicher.get(name, ())))
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "gegenueber", 0, 0.0, GEGENUEBER)  # 1 s: the segment starts after its end
    app.state.besprechungen.wait_idle()
    assert app.state.besprechungen.live_transkript(besprechung["id"])["segmente"][0]["unsicher"] is True

    page = client.get(pfad).text
    assert re.search(r"<button[^>]*data-kopieren disabled>", page) and "data-kopier-leer" in page
    assert "Bisher wurde kein Text erkannt." in page
    assert "data-kopier-leer" in client.get(f"{pfad}/live").text
    # Shown, there is something to copy.
    page = client.get(pfad, params={"unsichere": "zeigen"}).text
    assert not re.search(r"<button[^>]*data-kopieren disabled>", page) and "data-kopier-leer" not in page
    assert "Nur Spuk." in html.unescape(KOPIERTEXT.search(page).group(1))
    assert "data-kopier-leer" not in client.get(f"{pfad}/live", params={"unsichere": "zeigen"}).text


def test_script_fetches_the_live_area_with_both_switches_and_follows_the_unsichere_rows(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: UNSICHERE_SEGMENTS.get(name, ())))
    besprechung = laufende_besprechung(client)
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    zeigen = {"doppelte": "zeigen", "unsichere": "zeigen"}
    start = LIVE_BEREICH.search(client.get(pfad, params=zeigen).text).group(0)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    fragment = client.get(pfad + "/live", params=zeigen).text
    assert "zeile zeile--unsicher" in fragment
    # Ich 00:09 was the fourth row, now it is the seventh (two doppelte, one unsichere and two
    # Gegenüber rows came in above it, one row down): the rows are found by their text, 150 px further down.
    lauf = node_lauf(
        tmp_path, "unsichere", start=start, fragmente=[fragment], scroll=380, gemerkt=None,
        suche="?doppelte=zeigen&unsichere=zeigen", phasen=["zeilen"],
    )
    assert lauf["nachZeilen"]["fetches"] == [pfad + "/live?doppelte=zeigen&unsichere=zeigen"]
    assert lauf["nachZeilen"]["neuGeladen"] == 0
    assert lauf["nachZeilen"]["scrollTo"] == [530]
    lauf = node_lauf(
        tmp_path, "unsichere-allein", start=start, fragmente=[fragment], scroll=380, gemerkt=None,
        suche="?unsichere=zeigen", phasen=["zeilen"],
    )
    assert lauf["nachZeilen"]["fetches"] == [pfad + "/live?unsichere=zeigen"]


# A Spur is "without text" when it has at least 5 transcribed Abschnitte and no visible segment.
KURZ = tone_wav(1.0)


def spuren_besprechung(tmp_path, eigene: int, gegenueber: int, segmente=None, *, fertig=True):
    """A Besprechung with that many Abschnitte per Spur; `segmente` maps a Spur to its segments of Abschnitt 0."""
    segmente = segmente or {}
    client, app = make_client(
        tmp_path,
        FakeTranscriber(
            segments_for=lambda name: segmente.get(name.split("-")[0], ()) if name.endswith("-00000.wav") else ()
        ),
    )
    besprechung = client.post("/api/besprechungen", json={"titel": "Stille Spur"}).json()
    for spur, anzahl in (("eigene", eigene), ("gegenueber", gegenueber)):
        for nummer in range(anzahl):
            assert upload(client, besprechung["id"], spur, nummer, nummer * 60.0, KURZ).status_code == 202
    app.state.besprechungen.wait_idle()
    if fertig:
        client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
        app.state.besprechungen.wait_idle()
    return client, besprechung["id"]


def test_spur_without_text_is_named_from_five_transcribed_abschnitte(tmp_path):
    ich = (Segment(0.1, 0.9, "Ich rede, das Gegenüber schweigt."),)
    client, bid = spuren_besprechung(tmp_path / "fuenf", 5, 5, {"eigene": ich})
    page = client.get(f"/besprechungen/{bid}").text
    assert '<p class="hinweis-spur">Gegenüber-Spur ohne Text</p>' in page
    assert "Eigene Spur ohne Text" not in page

    client, bid = spuren_besprechung(tmp_path / "eigene", 5, 5, {"gegenueber": (Segment(0.1, 0.9, "Nur ich schweige."),)})
    page = client.get(f"/besprechungen/{bid}").text
    assert '<p class="hinweis-spur">Eigene Spur ohne Text</p>' in page and "Gegenüber-Spur ohne" not in page

    client, bid = spuren_besprechung(tmp_path / "beide", 5, 5)
    page = client.get(f"/besprechungen/{bid}").text
    assert page.count('class="hinweis-spur"') == 2
    assert "Eigene Spur ohne Text" in page and "Gegenüber-Spur ohne Text" in page


def test_spur_without_text_needs_five_abschnitte_and_no_visible_segment(tmp_path):
    ich = (Segment(0.1, 0.9, "Ich rede."),)
    # Four transcribed Abschnitte: too few to tell.
    client, bid = spuren_besprechung(tmp_path / "vier", 5, 4, {"eigene": ich})
    assert "hinweis-spur" not in client.get(f"/besprechungen/{bid}").text
    # A visible segment: no hint.
    client, bid = spuren_besprechung(tmp_path / "sichtbar", 5, 5, {"eigene": ich, "gegenueber": (Segment(0.1, 0.9, "Auch da."),)})
    assert "hinweis-spur" not in client.get(f"/besprechungen/{bid}").text

    # Only an unsicheres segment (it starts after its Abschnitt): not visible, so the hint stays,
    # also when the switch shows the segment; the hint refers to the default view.
    unsicher = {"eigene": ich, "gegenueber": (Segment(5.0, 6.0, "Spuk."),)}
    client, bid = spuren_besprechung(tmp_path / "unsicher", 5, 5, unsicher)
    for params in ({}, {"unsichere": "zeigen"}):
        page = client.get(f"/besprechungen/{bid}", params=params).text
        assert "Gegenüber-Spur ohne Text" in page
    assert "Spuk." in client.get(f"/besprechungen/{bid}", params={"unsichere": "zeigen"}).text

    # The Gemischte Spur has none, however empty it is.
    client, app = make_client(tmp_path / "gemischt", FakeTranscriber(segments_for=lambda name: ()))
    besprechung = client.post("/api/besprechungen", json={"spuren": ["gemischt"]}).json()
    for nummer in range(5):
        assert upload(client, besprechung["id"], "gemischt", nummer, nummer * 60.0, KURZ).status_code == 202
    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "hinweis-spur" not in page and "Im Transkript steht kein Text." in page


def test_spur_with_only_doppelte_segments_counts_as_without_text():
    spuren = [
        {"spur": art, "sprecher": art, "abschnitte_transkribiert": 5} for art in ("eigene", "gegenueber")
    ]
    besprechung = {"spuren": spuren}
    segment = {"spur": "eigene", "doppelt": True, "unsicher": False, "text": "Echo."}
    transkript = {"segmente": [segment, {**segment, "spur": "gegenueber", "doppelt": False, "text": "Da."}]}
    assert seiten._spur_ohne_text_hinweis(besprechung, transkript) == (
        '<p class="hinweis-spur">Eigene Spur ohne Text</p>'
    )


def test_running_besprechung_names_a_silent_spur_in_the_live_area(tmp_path):
    ich = (Segment(0.1, 0.9, "Ich rede."),)
    client, bid = spuren_besprechung(tmp_path / "live", 5, 5, {"eigene": ich}, fertig=False)
    page = client.get(f"/besprechungen/{bid}").text
    assert '<p class="hinweis-spur">Gegenüber-Spur ohne Text</p>' in page
    assert '<p class="hinweis-spur">Gegenüber-Spur ohne Text</p>' in client.get(f"/besprechungen/{bid}/live").text

    client, bid = spuren_besprechung(tmp_path / "live-vier", 5, 4, {"eigene": ich}, fertig=False)
    assert "hinweis-spur" not in client.get(f"/besprechungen/{bid}").text


# -- The list refreshes itself (Story 8) ----------------------------------------------

SIGNATUR = re.compile(r'data-liste-signatur="([0-9a-f]+)"')


def signatur(text: str) -> str:
    return SIGNATUR.search(text).group(1)


def test_list_fragment_has_a_signature_that_changes_only_with_the_list(tmp_path):
    client, app = make_client(tmp_path)
    leer = client.get("/besprechungen/liste")
    assert leer.status_code == 200 and leer.headers["content-type"].startswith("text/html")
    assert leer.text.startswith('<p class="leer" data-liste-signatur="') and "Noch keine Besprechungen." in leer.text

    fertig = fertige_besprechung(client, app)
    laufend = laufende_besprechung(client, "Planung")
    erste = client.get("/besprechungen/liste").text
    assert erste.startswith('<ul class="liste" data-liste-signatur="') and erste.endswith("</ul>")
    assert "<html" not in erste and "<form" not in erste  # the list only, not the page
    assert erste.index("Planung") < erste.index("Abstimmung Release")
    assert "Wird aufgenommen" in erste and "Fertig" in erste
    assert signatur(erste) != signatur(leer.text)
    # The page carries the same signature: voxa.js compares what it shows with what it fetches.
    seite = client.get("/besprechungen").text
    assert signatur(seite) == signatur(erste) and erste in seite

    # Without a change the signature is the same ...
    assert signatur(client.get("/besprechungen/liste").text) == signatur(erste)
    # ... and each change shows in it: a new Besprechung, a new status, a new title.
    neu = laufende_besprechung(client, "Neue Runde")
    mit_neuer = client.get("/besprechungen/liste").text
    assert "Neue Runde" in mit_neuer and signatur(mit_neuer) != signatur(erste)
    upload(client, laufend["id"], "eigene", 0, 0.0, EIGENE_LANG)
    assert client.post(f"/api/besprechungen/{laufend['id']}/beenden").status_code == 202
    app.state.besprechungen.wait_idle()
    nach_status = client.get("/besprechungen/liste").text
    assert mit_neuer.count("Wird aufgenommen") == 2 and nach_status.count("Wird aufgenommen") == 1
    assert signatur(nach_status) != signatur(mit_neuer)
    client.patch(f"/api/besprechungen/{neu['id']}", json={"titel": "Zweite Runde"})
    nach_titel = client.get("/besprechungen/liste").text
    assert "Zweite Runde" in nach_titel and signatur(nach_titel) != signatur(nach_status)
    assert signatur(client.get("/besprechungen/liste").text) == signatur(nach_titel)

    # The selected one is marked as on the detail page, whose list is the same fragment.
    gewaehlt = client.get("/besprechungen/liste", params={"ausgewaehlt": fertig["id"]}).text
    assert gewaehlt.count("eintrag--ausgewaehlt") == 1 and nach_titel.count("eintrag--ausgewaehlt") == 0
    detail = client.get(f"/besprechungen/{fertig['id']}").text
    assert gewaehlt in detail and signatur(detail) == signatur(gewaehlt)


def test_list_fragment_is_not_taken_for_a_besprechung_and_follows_the_host_protection(tmp_path):
    client, app = make_client(tmp_path)
    fertige_besprechung(client, app)
    assert client.get("/besprechungen/unbekannt").status_code == 404
    assert client.get("/besprechungen/liste").status_code == 200
    for host in ("evil.example", "127.0.0.1.evil.example", "testserver"):
        antwort = client.get("/besprechungen/liste", headers={"Host": host})
        assert antwort.status_code == 400 and "Abstimmung Release" not in antwort.text, host
    assert client.get("/besprechungen/liste", headers={"Host": "localhost:8080"}).status_code == 200


def test_list_fragment_escapes_the_title(tmp_path):
    client, _ = make_client(tmp_path)
    boese = '<img src=x onerror="alert(1)"> & <script>'
    laufende_besprechung(client, boese)
    fragment = client.get("/besprechungen/liste").text
    assert "<img" not in fragment and "<script>" not in fragment and html.escape(boese) in fragment


def liste_node_lauf(tmp_path, name, **szenario) -> dict:
    datei = tmp_path / f"{name}.json"
    datei.write_text(json.dumps(szenario), encoding="utf-8")
    ergebnis = subprocess.run(
        ["node", str(LISTE_HARNESS), str(VOXA_JS), str(datei)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    return json.loads(ergebnis.stdout)


LISTE_HARNESS = Path(__file__).with_name("liste_harness.js")


def test_script_swaps_the_list_without_reloading_and_keeps_search_scroll_and_focus(tmp_path):
    script = VOXA_JS.read_text(encoding="utf-8")
    # The pieces, also checked where node is not at hand.
    assert '"/besprechungen/liste"' in script and "data-liste-signatur" in script
    assert 'document.visibilityState === "visible"' in script and "}, 5000);" in script
    assert "if (listeHolt) { listeNochmal = true; return; }" in script
    assert "neu[1] === alt.dataset.listeSignatur" in script
    assert "window.scrollTo(0, hoehe)" in script and "seitenleiste.scrollTop = leistenHoehe" in script

    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = make_client(tmp_path)
    alt = fertige_besprechung(client, app)
    laufend = laufende_besprechung(client, "Planung")
    start = client.get("/besprechungen/liste", params={"ausgewaehlt": alt["id"]}).text
    neu = laufende_besprechung(client, "Neue Runde")
    mit_neuer = client.get("/besprechungen/liste", params={"ausgewaehlt": alt["id"]}).text
    abfrage = f"/besprechungen/liste?ausgewaehlt={alt['id']}"

    # Positive and negative: an unchanged list is fetched but not swapped (nothing flickers).
    gleich = liste_node_lauf(
        tmp_path, "gleich", start=start, fragmente=[start], scroll=400, leiste=120, phasen=["unveraendert"],
    )
    assert gleich["intervall"] == 5000
    assert gleich["unveraendert"]["fetches"] == [abfrage]
    assert gleich["unveraendert"]["gesetzt"] == 0 and gleich["unveraendert"]["neuGeladen"] == 0

    # A new Besprechung: swapped once, the page is not reloaded, the positions are put back.
    lauf = liste_node_lauf(
        tmp_path, "neu", start=start, fragmente=[mit_neuer], scroll=400, leiste=120, phasen=["neu"],
    )
    assert lauf["fetchesVorAntwort"] == [abfrage]
    danach = lauf["nachNeu"]
    assert danach["gesetzt"] == 1 and danach["neuGeladen"] == 0
    assert [eintrag[0] for eintrag in danach["versteckt"]] == [neu["id"], laufend["id"], alt["id"]]
    assert danach["scrollY"] == 400 and danach["leiste"] == 120
    # The new running Besprechung gets its status source; the ones that run already keep theirs.
    assert f"/api/besprechungen/{neu['id']}/status" in lauf["quellenNachNeu"]
    assert lauf["quellenNachNeu"].count(f"/api/besprechungen/{laufend['id']}/status") == 1

    # The search stays: the typed word, the title filter and the Transkript hit found by the API.
    suche = liste_node_lauf(
        tmp_path, "suche", start=start, fragmente=[mit_neuer], scroll=400, leiste=120,
        api={"zzz": [laufend["id"]]}, tippen="zzz", phasen=["tippen", "neu"],
    )
    assert suche["nachTippen"]["versteckt"] == [[laufend["id"], False], [alt["id"], True]]
    sofort = suche["nachNeuSofort"]  # the new list is in, the Transkript search is not answered yet
    assert sofort["suchwert"] == "zzz" and sofort["fokus"] == []  # nobody took the focus from the field
    assert sofort["versteckt"] == [[neu["id"], True], [laufend["id"], False], [alt["id"], True]]
    assert suche["nachNeu"]["versteckt"] == sofort["versteckt"]
    assert suche["nachNeu"]["fetches"].count("/api/besprechungen?q=zzz") == 2  # asked again for the new list
    assert suche["nachNeu"]["scrollY"] == 400 and suche["nachNeu"]["leiste"] == 120
    # Without a word nothing is hidden.
    assert [h for _, h in lauf["nachNeu"]["versteckt"]] == [False, False, False]

    # The focus on an entry of the list stays on that entry.
    fokus = liste_node_lauf(
        tmp_path, "fokus", start=start, fragmente=[mit_neuer], scroll=0, leiste=0, fokus=alt["id"], phasen=["neu"],
    )
    assert fokus["nachNeu"]["fokus"] == [alt["id"]]

    # A running Besprechung that is gone from the list (deleted): its status source is closed, not left open.
    ohne_laufende = seiten.liste_block(
        [b for b in app.state.besprechungen.liste() if b["id"] != laufend["id"]], alt["id"], ""
    )
    weg = liste_node_lauf(
        tmp_path, "weg", start=start, fragmente=[ohne_laufende], scroll=0, leiste=0, phasen=["neu"],
    )
    assert weg["quellenGeschlossen"] == [f"/api/besprechungen/{laufend['id']}/status"]

    # Only while the page is visible; coming back fetches at once.
    verborgen = liste_node_lauf(
        tmp_path, "verborgen", start=start, fragmente=[mit_neuer], scroll=0, leiste=0, phasen=["verborgen"],
    )
    assert verborgen["fetchesWaehrendVerborgen"] == 0 and verborgen["fetchesBeimZurueckkommen"] == 1

    # A burst: never two requests at once, one follow-up.
    schub = liste_node_lauf(
        tmp_path, "schub", start=start, fragmente=[start], scroll=0, leiste=0, phasen=["schub"],
    )
    assert schub["maxGleichzeitig"] == 1 and schub["fetchesImSchub"] == 2


def test_script_swaps_the_list_when_a_status_changes_but_reloads_the_page_of_its_own_besprechung(tmp_path):
    script = VOXA_JS.read_text(encoding="utf-8")
    assert "seitenleiste.contains(el)" in script and "listeAktualisieren();" in script

    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = make_client(tmp_path)
    fertige_besprechung(client, app)
    laufend = laufende_besprechung(client, "Planung")
    start = client.get("/besprechungen/liste").text
    liste = app.state.besprechungen.liste()
    umgestellt = [{**b, "status": "wird_transkribiert"} if b["id"] == laufend["id"] else b for b in liste]
    danach = seiten.liste_block(umgestellt, None, "")
    assert 'data-status="wird_transkribiert"' in danach and signatur(danach) != signatur(start)
    quelle = f"/api/besprechungen/{laufend['id']}/status"

    # On the list page (or another Besprechung's page) only the list changes.
    lauf = liste_node_lauf(
        tmp_path, "status", start=start, fragmente=[danach], scroll=300, leiste=40,
        statusId=laufend["id"], statusNeu="wird_transkribiert", phasen=["status"],
    )
    assert lauf["quelleGefunden"] and lauf["neuGeladen"] == 0
    assert lauf["fetchesNachStatus"] == ["/besprechungen/liste"]
    assert lauf["nachStatus"]["gesetzt"] == 1 and lauf["nachStatus"]["neuGeladen"] == 0
    assert lauf["nachStatus"]["scrollY"] == 300 and lauf["nachStatus"]["leiste"] == 40
    # The old source is closed, the one for the new state is opened: it goes on with the progress.
    assert lauf["quellenGeschlossen"] == [quelle] and lauf["quellenNachStatus"].count(quelle) == 2

    # On its own page the main part changes with the status: that page is loaded again, the list is not fetched.
    eigene = liste_node_lauf(
        tmp_path, "eigene", start=start, fragmente=[danach], scroll=300, leiste=40,
        haupt={"id": laufend["id"], "status": "laeuft"},
        statusId=laufend["id"], statusNeu="wird_transkribiert", phasen=["status"],
    )
    assert eigene["neuGeladen"] == 1 and eigene["fetchesNachStatus"] == []


def test_detail_page_names_the_state_of_the_audio(tmp_path):
    from datetime import datetime, timedelta, timezone

    client, app = make_client(tmp_path, audio_aufbewahrung_tage=7)
    besprechung = fertige_besprechung(client, app)
    fertig = datetime.strptime(besprechung["transkript_fertig_am"], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    datum = (fertig + timedelta(days=7)).astimezone().strftime("%d.%m.")

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert f"Audio bis {datum} aufbewahrt" in page

    with app.state.database_lock:
        app.state.besprechungen.audio_aufraeumen(fertig + timedelta(days=8))
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert "Audio gelöscht" in page and "aufbewahrt" not in page

    assert "7 Tage erhalten" in client.get("/hochladen").text


# -- Äußerungen: following segments of one Spur are read as one ----------------------------


def seg(spur, start, end, text, *, unsicher=False, doppelt=False) -> dict:
    return {
        "spur": spur, "sprecher": "Ich" if spur == "eigene" else "Gegenüber", "start": start, "end": end,
        "text": text, "unsicher": unsicher, "doppelt": doppelt,
    }


def texte(segmente) -> list[str]:
    return [s["text"] for s in aeusserungen(segmente)]


def test_aeusserung_joins_segments_with_a_gap_under_one_second():
    assert texte([seg("eigene", 0.0, 2.0, "Also"), seg("eigene", 2.99, 4.0, "los")]) == ["Also los"]
    assert texte([seg("eigene", 0.0, 2.0, "Also"), seg("eigene", 3.01, 4.0, "los")]) == ["Also", "los"]
    # Exactly one second is no join; overlapping segments are.
    assert texte([seg("eigene", 0.0, 2.0, "Also"), seg("eigene", 3.0, 4.0, "los")]) == ["Also", "los"]
    assert texte([seg("eigene", 0.0, 2.0, "Also"), seg("eigene", 1.5, 4.0, "los")]) == ["Also los"]
    # Start of the first, end of the last, texts with a space; the input stays as it is.
    eingabe = [seg("eigene", 1.0, 2.0, "a"), seg("eigene", 2.5, 3.0, "b"), seg("eigene", 3.2, 4.5, "c")]
    ergebnis = aeusserungen(eingabe)
    assert [(s["start"], s["end"], s["text"]) for s in ergebnis] == [(1.0, 4.5, "a b c")]
    assert [s["text"] for s in eingabe] == ["a", "b", "c"] and eingabe[0]["end"] == 2.0


def test_aeusserung_is_split_by_a_visible_segment_that_begins_in_between_on_the_other_spur():
    ich1, ich2 = seg("eigene", 0.0, 2.0, "Ich eins"), seg("eigene", 2.6, 3.0, "Ich zwei")
    # Begins between the two starts, even while the first Ich segment is still running.
    assert texte([ich1, seg("gegenueber", 1.5, 2.2, "Hm"), ich2]) == ["Ich eins", "Hm", "Ich zwei"]
    assert texte([ich1, seg("gegenueber", 2.1, 2.3, "Hm"), ich2]) == ["Ich eins", "Hm", "Ich zwei"]
    # One that began before the first and ends in between does not split: it is not in between.
    assert texte([seg("gegenueber", 0.0, 2.3, "Lang"), ich1, ich2]) == ["Lang", "Ich eins Ich zwei"]
    # Each Spur is joined on its own when they take turns.
    wechsel = [seg("eigene", 0.0, 1.0, "a"), seg("eigene", 1.2, 2.0, "b"), seg("gegenueber", 2.2, 3.0, "c"),
               seg("gegenueber", 3.2, 4.0, "d")]
    assert texte(wechsel) == ["a b", "c d"]


def test_aeusserung_ends_after_45_seconds_at_the_latest():
    assert texte([seg("eigene", 0.0, 20.0, "a"), seg("eigene", 20.5, 45.0, "b")]) == ["a b"]
    assert texte([seg("eigene", 0.0, 20.0, "a"), seg("eigene", 20.5, 45.01, "b")]) == ["a", "b"]
    # The segment that does not fit starts a new Äußerung that joins on.
    kette = [seg("eigene", 0.0, 30.0, "a"), seg("eigene", 30.5, 50.0, "b"), seg("eigene", 50.5, 60.0, "c")]
    assert texte(kette) == ["a", "b c"]


def test_hidden_segments_do_not_split_but_their_gap_counts_and_shown_ones_are_never_joined():
    transkript = {"segmente": [
        seg("eigene", 0.0, 2.0, "a"),
        seg("gegenueber", 2.2, 2.8, "unsicher weg", unsicher=True),  # hidden: no split ...
        seg("gegenueber", 2.3, 2.9, "doppelt weg", doppelt=True),
        seg("eigene", 2.5, 3.0, "b"),  # ... the gap is 0.5 s
        seg("eigene", 3.1, 4.0, "c", unsicher=True),  # hidden: the gap to the next counts
        seg("eigene", 5.5, 6.0, "d"),
        seg("eigene", 6.2, 7.0, "e"),
    ]}
    assert [s["text"] for s in sichtbare_aeusserungen(transkript)] == ["a b", "d e"]
    # Shown, they stay single cells and split their Spur as well as the other one.
    assert [s["text"] for s in sichtbare_aeusserungen(transkript, True, True)] == [
        "a", "unsicher weg", "doppelt weg", "b", "c", "d e",
    ]
    assert [s["text"] for s in sichtbare_aeusserungen(transkript, False, True)] == [
        "a", "unsicher weg", "b", "c", "d e",
    ]
    assert [s["text"] for s in sichtbare_aeusserungen(transkript, True, False)] == ["a", "doppelt weg", "b", "d e"]
    # The gap counts from the visible ones: a hidden segment in between does not bridge it.
    luecke = {"segmente": [seg("eigene", 0.0, 1.0, "x"), seg("eigene", 1.2, 2.0, "y", unsicher=True),
                           seg("eigene", 2.5, 3.0, "z")]}
    assert [s["text"] for s in sichtbare_aeusserungen(luecke)] == ["x", "z"]


# The Ich segments at 1.0 and 3.0 s are one Äußerung; the Gegenüber's at 3.5 s splits the next one off.
AEUSSERUNG_SEGMENTS = {
    "eigene-00000.wav": (
        Segment(1.0, 2.5, "Also,"),
        Segment(3.0, 4.0, "ich denke, wir"),
        Segment(4.2, 5.0, "starten Montag."),
        Segment(9.0, 10.0, "Fertig."),
        Segment(64.6, 65.8, "Gut."),
        Segment(66.5, 67.0, "Spuk."),  # starts after the end of the Abschnitt: unsicher, never joined
    ),
    "gegenueber-00000.wav": (Segment(0.5, 1.0, "Moment bitte."),),
}
AEUSSERUNG_ZEILEN = (
    "[00:01] Ich: Also, ich denke, wir\n",
    "[00:03] Gegenüber: Moment bitte.\n",
    "[00:04] Ich: starten Montag.\n",
    "[00:09] Ich: Fertig.\n",
    "[01:04] Ich: Gut.\n",
)


def aeusserung_besprechung(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: AEUSSERUNG_SEGMENTS.get(name, ())))
    return client, app, fertige_besprechung(client, app, "Planung")


def test_page_copy_and_export_read_aeusserungen_while_the_api_keeps_the_segments(tmp_path):
    client, app, besprechung = aeusserung_besprechung(tmp_path)
    pfad = f"/besprechungen/{besprechung['id']}"
    basis = f"/api/besprechungen/{besprechung['id']}"
    kopf = f"Planung\n{datum_text(besprechung['erstellt_am'])}\n\n"
    unsicher = "[01:06] Ich: Spuk.\n"

    # The API: segments as stored.
    segmente = client.get(f"{basis}/transkript").json()["segmente"]
    assert [s["text"] for s in segmente if s["spur"] == "eigene"] == [
        "Also,", "ich denke, wir", "starten Montag.", "Fertig.", "Gut.", "Spuk.",
    ]
    assert segmente[-1]["unsicher"] is True

    page = client.get(pfad).text
    assert len(ZEILEN.findall(page)) == 5 and page.count("zelle zelle--eigene") == 4
    assert "Also, ich denke, wir</p>" in page and "Also,</p>" not in page
    assert '<span class="zeit mono">00:01</span>' in page
    assert html.unescape(KOPIERTEXT.search(page).group(1)) == kopf + "".join(AEUSSERUNG_ZEILEN)
    assert client.get(f"{basis}/transkript.txt").text == kopf + "".join(AEUSSERUNG_ZEILEN)
    md = client.get(f"{basis}/transkript.md").text
    assert "**[00:01] Ich:** Also, ich denke, wir\n" in md and "Also,\n" not in md and "Spuk" not in md

    # The unsicheres Segment shown stays a cell of its own, in the page, the copy and both downloads.
    zeigen = client.get(pfad, params={"unsichere": "zeigen"}).text
    assert len(ZEILEN.findall(zeigen)) == 6 and zeigen.count("zeile zeile--unsicher") == 1
    erwartet = kopf + "".join(AEUSSERUNG_ZEILEN) + unsicher
    assert html.unescape(KOPIERTEXT.search(zeigen).group(1)) == erwartet
    assert client.get(f"{basis}/transkript.txt", params={"unsichere": "zeigen"}).text == erwartet
    assert "**[01:06] Ich:** Spuk." in client.get(f"{basis}/transkript.md", params={"unsichere": "zeigen"}).text


def test_search_counts_and_marks_aeusserungen(tmp_path):
    client, app, besprechung = aeusserung_besprechung(tmp_path)
    pfad = f"/besprechungen/{besprechung['id']}"
    # A term across the join of two segments is one hit; across the Gegenüber's cell it is none.
    page = client.get(pfad, params={"q": "Also, ich"}).text
    assert "1 Treffer" in page and "<mark>Also, ich</mark> denke, wir" in page
    assert "0 Treffer" in client.get(pfad, params={"q": "wir starten"}).text
    # voxa.js counts and marks the rows of the page, which are Äußerungen: nothing to change there.
    script = client.get("/static/voxa.js").text
    assert 'document.querySelectorAll(".zelle__text")' in script


def test_running_besprechung_reads_aeusserungen_like_the_final_one(tmp_path):
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: AEUSSERUNG_SEGMENTS.get(name, ())))
    besprechung = laufende_besprechung(client, "Planung")
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    live = client.get(pfad).text
    assert len(ZEILEN.findall(live)) == 5 and "Also, ich denke, wir</p>" in live
    # The text to copy has the same Äußerungen and the Stand, the fragment voxa.js fetches as well.
    stand = stand_um(besprechung, 8.0)
    assert html.unescape(KOPIERTEXT.search(live).group(1)) == (
        f"Planung\n{datum_text(besprechung['erstellt_am'])}\nStand: {stand}\n\n" + "".join(AEUSSERUNG_ZEILEN)
    )
    assert f'data-kopier-text="Stand bis {stand} kopieren"' in live
    fragment = client.get(pfad + "/live").text
    assert len(ZEILEN.findall(fragment)) == 5

    client.post(f"/api/besprechungen/{besprechung['id']}/beenden")
    app.state.besprechungen.wait_idle()
    assert RASTER.search(client.get(pfad).text).group(0) == RASTER.search(live).group(0)


def test_script_swaps_in_the_aeusserungen_of_the_live_fragment(tmp_path):
    if shutil.which("node") is None:
        pytest.skip("node is not installed: behaviour of voxa.js not run")
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: AEUSSERUNG_SEGMENTS.get(name, ())))
    besprechung = laufende_besprechung(client, "Planung")
    pfad = f"/besprechungen/{besprechung['id']}"
    upload(client, besprechung["id"], "eigene", 0, 0.0, EIGENE_LANG)
    app.state.besprechungen.wait_idle()
    start = LIVE_BEREICH.search(client.get(pfad).text).group(0)
    upload(client, besprechung["id"], "gegenueber", 0, 3.0, GEGENUEBER_LANG)
    app.state.besprechungen.wait_idle()
    lauf = node_lauf(
        tmp_path, "aeusserungen", start=start, fragmente=[client.get(pfad + "/live").text], scroll=0, gemerkt=None,
        phasen=["zeilen"],
    )
    assert lauf["nachZeilen"]["zeilen"] == [
        "00:01IchAlso, ich denke, wir", "00:03GegenüberMoment bitte.", "00:04Ichstarten Montag.",
        "00:09IchFertig.", "01:04IchGut.",
    ]


def test_gemischte_spur_reads_aeusserungen_by_the_same_rules(tmp_path):
    segmente = {"gemischt-00000.wav": (
        Segment(1.0, 2.0, "Erster"), Segment(2.5, 3.5, "Satz."), Segment(4.5, 5.0, "Neuer Satz."),
    )}
    client, app = make_client(tmp_path, FakeTranscriber(segments_for=lambda name: segmente.get(name, ())))
    besprechung = gemischte_besprechung(client, app)
    text = client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt").text
    assert text.endswith("\n\n[00:01] Erster Satz.\n[00:04] Neuer Satz.\n")
    assert len(ZEILEN.findall(client.get(f"/besprechungen/{besprechung['id']}").text)) == 2


# -- Neu transkribieren ------------------------------------------------------------


NEU_TRANSKRIBIEREN = re.compile(r'data-aktion="(/api/besprechungen/[0-9a-f]+/neu-transkribieren)" data-frage="([^"]*)"')


def test_neu_transkribieren_is_offered_with_a_question_only_while_the_audio_is_kept(tmp_path):
    from datetime import datetime, timezone

    client, app = make_client(tmp_path, audio_aufbewahrung_tage=7)
    besprechung = fertige_besprechung(client, app, titel='Abstimmung "<b>"')
    page = client.get(f"/besprechungen/{besprechung['id']}").text
    [(aktion, frage)] = NEU_TRANSKRIBIEREN.findall(page)
    assert aktion == f"/api/besprechungen/{besprechung['id']}/neu-transkribieren"
    assert html.unescape(frage).startswith('„Abstimmung "<b>"“ neu transkribieren?\n')
    assert "aktuellen Fachbegriffen" in frage and "ersetzt das bisherige" in frage
    assert 'aria-label="Neu transkribieren" title="Neu transkribieren"' in page

    fertig = datetime.strptime(besprechung["transkript_fertig_am"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    with app.state.database_lock:
        app.state.besprechungen.audio_aufraeumen(fertig + timedelta(days=8))
    assert "neu-transkribieren" not in client.get(f"/besprechungen/{besprechung['id']}").text

    ohne, ohne_app = make_client(tmp_path / "ohne")  # retention 0: the audio goes with the Transkript
    sofort = fertige_besprechung(ohne, ohne_app)
    assert "neu-transkribieren" not in ohne.get(f"/besprechungen/{sofort['id']}").text


def test_page_shows_the_live_transkript_while_transcribed_again_and_the_new_one_after(tmp_path):
    segmente = dict(SEGMENTS)
    client, app = make_client(
        tmp_path, FakeTranscriber(segments_for=lambda name: segmente[name]), audio_aufbewahrung_tage=7
    )
    besprechung = fertige_besprechung(client, app)
    pipeline = app.state.besprechungen
    segmente["eigene-00000.wav"] = (Segment(0.2, 1.5, "Neu erkannt."),)
    pipeline.close()  # the worker stops: the page shows the state in between
    assert client.post(f"/api/besprechungen/{besprechung['id']}/neu-transkribieren").status_code == 202

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert 'data-status="wird_transkribiert"' in page and 'aria-valuenow="0"' in page
    assert "Das neue Transkript ersetzt das bisherige, sobald es fertig ist." in page
    assert f'data-live-bereich="{besprechung["id"]}"' in page
    assert "Live – wird beim Transkribieren ergänzt" in page and "Noch kein Text." in page
    assert "data-download" not in page and "neu-transkribieren" not in page
    assert client.get(f"/besprechungen/{besprechung['id']}/live").status_code == 200
    # The old Transkript is still what the API and the downloads hand out.
    assert "Hallo zusammen." in client.get(f"/api/besprechungen/{besprechung['id']}/transkript.txt").text

    neu = type(pipeline)(
        app.state.database, app.state.database_lock, app.state.transcriber, app.state.config.audio_dir,
        language="de", user_id=app.state.user_id, audio_aufbewahrung_tage=7,
    )
    app.state.besprechungen = neu
    neu.start()
    try:
        neu.wait_idle()
        page = client.get(f"/besprechungen/{besprechung['id']}").text
        assert "Neu erkannt." in page and "Hallo zusammen." not in page
        assert "Transkript kopieren" in page and "data-live-bereich" not in page
    finally:
        neu.close()


def test_uploaded_besprechung_transcribed_again_has_progress_but_no_live_area(tmp_path):
    client, app = make_client(tmp_path, audio_aufbewahrung_tage=7)
    besprechung = gemischte_besprechung(client, app)
    assert NEU_TRANSKRIBIEREN.findall(client.get(f"/besprechungen/{besprechung['id']}").text)
    app.state.besprechungen.close()
    assert client.post(f"/api/besprechungen/{besprechung['id']}/neu-transkribieren").status_code == 202

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert 'data-status="wird_transkribiert"' in page and "ersetzt das bisherige" in page
    assert "data-live-bereich" not in page


def test_failed_neu_transkribieren_shows_the_old_transkript_with_the_reason(tmp_path):
    fake = FakeTranscriber(segments_for=SEGMENTS.__getitem__)
    client, app = make_client(tmp_path, fake, audio_aufbewahrung_tage=7)
    besprechung = fertige_besprechung(client, app)
    fake.reachable = False
    assert client.post(f"/api/besprechungen/{besprechung['id']}/neu-transkribieren").status_code == 202
    app.state.besprechungen.wait_idle()

    page = client.get(f"/besprechungen/{besprechung['id']}").text
    assert '<p class="hinweis-fehler">Neu transkribieren fehlgeschlagen, das bisherige Transkript bleibt. ' in page
    assert "offline" in page
    assert "Hallo zusammen." in page and "Transkript kopieren" in page
    assert NEU_TRANSKRIBIEREN.findall(page)  # it can be tried again
    assert ">Fertig<" in client.get("/besprechungen/liste").text
