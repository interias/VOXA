from __future__ import annotations

import shutil
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from uuid import uuid4

from app.core import DEFAULT_MEDIA_CHUNK_SECONDS, DictationConfig, transcribe_recording
from app.core.media import extract_audio_chunk, probe_media_duration
from app.db import (
    TranscriptionJobChunkRecord,
    TranscriptionJobChunkRepository,
    TranscriptionJobRecord,
    TranscriptionJobRepository,
)
from app.services.transcript_refine_service import TranscriptRefineService


DEFAULT_CHUNK_SECONDS = DEFAULT_MEDIA_CHUNK_SECONDS
DEFAULT_CHUNK_OVERLAP_SECONDS = 0.0
MAX_CONTEXT_PROMPT_CHARS = 500


@dataclass(frozen=True, slots=True)
class TranscriptionJobStatus:
    id: str
    source_filename: str | None
    source_path: str
    audio_stream_index: int | None
    language: str | None
    status: str
    total_duration_ms: int | None
    processed_duration_ms: int | None
    progress_percent: float | None
    current_chunk_index: int | None
    total_chunks: int | None
    transcript_text: str | None
    transcript_raw_text: str | None
    refine_error: str | None
    transcript_path: str | None
    error_message: str | None
    created_at: str
    started_at: str | None
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class TranscriptionJobEvent:
    event: str
    job: TranscriptionJobStatus


class TranscriptionJobService:
    def __init__(
        self,
        config: DictationConfig,
        *,
        repository: TranscriptionJobRepository,
        chunk_repository: TranscriptionJobChunkRepository | None = None,
        chunk_seconds: float | None = None,
        chunk_overlap_seconds: float | None = None,
        media_duration_probe=probe_media_duration,
        chunk_extractor=extract_audio_chunk,
        transcriber=transcribe_recording,
        session_id_factory=None,
        transcript_refine: TranscriptRefineService | None = None,
    ) -> None:
        self.config = config
        self._repository = repository
        self._chunk_repository = chunk_repository
        self._chunk_seconds = float(
            chunk_seconds if chunk_seconds is not None else config.media_chunk_seconds
        )
        self._chunk_overlap_seconds = float(
            chunk_overlap_seconds
            if chunk_overlap_seconds is not None
            else config.media_chunk_overlap_seconds
        )
        if self._chunk_overlap_seconds >= self._chunk_seconds:
            self._chunk_overlap_seconds = DEFAULT_CHUNK_OVERLAP_SECONDS
        self._probe_duration = media_duration_probe
        self._extract_chunk = chunk_extractor
        self._transcribe = transcriber
        self._transcript_refine = transcript_refine
        self._session_id_factory = session_id_factory or (lambda: uuid4().hex)
        self._queue: Queue[str | None] = Queue()
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._subscribers: dict[Queue[TranscriptionJobEvent | None], None] = {}
        self._subscriber_lock = threading.Lock()
        self._current_job_id: str | None = None
        self._shutdown = False

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _job_dir(self, job_id: str) -> Path:
        return self.config.work_dir / "transcription_jobs" / job_id

    def _source_dir(self, job_id: str) -> Path:
        return self.config.work_dir / "transcription_sources" / job_id

    def _status(self, record: TranscriptionJobRecord) -> TranscriptionJobStatus:
        return TranscriptionJobStatus(**asdict(record))

    def _persist(self, record: TranscriptionJobRecord) -> None:
        self._repository.upsert(record)

    def _persist_chunk(self, record: TranscriptionJobChunkRecord) -> None:
        if self._chunk_repository is None:
            return
        self._chunk_repository.upsert(record)

    def _broadcast(self, event: str, record: TranscriptionJobRecord) -> None:
        message = TranscriptionJobEvent(event=event, job=self._status(record))
        with self._subscriber_lock:
            subscribers = list(self._subscribers.keys())
        for subscriber in subscribers:
            subscriber.put(message)

    def subscribe(self) -> Queue[TranscriptionJobEvent | None]:
        subscriber: Queue[TranscriptionJobEvent | None] = Queue()
        with self._subscriber_lock:
            self._subscribers[subscriber] = None
        return subscriber

    def unsubscribe(self, subscriber: Queue[TranscriptionJobEvent | None]) -> None:
        with self._subscriber_lock:
            self._subscribers.pop(subscriber, None)

    def _ensure_worker(self) -> None:
        with self._worker_lock:
            if self._worker is not None and self._worker.is_alive():
                return

            self._worker = threading.Thread(
                target=self._worker_loop,
                name="voxa-transcription-jobs",
                daemon=True,
            )
            self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            try:
                job_id = self._queue.get(timeout=0.5)
            except Empty:
                if self._shutdown:
                    return
                continue

            if job_id is None:
                self._queue.task_done()
                return

            self._current_job_id = job_id
            try:
                self._process_job(job_id)
            finally:
                self._current_job_id = None
                self._cancel_events.pop(job_id, None)
                self._queue.task_done()

    def submit_media_file(
        self,
        source_path: Path,
        *,
        source_filename: str | None = None,
        audio_stream_index: int = 0,
        language: str | None = None,
    ) -> TranscriptionJobStatus:
        if not source_path.exists():
            raise RuntimeError(f"Datei wurde nicht gefunden: {source_path}")

        job_id = self._session_id_factory()
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        source_dir = self._source_dir(job_id)
        source_dir.mkdir(parents=True, exist_ok=True)
        source_copy = source_dir / f"source{source_path.suffix or '.mp4'}"
        shutil.copy2(source_path, source_copy)
        now = self._now()
        record = TranscriptionJobRecord(
            id=job_id,
            source_filename=source_filename or source_path.name,
            source_path=str(source_copy),
            audio_stream_index=audio_stream_index,
            language=language or self.config.language,
            status="queued",
            total_duration_ms=None,
            processed_duration_ms=0,
            progress_percent=0.0,
            current_chunk_index=None,
            total_chunks=None,
            transcript_text=None,
            transcript_raw_text=None,
            refine_error=None,
            transcript_path=None,
            error_message=None,
            created_at=now,
            started_at=None,
            updated_at=now,
            finished_at=None,
        )
        self._persist(record)
        self._broadcast("job.queued", record)
        self._cancel_events[job_id] = threading.Event()
        self._ensure_worker()
        self._queue.put(job_id)
        return self._status(record)

    def list_jobs(self, *, limit: int = 50, offset: int = 0) -> list[TranscriptionJobStatus]:
        return [self._status(record) for record in self._repository.list(limit=limit, offset=offset)]

    def get_job(self, job_id: str) -> TranscriptionJobStatus | None:
        record = self._repository.get(job_id)
        if record is None:
            return None
        return self._status(record)

    def cancel(self, job_id: str) -> TranscriptionJobStatus | None:
        record = self._repository.get(job_id)
        if record is None:
            return None

        if record.status in {"completed", "failed", "cancelled"}:
            return self._status(record)

        cancel_event = self._cancel_events.setdefault(job_id, threading.Event())
        cancel_event.set()
        now = self._now()
        updated = TranscriptionJobRecord(
            **{
                **asdict(record),
                "status": "cancelled",
                "finished_at": record.finished_at or now,
                "updated_at": now,
            }
        )
        self._persist(updated)
        self._broadcast("job.cancelled", updated)
        return self._status(updated)

    def shutdown(self) -> None:
        self._shutdown = True
        with self._subscriber_lock:
            subscribers = list(self._subscribers.keys())
            self._subscribers.clear()
        for subscriber in subscribers:
            subscriber.put(None)
        if self._current_job_id is not None:
            self._cancel_events.setdefault(self._current_job_id, threading.Event()).set()
        self._queue.put(None)
        if self._worker is not None:
            self._worker.join(timeout=10.0)

    def _process_job(self, job_id: str) -> None:
        record = self._repository.get(job_id)
        if record is None:
            return
        cancel_event = self._cancel_events.setdefault(job_id, threading.Event())
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        source_path = Path(record.source_path)
        transcript_path = job_dir / "transcript.txt"

        started_at = self._now()
        running = TranscriptionJobRecord(
            **{
                **asdict(record),
                "status": "running",
                "started_at": started_at,
                "updated_at": started_at,
            }
        )
        self._persist(running)
        self._broadcast("job.started", running)

        transcript_parts: list[str] = []
        try:
            total_duration = self._probe_duration(str(self.config.ffmpeg_exe), source_path)
            total_duration_ms = max(0, int(total_duration * 1000))
            chunk_starts = self._chunk_starts(total_duration)
            total_chunks = len(chunk_starts)
            base = asdict(running)
            self._persist(
                TranscriptionJobRecord(
                    **{
                        **base,
                        "total_duration_ms": total_duration_ms,
                        "total_chunks": total_chunks,
                        "updated_at": self._now(),
                    }
                )
            )
            total_record = self._repository.get(job_id) or running
            self._broadcast("job.probed", total_record)

            for chunk_index, chunk_start in enumerate(chunk_starts):
                if cancel_event.is_set():
                    self._finish_cancelled(job_id, job_dir, transcript_path, transcript_parts)
                    return

                chunk_duration = min(self._chunk_seconds, max(0.0, total_duration - chunk_start))
                if chunk_duration <= 0:
                    continue

                chunk_audio_path = job_dir / f"chunk-{chunk_index + 1:04d}.wav"
                chunk_started_at = self._now()
                chunk_record = TranscriptionJobChunkRecord(
                    id=uuid4().hex,
                    job_id=job_id,
                    chunk_index=chunk_index + 1,
                    start_seconds=chunk_start,
                    duration_seconds=chunk_duration,
                    audio_path=str(chunk_audio_path),
                    transcript_text=None,
                    status="running",
                    error_message=None,
                    created_at=chunk_started_at,
                    updated_at=chunk_started_at,
                )
                self._persist_chunk(chunk_record)
                self._extract_chunk(
                    str(self.config.ffmpeg_exe),
                    source_path,
                    start_seconds=chunk_start,
                    duration_seconds=chunk_duration,
                    output_path=chunk_audio_path,
                    audio_stream_index=record.audio_stream_index or 0,
                )
                chunk_text = self._transcribe_chunk(
                    chunk_audio_path,
                    initial_prompt=self._context_prompt(transcript_parts),
                ).strip()
                if chunk_text:
                    transcript_parts.append(chunk_text)

                chunk_record = TranscriptionJobChunkRecord(
                    **{
                        **asdict(chunk_record),
                        "transcript_text": chunk_text or None,
                        "status": "completed",
                        "updated_at": self._now(),
                    }
                )
                self._persist_chunk(chunk_record)

                processed_seconds = min(total_duration, chunk_start + chunk_duration)
                progress_percent = 100.0 if total_duration <= 0 else min(100.0, (processed_seconds / total_duration) * 100.0)
                current = TranscriptionJobRecord(
                    **{
                        **asdict(self._repository.get(job_id) or running),
                        "status": "running",
                        "total_duration_ms": total_duration_ms,
                        "processed_duration_ms": int(processed_seconds * 1000),
                        "progress_percent": round(progress_percent, 2),
                        "current_chunk_index": chunk_index + 1,
                        "total_chunks": total_chunks,
                        "transcript_text": "\n".join(part for part in transcript_parts if part).strip() or None,
                        "transcript_path": str(transcript_path),
                        "error_message": None,
                        "updated_at": self._now(),
                    }
                )
                transcript_path.parent.mkdir(parents=True, exist_ok=True)
                transcript_path.write_text(current.transcript_text or "", encoding="utf-8")
                self._persist(current)
                self._broadcast("job.progress", current)

            raw_final = "\n".join(part for part in transcript_parts if part).strip()
            transcript_raw_text = raw_final or None
            refine_error = None
            display_text = raw_final

            if (
                self._transcript_refine is not None
                and self._transcript_refine.enabled
                and raw_final
            ):
                bridge = self._repository.get(job_id) or running
                refining_hint = TranscriptionJobRecord(
                    **{
                        **asdict(bridge),
                        "transcript_raw_text": transcript_raw_text,
                        "transcript_text": raw_final or None,
                        "updated_at": self._now(),
                    }
                )
                self._persist(refining_hint)
                self._broadcast("job.refining", refining_hint)
                refined, err = self._transcript_refine.refine(raw_final)
                if refined is not None:
                    display_text = refined
                elif err:
                    refine_error = err

            finished = TranscriptionJobRecord(
                **{
                    **asdict(self._repository.get(job_id) or running),
                    "status": "completed",
                    "total_duration_ms": total_duration_ms,
                    "processed_duration_ms": total_duration_ms,
                    "progress_percent": 100.0,
                    "current_chunk_index": total_chunks,
                    "total_chunks": total_chunks,
                    "transcript_text": display_text or None,
                    "transcript_raw_text": transcript_raw_text,
                    "refine_error": refine_error,
                    "transcript_path": str(transcript_path),
                    "error_message": None,
                    "updated_at": self._now(),
                    "finished_at": self._now(),
                }
            )
            transcript_path.parent.mkdir(parents=True, exist_ok=True)
            transcript_path.write_text(display_text, encoding="utf-8")
            self._persist(finished)
            self._broadcast("job.completed", finished)
            self._cleanup_job_dir(job_dir, preserve_transcript=True)
        except Exception as exc:
            partial = "\n".join(part for part in transcript_parts if part).strip() or None
            failed = TranscriptionJobRecord(
                **{
                    **asdict(self._repository.get(job_id) or running),
                    "status": "failed",
                    "error_message": str(exc),
                    "transcript_text": partial,
                    "transcript_raw_text": partial,
                    "refine_error": None,
                    "transcript_path": str(transcript_path),
                    "updated_at": self._now(),
                    "finished_at": self._now(),
                }
            )
            transcript_path.parent.mkdir(parents=True, exist_ok=True)
            if failed.transcript_text:
                transcript_path.write_text(failed.transcript_text, encoding="utf-8")
            self._persist(failed)
            self._broadcast("job.failed", failed)
            self._cleanup_job_dir(job_dir, preserve_transcript=True)

    def _finish_cancelled(
        self,
        job_id: str,
        job_dir: Path,
        transcript_path: Path,
        transcript_parts: list[str],
    ) -> None:
        record = self._repository.get(job_id)
        if record is None:
            return
        if record.status == "cancelled":
            self._cleanup_job_dir(job_dir, preserve_transcript=True)
            return
        now = self._now()
        partial = "\n".join(part for part in transcript_parts if part).strip() or None
        cancelled = TranscriptionJobRecord(
            **{
                **asdict(record),
                "status": "cancelled",
                "transcript_text": partial,
                "transcript_raw_text": partial,
                "refine_error": None,
                "transcript_path": str(transcript_path),
                "updated_at": now,
                "finished_at": record.finished_at or now,
            }
        )
        if cancelled.transcript_text:
            transcript_path.write_text(cancelled.transcript_text, encoding="utf-8")
        self._persist(cancelled)
        self._cleanup_job_dir(job_dir, preserve_transcript=True)

    def _chunk_starts(self, total_duration: float) -> list[float]:
        if total_duration <= 0:
            return [0.0]
        stride = max(1.0, self._chunk_seconds - self._chunk_overlap_seconds)
        starts: list[float] = []
        current = 0.0
        while current < total_duration:
            starts.append(current)
            if current + self._chunk_seconds >= total_duration:
                break
            current += stride
        return starts or [0.0]

    def _context_prompt(self, transcript_parts: list[str]) -> str | None:
        if not transcript_parts:
            return None
        context = " ".join(part for part in transcript_parts if part).strip()
        if not context:
            return None
        return context[-MAX_CONTEXT_PROMPT_CHARS:]

    def _transcribe_chunk(self, audio_path: Path, *, initial_prompt: str | None) -> str:
        try:
            return self._transcribe(
                self.config,
                update_clipboard=False,
                clipboard_setter=None,
                audio_path=audio_path,
                transcript_output_path=None,
                is_media=True,
                initial_prompt=initial_prompt,
            )
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            return self._transcribe(
                self.config,
                update_clipboard=False,
                clipboard_setter=None,
                audio_path=audio_path,
                transcript_output_path=None,
            )

    def _cleanup_job_dir(self, job_dir: Path, *, preserve_transcript: bool) -> None:
        if not job_dir.exists():
            return

        for path in list(job_dir.iterdir()):
            if preserve_transcript and path.name == "transcript.txt":
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
