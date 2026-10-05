# Docker Engine in WSL2 statt Docker Desktop

Die Engine läuft lokal unter der Docker Engine in einer WSL2-Distribution (Ubuntu). Die GPU wird über das NVIDIA Container Toolkit durchgereicht. Docker Desktop verwenden wir nicht, weil es für Firmen ab 250 Mitarbeitern oder 10 Mio. $ Umsatz lizenzpflichtig ist. Lokal und auf dem späteren Server läuft dieselbe Compose-Datei. STEFAN ist bereits so eingerichtet (dort ADR 0002).
