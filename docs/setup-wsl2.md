# Engine einrichten: Docker Engine und NVIDIA Container Toolkit in WSL2

Die VOXA-Engine läuft unter der Docker Engine in einer WSL2-Distribution (Ubuntu), nicht unter Docker Desktop. Docker Desktop ist für Firmen ab 250 Mitarbeitern oder 10 Mio. $ Umsatz lizenzpflichtig (ADR 0002). Die GPU wird über das NVIDIA Container Toolkit durchgereicht.

Die Engine besteht aus zwei Diensten:

- `speaches`: Spracherkennung mit faster-whisper `large-v3-turbo`, ohne Host-Port.
- `engine`: VOXA-Engine-API, nur auf `127.0.0.1:8080` erreichbar, ohne Anmeldung.

## 1. WSL2 und Ubuntu

In PowerShell (als Administrator, einmalig):

```powershell
wsl --install -d Ubuntu
wsl -l -v   # Ubuntu muss VERSION 2 zeigen
```

Den NVIDIA-Treiber installiert man nur unter **Windows**. In Ubuntu wird kein Grafiktreiber installiert. Prüfen in Ubuntu:

```bash
nvidia-smi
```

## 2. Docker Engine in Ubuntu

Nach der offiziellen Anleitung für Ubuntu (docs.docker.com/engine/install/ubuntu):

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
  https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"   # danach WSL neu starten: wsl --shutdown
```

Falls systemd in WSL nicht aktiv ist, in `/etc/wsl.conf` eintragen und WSL neu starten:

```ini
[boot]
systemd=true
```

Prüfen:

```bash
docker run --rm hello-world
docker compose version
```

## 3. NVIDIA Container Toolkit

Nach docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html:

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

GPU im Container prüfen:

```bash
docker run --rm --gpus all ubuntu nvidia-smi
```

Die Ausgabe muss dieselbe GPU zeigen wie `nvidia-smi` unter Windows.

## 4. Engine starten

Im Repository (in WSL z. B. unter `/mnt/c/Users/<name>/git/VOXA`):

```bash
docker compose -f compose.yml -f compose.gpu.yml up -d
docker compose logs -f speaches   # erster Start lädt das Modell (ca. 1,6 GB) in das Volume hf-hub-cache
```

Ohne GPU genügt `docker compose up -d` (speaches läuft dann auf der CPU, deutlich langsamer).

Einstellungen über Umgebungsvariablen oder eine `.env` neben `compose.yml`:

| Variable | Standard | Bedeutung |
|---|---|---|
| `VOXA_STT_MODEL` | `deepdml/faster-whisper-large-v3-turbo-ct2` | Modell in speaches |
| `VOXA_VOCABULARY` | leer | Fachbegriffe, durch Komma getrennt; belegt beim ersten Start die Fachbegriff-Liste vor (danach `GET/PUT /api/fachbegriffe`), die als Prompt an speaches geht |
| `VOXA_ENGINE_PORT` | `8080` | Port der Engine auf `127.0.0.1` |

Die Sprache ist fest `de`. Das Modell bleibt nach dem ersten Gebrauch geladen (`STT_MODEL_TTL=-1` in `compose.yml`). Die Datenbank der Engine und das Audio laufender Besprechungen (`/data/audio`) liegen im Volume `voxa-data`.

## 5. Prüfen

Zustand von Engine und speaches:

```bash
curl -s http://127.0.0.1:8080/api/health
```

`"status": "ok"` heißt: speaches ist erreichbar und das Modell liegt bereit. `"degraded"` nennt den Grund unter `speaches.detail`.

Ein Diktat schicken (eine beliebige kurze Aufnahme `recording.wav`). Der erste Aufruf lädt das Modell auf die GPU und ist langsamer; gemessen wird ab dem zweiten:

```bash
curl -s -F "file=@recording.wav" http://127.0.0.1:8080/api/diktat
curl -s -o /dev/null -w "%{time_total}\n" -F "file=@recording.wav" http://127.0.0.1:8080/api/diktat
```

Die Antwort enthält `text` und `elapsed_ms` (Zeit der Spracherkennung in der Engine). Bitte beide Werte und `time_total` notieren. Vergleichswert: STEFAN misst für faster-whisper turbo auf der GPU 176 ms, nativ unter Windows (ADR 0001). Ob der Container unter WSL2 so schnell ist, ist noch nicht gemessen.
