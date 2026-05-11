FROM python:3.11-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV PYTHONUNBUFFERED=1
ENV VOXA_SERVER_MODE=1
ENV VOXA_ENABLE_HOTKEY=0
ENV VOXA_HOST=0.0.0.0
ENV DICTATE_TRANSCRIPTION_BACKEND=faster_whisper
ENV DICTATE_FASTER_WHISPER_DEVICE=cpu
ENV DICTATE_TRANSCRIPTION_RUNTIME_MODE=warm_process

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
