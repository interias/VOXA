from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles


NAV_ITEMS = (
    ("Overview", "/"),
    ("Transkription", "/transcriptions"),
    ("Sessions", "/sessions"),
    ("Metrics", "/metrics"),
    ("Diagnostics", "/diagnostics"),
    ("Settings", "/settings"),
)


def register_dashboard_routes(app: FastAPI) -> None:
    static_dir = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", response_class=HTMLResponse)
    def overview() -> HTMLResponse:
        return HTMLResponse(_render_page(app, "Overview", _build_overview_body(app)))

    @app.get("/sessions", response_class=HTMLResponse)
    def sessions() -> HTMLResponse:
        return HTMLResponse(_render_page(app, "Sessions", _build_sessions_body(app)))

    @app.get("/transcriptions", response_class=HTMLResponse)
    def transcriptions() -> HTMLResponse:
        return HTMLResponse(
            _render_page(app, "Transkription", _build_transcriptions_body(app))
        )

    @app.get("/transcriptions/{job_id}", response_class=HTMLResponse)
    def transcription_detail(job_id: str) -> HTMLResponse:
        job = app.state.transcription_job_repository.get(job_id)
        if job is None:
            return HTMLResponse(
                _render_page(app, "Transkription", _build_not_found_body(job_id)),
                status_code=404,
            )
        chunks = app.state.transcription_job_chunk_repository.list_for_job(job_id)
        return HTMLResponse(
            _render_page(
                app,
                f"Transkription {job_id[:8]}",
                _build_transcription_detail_body(app, job, chunks),
            )
        )

    @app.get("/metrics", response_class=HTMLResponse)
    def metrics() -> HTMLResponse:
        return HTMLResponse(_render_page(app, "Metrics", _build_metrics_body(app)))

    @app.get("/diagnostics", response_class=HTMLResponse)
    def diagnostics() -> HTMLResponse:
        return HTMLResponse(_render_page(app, "Diagnostics", _build_diagnostics_body(app)))

    @app.get("/settings", response_class=HTMLResponse)
    def settings() -> HTMLResponse:
        return HTMLResponse(_render_page(app, "Settings", _build_settings_body(app)))


def _render_page(app: FastAPI, title: str, body: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>VOXA - {escape(title)}</title>
  <link rel="icon" href="/static/favicon.ico" sizes="any">
  <link rel="icon" type="image/png" sizes="32x32" href="/static/voxa-icon-32.png">
  <link rel="icon" type="image/png" sizes="192x192" href="/static/voxa-icon-192.png">
  <link rel="icon" type="image/png" sizes="512x512" href="/static/voxa-icon-512.png">
  <meta name="theme-color" content="#10284d">
  <link rel="stylesheet" href="/static/dashboard.css">
</head>
<body>
  <div class="shell">
    <aside class="sidebar">
      <div class="brand">
        <img class="brand-mark" src="/static/voxa-icon-32.png" alt="VOXA Icon">
        <div>
          <div class="brand-name">VOXA</div>
          <div class="brand-subtitle">Local dictation agent</div>
        </div>
      </div>
      <nav class="nav">
        {''.join(_nav_link(label, href, title) for label, href in NAV_ITEMS)}
      </nav>
      <div class="sidebar-card">
        <div class="sidebar-label">Local only</div>
        <div class="sidebar-value">127.0.0.1</div>
        <div class="sidebar-hint">Dashboard und API laufen nur lokal.</div>
      </div>
    </aside>
    <main class="main">
      <header class="topbar">
        <div>
          <div class="eyebrow">VOXA Dashboard</div>
          <h1>{escape(title)}</h1>
        </div>
        <div class="timestamp">{escape(now)}</div>
      </header>
      {body}
    </main>
  </div>
</body>
</html>"""


def _nav_link(label: str, href: str, active_title: str) -> str:
    active = "active" if label == active_title else ""
    return f'<a class="nav-link {active}" href="{escape(href)}">{escape(label)}</a>'


def _build_overview_body(app: FastAPI) -> str:
    agent = app.state.agent_service.snapshot()
    config = app.state.config_service.get()
    metrics = app.state.metrics_service.summary()
    health = app.state.diagnostics_service.run()
    sessions = app.state.session_repository.list(limit=3)
    last_session = sessions[0] if sessions else None
    jobs = app.state.transcription_job_service.list_jobs(limit=1)
    last_job = jobs[0] if jobs else None

    return f"""
    <section class="hero">
      <div class="hero-copy">
        <div class="hero-kicker">Status</div>
        <h2>{escape(agent.state.title())}</h2>
        <p>Persistent local dictation agent, offline transkribiert und über die lokale API steuerbar.</p>
      </div>
      <div class="hero-grid">
        {_stat_card("Agent", agent.state)}
        {_stat_card("Sessions heute", str(metrics.sessions_today))}
        {_stat_card("Gesamt", str(metrics.total_sessions))}
        {_stat_card("Diagnose", "ok" if health.healthy else "degraded")}
      </div>
    </section>
    <section class="panel-grid">
      <article class="panel">
        <h3>Aktuelle Konfiguration</h3>
        {_kv("Mikrofon", config.audio_device)}
        {_kv("Aufnahmemodus", config.audio_capture_mode)}
        {_kv("Systemaudio", config.system_audio_device if config.audio_capture_mode == "meeting" else "aus")}
        {_kv("Sprache", config.language)}
        {_kv("Backend", config.transcription_backend)}
        {_kv("Transkriptionsmodell", _active_transcription_model(config))}
        {_kv("Device", _active_transcription_device(config))}
        {_kv("ffmpeg", config.ffmpeg_exe)}
      </article>
      <article class="panel">
        <h3>Letzte Session</h3>
        { _session_preview(last_session) if last_session else '<div class="empty">Noch keine Session vorhanden.</div>' }
      </article>
      <article class="panel">
        <h3>Diagnostik</h3>
        {''.join(_check_row(check) for check in health.checks)}
      </article>
      <article class="panel">
        <h3>Metriken</h3>
        {_kv("Erfolgsrate", f"{metrics.success_rate:.2%}")}
        {_kv("Fallback-Rate", f"{metrics.fallback_injection_rate:.2%}")}
        {_kv("Ø Aufnahme", _ms(metrics.average_recording_duration_ms))}
        {_kv("Ø Transkription", _ms(metrics.average_transcription_duration_ms))}
      </article>
      <article class="panel">
        <h3>Letzter Import</h3>
        { _job_preview(last_job) if last_job else '<div class="empty">Noch keine MP4-Transkription vorhanden.</div>' }
      </article>
    </section>
    """


def _build_sessions_body(app: FastAPI) -> str:
    sessions = app.state.session_repository.list(limit=50)
    rows = "".join(_session_row(session) for session in sessions) or '<tr><td colspan="6" class="empty">Keine Sessions vorhanden.</td></tr>'
    return f"""
    <section class="panel">
      <div class="panel-header">
        <h3>Sessions</h3>
        <span class="panel-meta">{len(sessions)} Einträge</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>Status</th>
              <th>Start</th>
              <th>Dauer</th>
              <th>Text</th>
              <th>Fehler</th>
            </tr>
          </thead>
          <tbody>
            {rows}
          </tbody>
        </table>
      </div>
    </section>
    """


def _build_metrics_body(app: FastAPI) -> str:
    metrics = app.state.metrics_service.summary()
    return f"""
    <section class="panel-grid metrics-grid">
      {_metric_panel("Sessions heute", metrics.sessions_today)}
      {_metric_panel("Sessions diese Woche", metrics.sessions_this_week)}
      {_metric_panel("Erfolgsrate", f"{metrics.success_rate:.2%}")}
      {_metric_panel("Fallback-Rate", f"{metrics.fallback_injection_rate:.2%}")}
      {_metric_panel("Ø Aufnahme", _ms(metrics.average_recording_duration_ms))}
      {_metric_panel("Ø Transkription", _ms(metrics.average_transcription_duration_ms))}
      {_metric_panel("Ø End-to-End", _ms(metrics.average_end_to_end_duration_ms))}
      {_metric_panel("Fehler", metrics.error_count)}
    </section>
    """


def _build_diagnostics_body(app: FastAPI) -> str:
    snapshot = app.state.diagnostics_service.run()
    return f"""
    <section class="panel">
      <div class="panel-header">
        <h3>Diagnostik</h3>
        <span class="badge {'good' if snapshot.healthy else 'warn'}">{'ok' if snapshot.healthy else 'degraded'}</span>
      </div>
      <div class="check-list">
        {''.join(_check_row(check) for check in snapshot.checks)}
      </div>
    </section>
    """


def _build_settings_body(app: FastAPI) -> str:
    config = app.state.config_service.get()
    return f"""
    <section class="panel">
      <h3>Settings</h3>
      <div class="settings-grid">
        {_kv("Mikrofon", config.audio_device)}
        {_kv("Aufnahmemodus", config.audio_capture_mode)}
        {_kv("Systemaudio", config.system_audio_device if config.audio_capture_mode == "meeting" else "aus")}
        {_kv("Audio-Mix", f"Mikrofon {config.microphone_gain:g} / System {config.system_audio_gain:g}")}
        {_kv("Sprache", config.language)}
        {_kv("Backend", config.transcription_backend)}
        {_kv("Transkriptionsmodell", _active_transcription_model(config))}
        {_kv("Device", _active_transcription_device(config))}
        {_legacy_whisper_rows(config)}
        {_kv("ffmpeg", config.ffmpeg_exe)}
        {_kv("Arbeitsordner", config.work_dir)}
      </div>
      <p class="hint">Konfiguration wird über die lokale API gepflegt und hier nur angezeigt.</p>
    </section>
    """


def _transcription_raw_panel(job: Any) -> str:
    raw = str(getattr(job, "transcript_raw_text", None) or "")
    final = str(job.transcript_text or "")
    if not raw.strip() or raw.strip() == final.strip():
        return ""
    return f"""
      <article class="panel">
        <div class="panel-header">
          <h3>Roh-Transkript (vor Refine)</h3>
          <span class="panel-meta">{len(raw)} Zeichen</span>
        </div>
        <pre class="job-output detail-output">{escape(raw)}</pre>
      </article>
    """


def _build_transcriptions_body(app: FastAPI) -> str:
    jobs = app.state.transcription_job_service.list_jobs(limit=20)
    rows = "".join(_job_row(job) for job in jobs) or '<tr><td colspan="7" class="empty">Noch keine Import-Jobs vorhanden.</td></tr>'
    return f"""
    <section class="panel-grid">
      <article class="panel upload-panel">
        <div class="panel-header">
          <h3>MP4 transkribieren</h3>
          <span class="panel-meta">Lange Dateien laufen im Hintergrund</span>
        </div>
        <form id="transcription-form" class="upload-form">
          <label>
            MP4-Datei
            <input id="media-file" name="file" type="file" accept=".mp4,.m4v,.mov,.mkv,video/mp4,video/*" required>
          </label>
          <label>
            Audio-Spur
            <input id="audio-stream" name="audio_stream" type="number" min="0" step="1" value="0">
          </label>
          <label>
            Sprache
            <input id="language" name="language" type="text" value="{escape(app.state.config_service.get().language or 'de')}">
          </label>
          <button type="submit" class="primary-button">Transkription starten</button>
        </form>
        <div class="job-progress" id="job-progress" hidden>
          <div class="progress-head">
            <strong id="job-title">Warte auf Job</strong>
            <span id="job-state" class="panel-meta">-</span>
          </div>
          <progress id="job-bar" value="0" max="100"></progress>
          <div class="job-meta">
            <span id="job-percent">0%</span>
            <span id="job-detail">Noch kein Job aktiv</span>
          </div>
          <div class="job-actions">
            <button type="button" id="cancel-job" class="secondary-button" disabled>Job abbrechen</button>
          </div>
          <pre id="job-output" class="job-output"></pre>
        </div>
        <div id="job-error" class="error-text" hidden></div>
      </article>
      <article class="panel">
        <div class="panel-header">
          <h3>Letzte Jobs</h3>
          <span class="panel-meta">{len(jobs)} Einträge</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Status</th>
                <th>Datei</th>
                <th>Fortschritt</th>
                <th>Dauer</th>
                <th>Text</th>
                <th>Fehler</th>
                <th>Aktion</th>
              </tr>
            </thead>
            <tbody id="job-list">
              {rows}
            </tbody>
          </table>
        </div>
      </article>
    </section>
    <script>
    (function() {{
      const form = document.getElementById('transcription-form');
      const fileInput = document.getElementById('media-file');
      const audioStreamInput = document.getElementById('audio-stream');
      const languageInput = document.getElementById('language');
      const progressWrap = document.getElementById('job-progress');
      const progressBar = document.getElementById('job-bar');
      const title = document.getElementById('job-title');
      const state = document.getElementById('job-state');
      const percent = document.getElementById('job-percent');
      const detail = document.getElementById('job-detail');
      const output = document.getElementById('job-output');
      const errorBox = document.getElementById('job-error');
      const cancelButton = document.getElementById('cancel-job');
      const jobList = document.getElementById('job-list');
      let currentJobId = null;
      let eventSource = null;

      const activeStates = new Set(['queued', 'running']);
      const terminalStates = new Set(['completed', 'failed', 'cancelled']);

      function escapeText(value) {{
        return String(value ?? '').replace(/[&<>"]/g, (match) => ({{'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}}[match]));
      }}

      function formatDuration(ms) {{
        if (ms == null) return '-';
        const totalSeconds = Math.max(0, Math.floor(ms / 1000));
        const hours = Math.floor(totalSeconds / 3600);
        const minutes = Math.floor((totalSeconds % 3600) / 60);
        const seconds = totalSeconds % 60;
        return `${{hours}}h ${{String(minutes).padStart(2, '0')}}m ${{String(seconds).padStart(2, '0')}}s`;
      }}

      function renderJob(job) {{
        const progress = job.progress_percent ?? 0;
        const titleText = job.source_filename || job.source_path || job.id;
        const text = (job.transcript_text || '').slice(0, 80);
        const error = job.error_message || '';
        const action = terminalStates.has(job.status)
          ? ''
          : `<button type="button" data-job-id="${{escapeText(job.id)}}" class="secondary-button cancel-inline">Cancel</button>`;
        return `
          <tr data-job-row="${{escapeText(job.id)}}">
            <td><span class="badge ${{job.status === 'completed' ? 'good' : job.status === 'failed' || job.status === 'cancelled' ? 'warn' : ''}}">${{escapeText(job.status)}}</span></td>
            <td>${{escapeText(titleText)}}</td>
            <td>
              <div class="inline-progress">
                <progress value="${{progress}}" max="100"></progress>
                <span>${{progress.toFixed ? progress.toFixed(2) : progress}}%</span>
              </div>
            </td>
            <td>${{formatDuration(job.total_duration_ms)}}</td>
            <td class="job-snippet">${{escapeText(text)}}</td>
            <td class="job-error-cell">${{escapeText(error)}}</td>
            <td>${{action}}</td>
          </tr>
        `;
      }}

      function renderJobs(jobs) {{
        jobList.innerHTML = jobs.map(renderJob).join('') || '<tr><td colspan="7" class="empty">Noch keine Import-Jobs vorhanden.</td></tr>';
        jobList.querySelectorAll('.cancel-inline').forEach((button) => {{
          button.addEventListener('click', async () => {{
            const jobId = button.getAttribute('data-job-id');
            if (!jobId) return;
            await fetch(`/api/transcriptions/${{encodeURIComponent(jobId)}}/cancel`, {{ method: 'POST' }});
          }});
        }});
      }}

      function updateCurrentJob(job) {{
        progressWrap.hidden = false;
        currentJobId = job.id;
        title.textContent = job.source_filename || job.id;
        state.textContent = job.status;
        progressBar.value = job.progress_percent ?? 0;
        percent.textContent = `${{(job.progress_percent ?? 0).toFixed(2)}}%`;
        detail.textContent = `${{job.current_chunk_index ?? 0}} / ${{job.total_chunks ?? 0}} Chunks, ${{formatDuration(job.processed_duration_ms)}} verarbeitet`;
        output.textContent = job.transcript_text || '';
        cancelButton.disabled = terminalStates.has(job.status);
        cancelButton.dataset.jobId = job.id;
      }}

      async function refreshJobs() {{
        const response = await fetch('/api/transcriptions?limit=20');
        if (!response.ok) return;
        const jobs = await response.json();
        renderJobs(jobs);
        const activeJob = jobs.find((job) => activeStates.has(job.status));
        if (activeJob && (!currentJobId || currentJobId === activeJob.id || !terminalStates.has(activeJob.status))) {{
          updateCurrentJob(activeJob);
        }}
      }}

      function handleEvent(job) {{
        if (!job || !job.id) return;
        updateCurrentJob(job);
        refreshJobs();
      }}

      function connectStream() {{
        if (eventSource) {{
          return;
        }}
        eventSource = new EventSource('/api/transcriptions/events');
        const handlers = ['job.queued', 'job.started', 'job.probed', 'job.progress', 'job.completed', 'job.failed', 'job.cancelled'];
        handlers.forEach((eventName) => {{
          eventSource.addEventListener(eventName, (event) => {{
            try {{
              handleEvent(JSON.parse(event.data));
            }} catch (error) {{
              console.error(error);
            }}
          }});
        }});
        eventSource.onerror = () => {{
          // Browser handles reconnects automatically.
        }};
      }}

      form.addEventListener('submit', async (event) => {{
        event.preventDefault();
        errorBox.hidden = true;
        const file = fileInput.files[0];
        if (!file) return;
        const formData = new FormData();
        formData.append('file', file);
        formData.append('audio_stream', audioStreamInput.value || '0');
        formData.append('language', languageInput.value || 'de');
        const response = await fetch('/api/transcriptions', {{
          method: 'POST',
          body: formData,
        }});
        if (!response.ok) {{
          const payload = await response.json().catch(() => ({{ detail: 'Upload fehlgeschlagen' }}));
          errorBox.hidden = false;
          errorBox.textContent = payload.detail || 'Upload fehlgeschlagen';
          return;
        }}
        const job = await response.json();
        updateCurrentJob(job);
        connectStream();
        await refreshJobs();
      }});

      cancelButton.addEventListener('click', async () => {{
        if (!cancelButton.dataset.jobId) return;
        await fetch(`/api/transcriptions/${{encodeURIComponent(cancelButton.dataset.jobId)}}/cancel`, {{ method: 'POST' }});
        await refreshJobs();
      }});

      refreshJobs();
      connectStream();
    }})();
    </script>
    """


def _build_transcription_detail_body(app: FastAPI, job: Any, chunks: list[Any]) -> str:
    transcript = job.transcript_text or "\n".join(
        chunk.transcript_text or "" for chunk in chunks if chunk.transcript_text
    ).strip()
    chunk_rows = "".join(_chunk_row(chunk) for chunk in chunks) or '<tr><td colspan="6" class="empty">Keine Chunk-Daten vorhanden.</td></tr>'
    return f"""
    <section class="panel">
      <div class="panel-header">
        <div>
          <h3>{escape(job.source_filename or job.id)}</h3>
          <div class="panel-meta">
            <a href="/transcriptions">Zurück zur Übersicht</a>
          </div>
        </div>
        <span class="badge {'good' if job.status == 'completed' else 'warn' if job.status in ('failed', 'cancelled') else ''}">{escape(job.status)}</span>
      </div>
      <div class="settings-grid transcription-meta-grid">
        {_kv("Job-ID", job.id)}
        {_kv("Quelle", job.source_path)}
        {_kv("Audio-Spur", str(job.audio_stream_index if job.audio_stream_index is not None else 0))}
        {_kv("Sprache", job.language or "-")}
        {_kv("Gesamtdauer", _ms(job.total_duration_ms))}
        {_kv("Fortschritt", f"{(job.progress_percent or 0):.2f}%")}
        {_kv("Refine-Fehler", getattr(job, "refine_error", None) or "-")}
      </div>
    </section>
    <section class="panel-grid transcription-detail-grid">
      <article class="panel">
        <div class="panel-header">
          <h3>Volltext</h3>
          <span class="panel-meta">{len(transcript)} Zeichen</span>
        </div>
        <pre class="job-output detail-output">{escape(transcript or "Noch kein Text gespeichert.")}</pre>
      </article>
      {_transcription_raw_panel(job)}
      <article class="panel">
        <div class="panel-header">
          <h3>Chunk-Übersicht</h3>
          <span class="panel-meta">{len(chunks)} Chunks</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Start</th>
                <th>Dauer</th>
                <th>Status</th>
                <th>Text</th>
                <th>Fehler</th>
              </tr>
            </thead>
            <tbody>
              {chunk_rows}
            </tbody>
          </table>
        </div>
      </article>
    </section>
    """


def _build_not_found_body(job_id: str) -> str:
    return f"""
    <section class="panel">
      <h3>Transkription nicht gefunden</h3>
      <p class="empty">Der Job <strong>{escape(job_id)}</strong> ist nicht mehr in SQLite vorhanden.</p>
      <p><a href="/transcriptions">Zurück zur Übersicht</a></p>
    </section>
    """


def _stat_card(label: str, value: str) -> str:
    return f'<div class="stat-card"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def _metric_panel(label: str, value: Any) -> str:
    return f'<article class="metric-card"><span>{escape(label)}</span><strong>{escape(str(value))}</strong></article>'


def _active_transcription_model(config: Any) -> str:
    if config.transcription_backend == "faster_whisper":
        return str(config.faster_whisper_model)
    return str(config.model_file)


def _active_transcription_device(config: Any) -> str:
    if config.transcription_backend == "faster_whisper":
        return f"{config.faster_whisper_device}/{config.faster_whisper_compute_type}"
    return "whisper.cpp CLI"


def _legacy_whisper_rows(config: Any) -> str:
    overrides = getattr(config, "overrides", {}) or {}
    if not (
        config.transcription_backend == "whisper_cpp_cli"
        or "whisper_exe" in overrides
        or "model_file" in overrides
    ):
        return ""
    return (
        '<div class="kv legacy-kv"><span>Legacy whisper.cpp</span>'
        f"<strong>{escape(str(config.whisper_exe))}</strong></div>"
        '<div class="kv legacy-kv"><span>Legacy GGML</span>'
        f"<strong>{escape(str(config.model_file))}</strong></div>"
    )


def _kv(label: str, value: str) -> str:
    return f'<div class="kv"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def _check_row(check: Any) -> str:
    status = "good" if check.healthy else "warn"
    return f'<div class="check-row"><span class="badge {status}">{escape(check.name)}</span><span>{escape(check.message)}</span></div>'


def _session_preview(session: Any) -> str:
    text = session.text or ""
    return f"""
    <div class="preview">
      <div><strong>{escape(session.id)}</strong></div>
      <div class="muted">{escape(session.status)}</div>
      <p>{escape(text[:160] or "Kein Text")}</p>
    </div>
    """


def _job_preview(job: Any) -> str:
    text = job.transcript_text or ""
    return f"""
    <div class="preview">
      <div><strong><a href="/transcriptions/{escape(job.id)}">{escape(job.id)}</a></strong></div>
      <div class="muted">{escape(job.status)}</div>
      <div class="inline-progress">
        <progress value="{job.progress_percent or 0}" max="100"></progress>
        <span>{escape(f'{(job.progress_percent or 0):.2f}%')}</span>
      </div>
      <p>{escape(text[:160] or "Noch kein Text")}</p>
    </div>
    """


def _job_row(job: Any) -> str:
    progress = job.progress_percent or 0
    text = escape((job.transcript_text or "")[:60])
    error = escape(job.error_message or "")
    open_link = f'<a class="secondary-button" href="/transcriptions/{escape(job.id)}">Öffnen</a>'
    action = open_link if job.status in ("completed", "failed", "cancelled") else f'{open_link} <button type="button" class="secondary-button" data-job-id="{escape(job.id)}">Cancel</button>'
    return f"""
    <tr data-job-row="{escape(job.id)}">
      <td><span class="badge {'good' if job.status == 'completed' else 'warn' if job.status in ('failed', 'cancelled') else ''}">{escape(job.status)}</span></td>
      <td><a href="/transcriptions/{escape(job.id)}">{escape(job.source_filename or job.source_path)}</a></td>
      <td>
        <div class="inline-progress">
          <progress value="{progress}" max="100"></progress>
          <span>{progress:.2f}%</span>
        </div>
      </td>
      <td>{escape(_ms(job.total_duration_ms))}</td>
      <td>{text}</td>
      <td>{error}</td>
      <td>{action}</td>
    </tr>
    """


def _chunk_row(chunk: Any) -> str:
    return f"""
    <tr>
      <td>{escape(str(chunk.chunk_index))}</td>
      <td>{escape(_seconds(chunk.start_seconds))}</td>
      <td>{escape(_seconds(chunk.duration_seconds))}</td>
      <td><span class="badge {'good' if chunk.status == 'completed' else 'warn' if chunk.status == 'failed' else ''}">{escape(chunk.status)}</span></td>
      <td>{escape((chunk.transcript_text or '')[:90])}</td>
      <td>{escape(chunk.error_message or '')}</td>
    </tr>
    """


def _session_row(session: Any) -> str:
    duration = _ms(session.end_to_end_duration_ms)
    text = escape((session.text or "")[:60])
    error = escape(session.error_message or "")
    return f"""
    <tr>
      <td>{escape(session.id)}</td>
      <td><span class="badge {'good' if session.status == 'completed' else 'warn'}">{escape(session.status)}</span></td>
      <td>{escape(session.started_at)}</td>
      <td>{escape(duration)}</td>
      <td>{text}</td>
      <td>{error}</td>
    </tr>
    """


def _ms(value: int | None) -> str:
    return "-" if value is None else f"{value} ms"


def _seconds(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.2f} s"
