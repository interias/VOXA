"""Uploaded recording as a Besprechung with one Gemischte Spur.

The file is streamed to `<audio_dir>/<besprechung_id>/original<endung>`, checked
with ffprobe and converted by ffmpeg in a background thread into WAV Abschnitte
(mono, 16 kHz PCM). Each Abschnitt goes into the regular Besprechung pipeline,
then `beenden` queues the Transkript; deleting the audio, `abbrechen`, error
handling, Fachbegriffe and the waveform all stay with the pipeline.
"""

from __future__ import annotations

import io
import json
import logging
import shutil
import subprocess
import threading
import wave
from collections.abc import Callable
from pathlib import Path

from .besprechung import BesprechungError, BesprechungPipeline

logger = logging.getLogger(__name__)

ERLAUBTE_ENDUNGEN = (".mp4", ".wav", ".m4a", ".ogg")
ABSCHNITT_SEKUNDEN = 60
ORIGINAL = "original"
UMWANDLUNG_DIR = "umwandlung"
FFMPEG_LOG = "umwandlung.log"
NEUSTART = (
    "Die Umwandlung wurde durch einen Neustart der Engine unterbrochen. "
    "Lade die Datei erneut hoch."
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class UmwandlungFehler(Exception):
    """The uploaded file cannot become Abschnitte; `grund` is shown to the user."""

    def __init__(self, grund: str, status_code: int = 400) -> None:
        super().__init__(grund)
        self.grund = grund
        self.status_code = status_code


class Umwandlung:
    """State of one upload: `wartet` (file arriving) -> `laeuft` -> `fertig` | `fehler` | `abgebrochen`."""

    def __init__(self, original: Path) -> None:
        self.original = original
        self.status = "wartet"
        self.sekunden_verarbeitet = 0.0
        self.sekunden_gesamt: float | None = None
        self.prozess: subprocess.Popen | None = None
        self.engine_beendet = False
        self._abgebrochen = threading.Event()

    @property
    def aktiv(self) -> bool:
        return self.status in ("wartet", "laeuft")

    @property
    def abgebrochen(self) -> bool:
        return self._abgebrochen.is_set()

    def zustand(self) -> dict:
        gesamt = self.sekunden_gesamt
        return {
            "status": self.status,
            "sekunden_verarbeitet": round(self.sekunden_verarbeitet, 1),
            "sekunden_gesamt": round(gesamt, 1) if gesamt is not None else None,
        }

    def abbrechen(self) -> None:
        """Stop a running ffmpeg and wait until it has released its files."""
        self._abgebrochen.set()
        if self.aktiv:
            self.status = "abgebrochen"
        self._prozess_beenden()

    def _prozess_beenden(self) -> None:
        prozess = self.prozess
        if prozess is not None and prozess.poll() is None:
            prozess.kill()
            try:
                prozess.wait(10)
            except subprocess.TimeoutExpired:
                logger.warning("ffmpeg did not exit after kill")


def endung_pruefen(dateiname: str | None) -> str:
    endung = Path(dateiname or "").suffix.lower()
    if endung not in ERLAUBTE_ENDUNGEN:
        raise BesprechungError(400, "Nur MP4-, WAV-, M4A- und OGG-Dateien können hochgeladen werden.")
    return endung


def audiodauer(ffprobe: str, pfad: Path) -> float | None:
    """Duration of a file with at least one audio stream, checked with ffprobe."""
    command = [
        ffprobe, "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index:format=duration", "-of", "json", str(pfad),
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=120,
            check=False, creationflags=_CREATE_NO_WINDOW,
        )
    except OSError as exc:
        raise UmwandlungFehler(f"ffprobe ist nicht verfügbar ({ffprobe}).", 503) from exc
    except subprocess.TimeoutExpired as exc:
        raise UmwandlungFehler("Die Datei konnte nicht gelesen werden.") from exc
    if result.returncode != 0:
        raise UmwandlungFehler("Die Datei ist beschädigt oder keine Audio- oder Videodatei.")
    try:
        info = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise UmwandlungFehler("Die Datei konnte nicht gelesen werden.") from exc
    if not info.get("streams"):
        raise UmwandlungFehler("Die Datei enthält keine Tonspur.")
    try:
        dauer = float(info.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        return None
    return dauer if dauer > 0 else None


def wav_dauer(audio: bytes) -> float:
    with wave.open(io.BytesIO(audio), "rb") as wav_file:
        return wav_file.getnframes() / wav_file.getframerate()


class Hochladen:
    def __init__(
        self,
        pipeline: BesprechungPipeline,
        audio_dir: Path,
        *,
        ffmpeg: str,
        ffprobe: str,
    ) -> None:
        self._pipeline = pipeline
        self._audio_dir = Path(audio_dir)
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.abschnitt_sekunden = ABSCHNITT_SEKUNDEN
        # Seam for tests: starts the ffmpeg process.
        self.prozess_starten: Callable[..., subprocess.Popen] = subprocess.Popen
        self._threads: dict[str, threading.Thread] = {}
        self._umwandlungen: dict[str, Umwandlung] = {}

    def aufraeumen(self) -> None:
        """After a restart: an upload left without its Umwandlung is `fehler`, its audio deleted."""
        for besprechung in self._pipeline.liste():
            if besprechung["status"] != "laeuft":
                continue
            directory = self._audio_dir / besprechung["id"]
            if any(directory.glob(f"{ORIGINAL}*")):
                self._pipeline.umwandlung_fehlgeschlagen(besprechung["id"], NEUSTART)

    def schliessen(self, timeout: float = 10.0) -> None:
        """Engine shutdown: stop every ffmpeg; its Umwandlung ends as `fehler` like after a restart."""
        for besprechung_id, thread in list(self._threads.items()):
            umwandlung = self._umwandlungen.get(besprechung_id)
            if thread.is_alive() and umwandlung is not None:
                umwandlung.engine_beendet = True
                umwandlung._prozess_beenden()
                thread.join(timeout)

    def annehmen(self, besprechung_id: str, dateiname: str | None) -> Umwandlung:
        """Register an upload before its bytes arrive, so `abbrechen` can stop it."""
        endung = endung_pruefen(dateiname)
        directory = self._audio_dir / besprechung_id
        umwandlung = Umwandlung(directory / f"{ORIGINAL}{endung}")
        self._pipeline.umwandlung_anmelden(besprechung_id, umwandlung)
        directory.mkdir(parents=True, exist_ok=True)
        return umwandlung

    def unterbrochen(self, besprechung_id: str, umwandlung: Umwandlung) -> None:
        """The upload stopped before the file was complete."""
        if umwandlung.abgebrochen:
            self._entfernen(besprechung_id)
            return
        umwandlung.status = "fehler"
        self._pipeline.umwandlung_fehlgeschlagen(besprechung_id, "Das Hochladen wurde unterbrochen.")

    def starten(self, besprechung_id: str, umwandlung: Umwandlung) -> dict:
        """The file is on disk: check it, then convert it in a background thread."""
        if umwandlung.abgebrochen:
            self._entfernen(besprechung_id)
            return self._pipeline.abrufen(besprechung_id)
        try:
            if umwandlung.original.stat().st_size == 0:
                raise UmwandlungFehler("Die Datei ist leer.")
            umwandlung.sekunden_gesamt = audiodauer(self.ffprobe, umwandlung.original)
        except UmwandlungFehler as exc:
            if not umwandlung.abgebrochen:
                umwandlung.status = "fehler"
                self._pipeline.umwandlung_fehlgeschlagen(besprechung_id, exc.grund)
                raise BesprechungError(exc.status_code, exc.grund) from exc
        if umwandlung.abgebrochen:  # abbrechen came while ffprobe was running
            self._entfernen(besprechung_id)
            return self._pipeline.abrufen(besprechung_id)
        umwandlung.status = "laeuft"
        thread = threading.Thread(
            target=self._umwandeln,
            args=(besprechung_id, umwandlung),
            name=f"umwandlung-{besprechung_id[:8]}",
            daemon=True,
        )
        self._threads[besprechung_id] = thread
        self._umwandlungen[besprechung_id] = umwandlung
        thread.start()
        return self._pipeline.abrufen(besprechung_id)

    def warten(self, besprechung_id: str, timeout: float | None = None) -> None:
        """Block until the Umwandlung of this Besprechung is done (for tests)."""
        thread = self._threads.get(besprechung_id)
        if thread is not None:
            thread.join(timeout)

    # -- background ------------------------------------------------------------

    def _umwandeln(self, besprechung_id: str, umwandlung: Umwandlung) -> None:
        try:
            self._pipeline.umwandlung_melden(besprechung_id)
            abschnitte = self._segmentieren(besprechung_id, umwandlung)
            if umwandlung.abgebrochen:
                return
            if not abschnitte:
                raise UmwandlungFehler("Die Datei enthält kein Audio.")
            start = 0.0
            for nummer, pfad in enumerate(abschnitte):
                audio = pfad.read_bytes()
                self._pipeline.abschnitt_annehmen(
                    besprechung_id, "gemischt", nummer, round(start, 3), audio, pfad.name,
                    aus_datei=True,
                )
                start += wav_dauer(audio)
                pfad.unlink()
            umwandlung.status = "fertig"
            self._pipeline.beenden(besprechung_id)
        except UmwandlungFehler as exc:
            if not umwandlung.abgebrochen:
                umwandlung.status = "fehler"
                self._pipeline.umwandlung_fehlgeschlagen(besprechung_id, exc.grund)
        except BesprechungError as exc:  # abgebrochen meanwhile
            logger.info("Umwandlung of %s stopped: %s", besprechung_id, exc.detail)
        except Exception as exc:  # keep the user informed, never leave the upload behind
            logger.exception("Umwandlung of %s failed", besprechung_id)
            if not umwandlung.abgebrochen:
                umwandlung.status = "fehler"
                self._pipeline.umwandlung_fehlgeschlagen(
                    besprechung_id, f"Umwandlung fehlgeschlagen: {type(exc).__name__}: {exc}"
                )
        finally:
            umwandlung._prozess_beenden()
            if umwandlung.abgebrochen:
                umwandlung.status = "abgebrochen"
                self._entfernen(besprechung_id)
            else:
                # The Abschnitte are with the pipeline now; the original is no longer needed.
                directory = umwandlung.original.parent
                umwandlung.original.unlink(missing_ok=True)
                (directory / FFMPEG_LOG).unlink(missing_ok=True)
                shutil.rmtree(directory / UMWANDLUNG_DIR, ignore_errors=True)
            self._pipeline.umwandlung_melden(besprechung_id)
            # Done: nothing left to stop; the pipeline keeps the Umwandlung for its snapshot.
            self._threads.pop(besprechung_id, None)
            self._umwandlungen.pop(besprechung_id, None)

    def _segmentieren(self, besprechung_id: str, umwandlung: Umwandlung) -> list[Path]:
        directory = umwandlung.original.parent
        ziel = directory / UMWANDLUNG_DIR
        ziel.mkdir(parents=True, exist_ok=True)
        command = [
            self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-nostats", "-progress", "pipe:1", "-y",
            "-i", str(umwandlung.original),
            "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            "-f", "segment", "-segment_time", str(self.abschnitt_sekunden),
            "-reset_timestamps", "1",
            str(ziel / "abschnitt-%05d.wav"),
        ]
        log = directory / FFMPEG_LOG
        with log.open("wb") as stderr:
            try:
                prozess = self.prozess_starten(
                    command, stdout=subprocess.PIPE, stderr=stderr,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except OSError as exc:
                raise UmwandlungFehler(f"ffmpeg ist nicht verfügbar ({self.ffmpeg}).", 503) from exc
            umwandlung.prozess = prozess
            if umwandlung.abgebrochen or umwandlung.engine_beendet:  # came before the process
                umwandlung._prozess_beenden()
            for line in prozess.stdout:
                key, _, value = line.decode("utf-8", "replace").strip().partition("=")
                if key == "out_time_us" and value.isdigit():
                    sekunden = int(value) / 1_000_000
                    if umwandlung.sekunden_gesamt is not None:
                        sekunden = min(sekunden, umwandlung.sekunden_gesamt)
                    if sekunden > umwandlung.sekunden_verarbeitet:
                        umwandlung.sekunden_verarbeitet = sekunden
                        self._pipeline.umwandlung_melden(besprechung_id)
            prozess.stdout.close()
            returncode = prozess.wait()
        if umwandlung.abgebrochen:
            return []
        if returncode != 0 and umwandlung.engine_beendet:
            raise UmwandlungFehler(NEUSTART)
        if returncode != 0:
            meldung = log.read_text("utf-8", "replace").strip().splitlines()
            detail = f": {meldung[-1]}" if meldung else ""
            raise UmwandlungFehler(f"Die Datei konnte nicht umgewandelt werden{detail}")
        if umwandlung.sekunden_gesamt is not None:
            umwandlung.sekunden_verarbeitet = umwandlung.sekunden_gesamt
        return sorted(ziel.glob("abschnitt-*.wav"))

    def _entfernen(self, besprechung_id: str) -> None:
        """Delete what an aborted upload left (abbrechen may not have, while files were open)."""
        shutil.rmtree(self._audio_dir / besprechung_id, ignore_errors=True)
