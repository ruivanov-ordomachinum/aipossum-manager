<!-- translated from public/README.md @ f1cd1c3 -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../../README.md).

# AIPossum Manager für NVIDIA DGX Spark

Eine selbst gehostete Steuerzentrale, um LLMs und ComfyUI auf einem oder zwei NVIDIA DGX Spark (GB10) zu
betreiben. Sie erhalten ein Web-Dashboard, die Verwaltung des Modell-Lebenszyklus, isolierte vLLM- und
llama.cpp-Engines in Containern und ein OpenAI-kompatibles LiteLLM-Gateway mit API-Schlüsseln. Telemetrie, Alarme
und eine Benchmark-Suite sind enthalten.

> Unabhängiges Community-Projekt. Nicht mit NVIDIA verbunden und weder von NVIDIA unterstützt noch empfohlen.
> „NVIDIA“ und „DGX Spark“ sind Marken der NVIDIA Corporation.

**[Live-Demo ausprobieren](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: das echte Dashboard im Browser, mit erfundenen Daten von zwei Sparks. Keine Installation nötig.

## Funktionen

- **Dashboard (10 Sprachen, hell/dunkel):** Knoten, Diagramme für GPU/CPU/Speicher/Temperatur, Durchsatz je Modell, Alarme.
- **Modelle:** aus lokalen Gewichten oder von Hugging Face. Starten, Stoppen, Neustarten, Health-Checks, eine
  Speicherprüfung vor dem Start, automatischer Umzug bei Ausfall eines Knotens, Replikate auf zwei Knoten, geschützte Modelle.
- **Engines:** vLLM und llama.cpp als für GB10 gebaute Container-Images (`docker/`), dazu spekulatives Decoding
  (DFlash/DSpark/EAGLE-Drafts). Das Skript `scripts/spark/vllm-update.py` fügt ein neues vLLM-Release oder Nightly mit einem Befehl hinzu.
- **ComfyUI:** Bild- und Videoerzeugung neben Ihren LLMs, hinter derselben Anmeldung, mit einem MCP-Server für KI-Agenten. [Mehr dazu unten](#comfyui).
- **Gewichte-Bibliothek:** Modellgewichte je Knoten erfassen, herunterladen und löschen; Hugging-Face-Tokens werden verschlüsselt gespeichert.
- **Gateway:** LiteLLM auf `:4000/v1` mit eigenem Postgres, virtuelle Schlüssel (anlegen, rotieren, einschränken),
  Routen mit Fallback und ein Anfrageprotokoll.
- **Chat und Benchmark:** Test-Chat (direkt oder über das Gateway, optional mit Websuche über Ihr eigenes SearXNG),
  Benchmarks für Geschwindigkeit, Needle-in-a-Haystack, Code-Tests in einer Sandbox, GSM8K, MMLU-Pro und IFEval.
- **Betrieb:** Temperaturrichtlinie, nächtliche Sicherungen (auf Wunsch verschlüsselt), ein Offline-Kit für
  Installationen ohne Netz (`scripts/kit.py`), Updates von Manager und Agenten aus signierten Releases, über das
  Dashboard oder die Konsole (eine defekte Version wird zurückgerollt), Netzwerkeinstellungen der Knoten (WLAN/IPv4 mit
  automatischem Rollback), HTTPS im LAN mit einer namensbeschränkten lokalen CA.

## ComfyUI

Bild- und Videoerzeugung läuft unter demselben Manager wie Ihre LLMs:

- **Startet und stoppt wie ein Modell**, auf dem Knoten Ihrer Wahl. Sie legen fest, wie viel Speicher dafür reserviert wird, und
  der Manager rechnet das vor jedem Start zusammen mit den LLMs ein.
- **Öffnet sich hinter der Dashboard-Anmeldung** unter `https://<Knoten>:8444/<Modellname>/`, für Operatoren und Administratoren.
- **Modelldateien** finden Sie auf der Seite Weights: nach Kategorie sortiert, geladen von Hugging Face, Civitai oder über einen
  Link. Die Seite zeigt auch, welche Modelle Ihren gespeicherten Workflows fehlen.
- **KI-Agenten** nutzen den eingebauten MCP-Server unter `https://<Knoten>:8444/mcp`: Sie starten Ihre gespeicherten Workflows mit
  neuen Prompts und Einstellungen, reihen Serien ein und holen die Ergebnisse ab. Ein Agentenschlüssel erlaubt nur die
  Erzeugung, nicht den Zugriff auf die ComfyUI-Seiten.

Zum Einrichten führen Sie auf dem Knoten `bash scripts/spark/build-comfyui.sh` aus (etwa 10 Minuten) und fügen das Image auf der Seite
Engines hinzu. Legen Sie dann auf der Seite Weights den Modellordner fest und erstellen Sie ein Modell mit der Engine `comfyui`.
ComfyUI-Manager ist nicht enthalten, eigene Nodes brauchen daher ein eigenes Image. Einzelheiten: [comfyui.md](comfyui.md).

## Voraussetzungen

- NVIDIA DGX Spark oder ein anderes GB10-System mit DGX OS (Ubuntu 24.04, arm64), NVIDIA-Treiber und Docker.
  `nvidia-smi` muss funktionieren.
- Python ≥ 3.12 mit venv, systemd-Benutzerdienste (`loginctl enable-linger`), ≥ 10 GB freier Speicher plus Platz
  für Modelle und Engine-Images.
- Bis zu zwei Knoten; ein zweiter Spark wird über eine direkte QSFP-Verbindung angeschlossen.

## Schnellstart

Auf einem arm64-Rechner mit Docker und Internetzugang (der Spark selbst genügt):

```bash
bash scripts/release.sh             # baut dist/dgx-spark-manager-<version>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # nur Prüfungen, ändert nichts
bash install.sh                     # installiert nach ~/dgx als systemd --user-Dienste, nur von diesem Rechner erreichbar
bash install.sh --lan               # dasselbe, offen für das lokale Netz: Dashboard :8443, ComfyUI :8444, Gateway :4000
```

Releases nach v0.4.0 bieten unter Assets zusätzlich ein fertiges Paket ohne Images, für Knoten mit Internetzugang.

Das erste Administratorpasswort steht in `~/dgx/admin.pw` (0600). Das Dashboard läuft unter `https://localhost:8443`,
das Gateway unter `http://localhost:4000/v1`; mit `--lan` ersetzen Sie `localhost` durch die Adresse des Knotens.
Ohne `--lan` verwenden Sie einen Tunnel: `ssh -L 8443:127.0.0.1:8443 <user>@<knoten>`. Aktualisiert wird mit demselben Skript; ein fehlgeschlagenes Update wird zurückgerollt. Eigene Einstellungen gehören in `~/dgx/cp.local.env`.

Engine-Images werden nicht veröffentlicht. Bauen Sie sie auf dem Knoten, aus `docker/` oder mit
`vllm-update.py`, `build-llamacpp.sh` und `build-comfyui.sh` aus `scripts/spark/`, und fügen Sie sie dann auf der Seite Engines hinzu.

Die vollständige Anleitung steht in [install.md](install.md): Updates, ein zweiter Knoten,
HTTPS-Vertrauen unter Windows und Installation ohne Netz.

Interne Namen (Dienste `dgx-cp` und `dgx-agent`, `~/dgx`, Images `dgx-kit/*`) sind älter als der Name AIPossum und
bleiben aus Kompatibilität mit bestehenden Installationen erhalten.

## Aufbau des Repositorys

| Pfad | Inhalt |
|---|---|
| `cp/` | Steuerzentrale (Python, FastAPI): REST-API, Scheduler, Gateway-Verwaltung |
| `agent/` | Knoten-Agent (Go): Telemetrie, Container, Gewichte; mTLS-gRPC zur Steuerzentrale |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | Schema der SQLite-Registry |
| `docker/` | Engine-Images für GB10 |
| `scripts/` | Release, Installation, Offline-Kit, Knoten-Skripte (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | REST- und gRPC-Verträge |

Wie die Teile zusammenspielen: [Architektur](architecture.md). Rundgang durch die Seiten: [Dashboard-Anleitung](user-guide.md).
Gesamte Dokumentation: [`docs/`](../../README.md). Die ursprünglichen Entwurfsdokumente und UI-Mockups liegen auf
Russisch in [`docs/design/`](../../design/).

## Entwicklung

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # Konsistenzprüfungen der Verträge
```

## Sicherheit

Lesen Sie [SECURITY.md](SECURITY.md), bevor Sie einen Knoten in einem Netz freigeben, das Sie nicht kontrollieren.

## Dank

Grüße und Respekt an [q-a-z](https://github.com/q-a-z), den Autor von **[DGX-kit](https://github.com/q-a-z/dgx-kit)**.
Dieses Projekt hat unseres inspiriert: Wir haben unseren Spark zuerst damit betrieben, und es hat gezeigt, wie gut ein
selbst gehostetes Dashboard für diese Maschine sein kann. Die Ideen, alle Modelle hinter einer OpenAI-kompatiblen
LiteLLM-Adresse zu bündeln und Modelle direkt im Dashboard zu testen, stammen von dort. Schauen Sie es sich an, und danke!

AIPossum Manager ist ein eigenständiges Projekt. Melden Sie Fehler bitte hier, nicht bei DGX-kit.

## Lizenz

[Apache License 2.0](../../../LICENSE).
