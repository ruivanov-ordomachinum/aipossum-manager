<!-- translated from docs/architecture.md @ 89246d6 -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../architecture.md).

# Architektur

AIPossum Manager betreibt LLMs und andere Modellserver auf einem oder zwei NVIDIA DGX Spark (GB10). Diese Seite
beschreibt das System in seinem heutigen Aufbau. Die ursprünglichen Entwurfsdokumente (Spezifikation v0.3, ADRs,
Stufenplan) liegen als historisches Archiv in [`design/`](../../design/).

## Komponenten

```mermaid
flowchart LR
  subgraph clients[Clients]
    B[Browser]
    A[Apps mit Gateway-Schlüssel]
    M[MCP-Agenten]
  end
  subgraph n1[Knoten 1: Steuerknoten]
    CP[Steuerzentrale<br/>dgx-cp]
    AG1[Agent<br/>dgx-agent]
    GW[Gateway<br/>LiteLLM :4000]
    PG[(Gateway-Postgres)]
    PR[(Prometheus)]
    E1[Engine-Container<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Knoten 2: optional]
    AG2[Agent<br/>dgx-agent]
    E2[Engine-Container]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 oder :8443/gateway/v1 --> GW
  CP -- Proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- QSFP-Verbindung --> E2
  AG1 -- mTLS gRPC :18443 --> CP
  AG2 -- mTLS gRPC über QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Komponente | Was sie ist | Wo sie läuft |
|---|---|---|
| **Steuerzentrale** (`cp/`, Dienst `dgx-cp`) | Python 3.12, FastAPI, ein Prozess. REST-API `/api/v1`, das Dashboard, der Proxy `/gateway/v1`, der ComfyUI/MCP-Proxy, der gRPC-Server für Agenten, der Scheduler und alle Hintergrundaufgaben. | Knoten 1, systemd `--user` |
| **Registry** | SQLite (`data/registry.sqlite`), Schema in `db/migrations/` (der Reihe nach angewendet, nie bearbeitet). Knoten, Modelle, Engines, Gewichte, Benutzer, Schlüssel, Alarme, Operationen, Benchmark-Läufe. | Knoten 1 |
| **Agent** (`agent/`, Dienst `dgx-agent`) | Statisches Go-Binary. Öffnet einen einzigen ausgehenden mTLS-gRPC-Stream zur Steuerzentrale und hat keinen eingehenden Steuerport. Sendet Telemetrie, startet Engine-Container über Docker, erfasst und lädt Gewichte, setzt Netzwerkeinstellungen über NetworkManager, aktualisiert sich selbst. | Jeder Knoten |
| **Gateway** (`dgx-gateway`) | LiteLLM-Container, OpenAI-kompatible API auf `:4000/v1`. Virtuelle Schlüssel, Routen mit Fallback, Anfrageprotokoll. Modelle und Schlüssel liegen in einem eigenen Postgres (`dgx-gateway-db`), das die Steuerzentrale verwaltet; Start und Stopp eines Modells starten das Gateway daher nicht neu. | Knoten 1 |
| **Prometheus** (`dgx-prometheus`) | Einziger Metrikspeicher (30 Tage). Findet Engine-Ziele per HTTP-Service-Discovery der Steuerzentrale; Alarmregeln werden aus der Registry erzeugt. | Knoten 1 |
| **Engines** | Ein Container je laufendem Modell, aus einem Image je `engine:version` (vLLM, llama.cpp, ComfyUI). Mehrere Versionen einer Engine laufen nebeneinander. Ports 18000–18999. | Beliebiger Knoten |
| **Dashboard** (`ui/`) | Single-Page-App mit React + Vite, ausgeliefert von der Steuerzentrale. Englisch/Russisch, helles/dunkles Design. | Browser |
| **Optionale Dienste** | SearXNG für die Websuche im Test-Chat (`127.0.0.1:18888`), ein Python-Sandbox-Container für Code-Tests im Benchmark (ohne Netz). | Knoten 1 |

## Netzwerk und Ports

Nach einer Standardinstallation lauscht alles auf `127.0.0.1`. `install.sh --lan` öffnet Dashboard, ComfyUI und
Gateway für das lokale Netz.

| Port | Dienst | Standard | Mit `--lan` |
|---|---|---|---|
| 8080 | Dashboard und API über HTTP, `/gateway/v1` | 127.0.0.1 | unverändert |
| 8443 | Dashboard und API über HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI und MCP über HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Gateway (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Agentenkanal, mTLS-gRPC | 127.0.0.1 | unverändert |
| 15432, 9090, 9091 | Gateway-Postgres, Prometheus, Metriken der Steuerzentrale | 127.0.0.1 | unverändert |
| 18000–18999 | Engine-Container | 127.0.0.1 (Knoten 1) oder Link-Adresse (Knoten 2) | unverändert |

Bei zwei Knoten ist der zweite Spark über ein direktes QSFP-Kabel verbunden (zum Beispiel `10.10.10.1` ↔
`10.10.10.2`). Die Steuerzentrale lauscht zusätzlich auf ihrer Link-Adresse für das Pairing (`8080`) und den
Agentenkanal (`18443`). Engines auf Knoten 2 lauschen auf dessen Link-Adresse; Gateway, Prometheus, Chat und
Benchmark erreichen sie über die Verbindung. Im LAN wird nichts Neues geöffnet.

## Sicherheitsmodell

- **Benutzer:** lokale Konten (argon2id) mit den Rollen Viewer, Operator und Admin. Das Dashboard nutzt ein
  HttpOnly-Session-Cookie, Skripte kurzlebige JWTs (`dgx-cp admin-token` auf dem Knoten). Anmeldeversuche sind begrenzt.
- **Agenten:** eine Cluster-CA in der Steuerzentrale (`data/pki/`) stellt jedem Agenten ein Leaf-Zertifikat aus
  (30 Tage, automatisch erneuert bei 80 %). Das Pairing nutzt einen Einmalcode von der Seite Nodes (15 Minuten); der
  Code selbst geht nie über das Netz, beide Seiten beweisen, dass sie ihn kennen. Ein widerrufener Knoten wird bei
  jeder Verbindung abgewiesen. Ein Knoten, der länger als die Zertifikatslaufzeit aus war, wird mit „Reconnect“ neu
  gekoppelt.
- **HTTPS des Dashboards:** eine eigene lokale Root (`data/pki/web-ca.pem`), per NameConstraints auf die Namen des
  Knotens, `localhost` und die Netze beschränkt, in denen der Knoten ist. Vertrauen Sie ihr einmal auf Ihrem PC; das
  Knotenzertifikat wird automatisch neu ausgestellt. Stattdessen geht auch ein eigenes Zertifikat
  (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Gateway-Clients:** virtuelle LiteLLM-Schlüssel, angelegt und rotiert auf der Gateway-Seite. Auf `:4000` werden sie
  unverschlüsselt übertragen; im Netz ist `https://<knoten>:8443/gateway/v1` vorzuziehen.
- **ComfyUI und MCP:** Dashboard-Anmeldung im Browser oder ein Agentenschlüssel je Instanz (`dgxk_…`), der nur die
  Batch-API und `/mcp` erreicht.
- **Geheimnisse auf der Platte:** Hugging-Face-Tokens und andere Geheimnisse sind mit AES-GCM verschlüsselt
  (`data/keys/secrets.key`).
- **Knotenregeln:** Der Agent prüft jeden Befehl gegen die eigenen Regeln des Knotens in `policy.json` (erlaubte
  Ordner, Images, ob das Dashboard den Agenten aktualisieren darf). Schlüssel und die Dateien des Managers selbst sind
  immer gesperrt.
- **Sicherungen:** verschlüsselt mit einem [age](https://age-encryption.org)-Schlüssel, dessen geheimer Teil nicht
  auf dem Knoten liegt (`dgx-cp backup-key new`).
- **Releases:** Pakete sind vom Eigentümer signiert; vor einem Update per Klick prüft der Manager die Signatur.

Lesen Sie [SECURITY.md](SECURITY.md), bevor Sie einen Knoten in einem Netz freigeben, das Sie nicht kontrollieren.

## Lebenszyklus eines Modells

1. **Engine.** Eine Umgebung ist ein Container-Image für `engine:version`. Es wird gepullt, aus `docker/` gebaut oder
   von Knoten 1 auf Knoten 2 kopiert, wenn nur Knoten 1 es hat.
2. **Gewichte.** Die Gewichte eines Modells sind lokal (ein Verzeichnis auf dem Knoten), von Hugging Face (Datei oder
   Snapshot, optional mit verschlüsseltem Token) oder von einer URL. Der Agent lädt sie in den Gewichte-Cache und
   prüft die Hashes. Drafts für spekulatives Decoding werden genauso geladen.
3. **Platzierung.** Der Scheduler wählt einen Knoten, der die Engine hat und genug freien Speicher (GB10 hat
   gemeinsamen Speicher; CUDA braucht *freien*, nicht *verfügbaren* Speicher, daher entfernt der Agent zuerst
   zwischengespeicherte Gewichtsdateien aus dem Page Cache). Bevorzugt wird der Knoten, der die Gewichte schon hat.
4. **Start.** Der Agent prüft den Befehl gegen die `policy.json` des Knotens, startet den Container mit den erzeugten
   Argumenten, Mounts und JIT-Caches (ohne zusätzliche Linux-Capabilities, mit `no-new-privileges`) und meldet den
   Zustand. Solange die Engine noch Kernel kompiliert, wird die Startfrist verlängert.
5. **Betrieb.** Ein veröffentlichtes Modell erscheint im Gateway unter seinem öffentlichen Namen. Metriken gehen an Prometheus.
6. **Umzug.** Sendet ein Knoten 30 Sekunden keinen Heartbeat, werden seine Modelle als `needs_relocation` markiert und
   auf den anderen Knoten verschoben, wenn sie passen. Kehrt der Knoten zurück, werden seine übrigen Container gestoppt.
7. **Temperaturrichtlinie.** Grenzwerte je Sensor: eine Warnung blockiert neue Starts, eine kritische Temperatur
   stoppt ungeschützte Modelle. Im Gateway veröffentlichte Modelle sind standardmäßig geschützt.

## Betrieb

- **Installation und Aktualisierung:** `scripts/release.sh` baut ein Offline-Paket; `install.sh` installiert oder
  aktualisiert es in `~/dgx` als systemd-Benutzerdienste. Ein fehlgeschlagenes Update wird zurückgerollt. Siehe
  [install.md](install.md).
- **Updates per Klick:** Der Manager fragt einmal täglich bei GitHub nach einem neuen Release. Ein Admin aktualisiert
  auf der Seite Nodes; startet die neue Version nicht oder meldet sich der Agent nicht zurück, werden vorherige
  Version, Einstellungen und Registry wiederhergestellt. Agenten auf anderen Knoten werden auf derselben Seite
  aktualisiert und rollen sich selbst zurück.
- **Sicherungen:** Registry, Schlüssel, Cluster-CA und Gateway-Datenbank werden jede Nacht in `data/backups/`
  gesichert (14 werden behalten) und verschlüsselt, sobald ein Sicherungsschlüssel gesetzt ist; `scripts/spark/restore.sh`
  stellt sie wieder her. Siehe [install.md](install.md#backups).
- **Offline-Kit:** `scripts/kit.py export|verify|import` kopiert Paket, Engine-Images, Gewichte und warme JIT-Caches
  auf ein externes Laufwerk und stellt sie auf einem Knoten ohne Internet wieder her.
- **Knotennetzwerk:** WLAN- und IPv4-Einstellungen auf der Seite Nodes, angewendet unter einem
  NetworkManager-Checkpoint, der nach 90 Sekunden zurückrollt, wenn nicht bestätigt wird. Die QSFP-Verbindung wird
  nie geändert.
- **Beobachtbarkeit:** Diagramme für Knoten und Modelle, Alarme (die Steuerzentrale fragt Prometheus ab), ein
  Anfrageprotokoll aus dem Gateway, JSON-Logs mit `trace_id` (`journalctl --user -u dgx-cp`).

## Aufbau des Repositorys

| Pfad | Inhalt |
|---|---|
| `cp/` | Steuerzentrale (Python) |
| `agent/` | Knoten-Agent (Go) |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | Schema der Registry |
| `docker/` | Rezepte für Engine-Images auf GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, Knoten-Skripte in `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | REST- und gRPC-Verträge |
| `docs/` | Diese Dokumentation; `docs/design/` enthält die ursprünglichen Entwurfsdokumente und UI-Mockups |
