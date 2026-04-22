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
        {_kv("Sprache", config.language)}
        {_kv("Whisper", config.whisper_exe)}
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
        {_kv("Sprache", config.language)}
        {_kv("Whisper", config.whisper_exe)}
        {_kv("Modell", config.model_file)}
        {_kv("ffmpeg", config.ffmpeg_exe)}
        {_kv("Arbeitsordner", config.work_dir)}
      </div>
      <p class="hint">Konfiguration wird über die lokale API gepflegt und hier nur angezeigt.</p>
    </section>
    """


def _stat_card(label: str, value: str) -> str:
    return f'<div class="stat-card"><span>{escape(label)}</span><strong>{escape(value)}</strong></div>'


def _metric_panel(label: str, value: Any) -> str:
    return f'<article class="metric-card"><span>{escape(label)}</span><strong>{escape(str(value))}</strong></article>'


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
