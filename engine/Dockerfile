FROM python:3.12-slim-bookworm

WORKDIR /app

# Converts uploaded recordings (MP4, WAV, M4A, OGG) into Abschnitte; path: VOXA_FFMPEG / VOXA_FFPROBE.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY voxa_engine ./voxa_engine

ENV PYTHONUNBUFFERED=1
ENV VOXA_DATABASE_PATH=/data/voxa-engine.sqlite3

EXPOSE 8080

CMD ["uvicorn", "voxa_engine.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
