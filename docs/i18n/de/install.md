<!-- translated from docs/install.md @ 89246d6 -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../install.md).

# AIPossum Manager auf DGX OS installieren

Ein Befehl, mit oder ohne Internet. Zwei Schritte: ein Paket dort bauen, wo es Internet gibt, und es dann auf dem Knoten
installieren.

## 1. Das Paket (`scripts/release.sh`)

Auf einer arm64-Maschine mit Docker und Internet (der Spark selbst geht auch, aus dem Quellverzeichnis):

```bash
bash scripts/release.sh                                   # Code, Agent, UI, Python-Wheels, Dienst-Images
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # plus Engine-Images, für einen Knoten ganz ohne Netz (zig GB)
bash scripts/release.sh --no-images                       # ohne Images: install.sh lädt dieselben Versionen selbst
```

Für jedes Release nach v0.4.0 baut GitHub auch ein Paket ohne Images: Releases → Assets. Daneben liegen eine
Prüfsumme (`.sha256`) und die Signatur des Eigentümers (`.sha256.sig`). Auf einem Knoten, auf dem der Manager schon
läuft, prüfen Sie ein heruntergeladenes Paket mit `~/dgx/.venv/bin/dgx-cp verify-package <paket>.tar`. Vor der ersten
Installation mit OpenSSH:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

Das Ergebnis ist `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. Es enthält:

| | |
|---|---|
| `agent/dgx-agent` | das statische Agent-Binary |
| `ui/dist` | das gebaute Dashboard |
| `wheels/` | die Steuerzentrale und alle Abhängigkeiten (cp312, aarch64) für `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | Quellen der Steuerzentrale, Migrationen, Hilfsskripte |
| `images/` + `manifest` | `docker save` der Dienst-Images: Gateway (LiteLLM), Postgres 16, Prometheus, die Benchmark-Sandbox python:3.12-slim, SearXNG; mit `--engine` auch die Engines |
| `install.sh`, `SHA256SUMS`, `VERSION` | Installer, Prüfsummen, Version |

## 2. Installation (`install.sh`)

Als normaler Benutzer in der Gruppe `docker` (nicht root):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # nur Prüfungen, ändert nichts
bash install.sh             # installiert nach ~/dgx; erneut mit demselben oder neueren Paket ausgeführt = Update
```

**Neue Versionen.** Einmal täglich fragt der Manager GitHub nach der neuesten Release-Nummer und zeigt Admins die Leiste
„Version … is available“. GitHub sieht nur die Adresse der Anfrage; von selbst wird nichts heruntergeladen oder
installiert. Abschalten: Nodes → „Manager version“ oder `DGX_UPDATE_CHECK=0` in `cp.local.env`.

**Update per Klick** (Admins): Nodes → „Manager version“ → „Update to …“. Der Manager lädt das Release-Paket, prüft
die Signatur des Eigentümers und installiert es mit demselben `install.sh`. Das Dashboard ist ein, zwei Minuten nicht
erreichbar; Modelle und Gateway laufen weiter. Muss die neue Version das Gateway neu starten, fragt sie vorher. Startet
die neue Version nicht, wird sie nicht bereit oder verbindet sich der Agent des Knotens nicht binnen drei Minuten neu,
kommen das vorherige Programm, die Einstellungen und die Registry zurück; dasselbe passiert nach einem Stromausfall
mitten in der Installation. Auf einem Knoten ohne Internet nutzen Sie „Update from a file…“ mit den drei Dateien von der
Release-Seite (`.tar`, `.sha256`, `.sha256.sig`); ändert das Release die Prometheus-Version, laden Sie dessen Image
vorher. Das Installationsprotokoll ist `data/updates/install.log`. Den Knopf gibt es nur bei Installationen aus einem
Paket (`install.sh`). Agenten anderer Knoten werden danach aus derselben Nodes-Tabelle aktualisiert.

Prüfen Sie ein heruntergeladenes Paket mit seiner Signatur (Abschnitt 1): `SHA256SUMS` im Archiv schützt vor
Beschädigung, nicht vor Austausch.

Prüfungen: arm64, Docker ohne sudo, die nvidia-Runtime, python3 ≥ 3.12 mit venv, ≥ 10 GB Platte, freie Ports
(Steuerzentrale 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, Gateway 4000 und seine Datenbank 15432, Prometheus
9090/9091), systemd `--user`, linger, die Prüfsummen des Pakets. Das Verzeichnis `--dir` muss neu, leer oder eine
frühere Installation sein; in einem Verzeichnis, das etwas anderem gehört, ändert der Installer nichts.

Dann: `docker load` der Images → Code nach `~/dgx` → ein venv aus den Wheels des Pakets → `cp.env` → das eigene
Postgres des Gateways (`dgx-gateway-db`, 127.0.0.1:15432) und der Master-Key (auf dem Knoten erzeugt,
`data/gateway/*.env`, 0600) → der erste Admin (Passwort in `~/dgx/admin.pw`, 0600) → die Units `dgx-cp` und `dgx-agent`
(systemd `--user`) → Pairing des Agenten → `/readyz` und der Knoten online. Geheimnisse werden nie ausgegeben. Bricht
die Installation ab, führen Sie denselben Befehl erneut aus: Jeder Schritt prüft sein eigenes Ergebnis und macht dort
weiter, wo er fehlschlug.

**Update**: dasselbe `install.sh` aus einem neuen Paket. Die Dienste stoppen, die Registry wird nach
`data/backups/pre-upgrade-*.sqlite` kopiert (daneben die vorherige `cp.env`) und der Code ersetzt. `data/`, Schlüssel,
der Agentenzustand, Benutzer, alle Adressen und Ports und das Gateway-Image bleiben, Gateway-Clients merken also nichts.
Modelle und Gateway sind Container; ein Update startet sie nicht neu. Das Admin-Passwort wird nicht gebraucht.

Seit 0.4.3 ist ein Update von der Konsole so sicher wie der Knopf: Die vorherige Version wird zuerst beiseitegelegt, und
startet die neue nicht, wird sie nicht bereit oder verbindet sich ihr Agent nicht neu, kommen das vorherige Programm, die
Einstellungen und die Registry zurück. Auch Strg+C holt sie zurück; eine abgebrochene SSH-Sitzung unterbricht das Update
nicht.

**Wer nach der Installation lauscht** (der Installer gibt dieselbe Liste aus):

| Adresse | Was | Mit `--lan` |
|---|---|---|
| `127.0.0.1:8080` | Dashboard und API über HTTP, Gateway über die Steuerzentrale unter `/gateway/v1` | unverändert |
| `127.0.0.1:8443` | Dashboard über HTTPS, auch `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI und MCP über HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | Modell-Gateway (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | Agentenkanal, mTLS | unverändert |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | Gateway-Datenbank, Prometheus, Metriken der Steuerzentrale, Modell-Engines | unverändert |

Standardmäßig ist aus dem Netz nichts erreichbar. Vom PC aus einen Tunnel nutzen:
`ssh -L 8443:127.0.0.1:8443 <user>@<knoten>` und `https://localhost:8443` öffnen. Den Knoten fürs LAN öffnen:
`bash install.sh --lan` (wieder schließen mit `--no-lan`); einzeln: `--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`,
`--gateway-host ADDR`. Auf `:4000` gehen Client-Schlüssel unverschlüsselt; im Netz ist
`https://<knoten>:8443/gateway/v1` sicherer. `--link-addr` öffnet zusätzlich 8080 und 18443 auf der Adresse des
Direktlinks.

**Eigene Einstellungen der Steuerzentrale** kommen in `~/dgx/cp.local.env` (Zeilen `KEY=value`, dann
`systemctl --user restart dgx-cp`). Sie überschreiben `cp.env`, und Updates ändern diese Datei nie; früher in `cp.env`
ergänzte Zeilen werden automatisch dorthin verschoben. Beispiele: `DGX_LOG_FORMAT=text` für ein Textprotokoll statt JSON
(`journalctl --user -u dgx-cp`); `DGX_TRUSTED_PROXIES=10.0.0.5` für die Adresse Ihres eigenen Reverse-Proxys, die
einzige Quelle, von der die Steuerzentrale `X-Forwarded-For` und `X-Forwarded-Proto` annimmt. Der Proxy muss den
ursprünglichen `Host` weitergeben, weil `Origin` dagegen geprüft wird.

**Einmal, mit sudo:** `sudo loginctl enable-linger $USER` (Dienste starten beim Booten ohne Anmeldung); fehlt venv,
`sudo apt install python3-venv`; braucht Docker sudo, `sudo usermod -aG docker $USER`. Der Benutzer muss **vor** dem
Start von `user@UID` (dem systemd-`--user`-Manager) in der Gruppe docker sein; sonst kann Ihre Shell Docker nutzen, der
Agent aber nicht („permission denied … docker.sock“ beim Installieren einer Umgebung). install.sh prüft das und bittet
um `sudo reboot` (oder `sudo systemctl restart user@$(id -u)`). Auf einem Knoten ohne Netz lassen sich Umgebungen mit
der Quelle pull (zum Beispiel `llama.cpp:cuda13` von ghcr.io) nicht installieren; nutzen Sie Images aus dem Paket oder
Kit (`docker images | grep dgx-kit`, Quelle build).

**Optionen:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (kein Gateway), `--no-prometheus`, `--node-name`,
`--suffix` (eigene Unit-Namen und Container-Label des Agenten, für eine zweite Installation neben der ersten), die
Adressen oben.

**Deinstallieren:** `bash install.sh --uninstall` stoppt und entfernt alles, was zu dieser Installation gehört: Units,
das Gateway, seine Datenbank, Prometheus, den Suchdienst des Chats und die Modell-Container (`--keep-models` behält
sie). Das Datenverzeichnis und die Docker-Volumes bleiben, ihre Liste wird am Ende ausgegeben; ein erneutes
`install.sh` macht mit ihnen weiter. `--uninstall --purge` löscht nach einer Bestätigung auch die Daten (Registry,
Schlüssel, Sicherungen, Volumes) (ohne Terminal `--yes`). Modellgewichte und Docker-Images werden nie gelöscht.

### Eine Testinstallation neben einem laufenden System

Eine zweite Installation auf demselben Spark stört die laufende nicht: eigenes Verzeichnis, eigene Ports, Units und
Container-Labels des Agenten (`DGX_AGENT_SCOPE`). Gateway und Prometheus gibt es einmal pro Knoten, daher sind sie aus:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## Ein zweiter Knoten (zwei Sparks, direkter QSFP-Link)

Bis zu zwei Sparks, verbunden mit einem QSFP-Kabel. Steuerzentrale, Gateway und Prometheus laufen nur auf dem ersten
Knoten; der zweite führt nur den Agenten aus. Der Agent des zweiten Knotens und seine Modell-Engines arbeiten über den
Direktlink: gRPC (mTLS) und Pairing des Agenten gehen an die Link-Adresse des ersten Knotens, und die Engines lauschen
auf der Link-Adresse des zweiten (`DGX_AGENT_BIND`), wo Gateway, Prometheus, Chat und Benchmark sie erreichen. Im LAN
wird nichts Neues geöffnet.

1. **Link-Adressen** (sudo, einmal; überstehen Neustarts). Die Schnittstelle ist der ConnectX-Port mit dem Kabel
   (`ip -br link`, zum Beispiel `enp1s0f0np0`):

   ```
   # erster Knoten
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # zweiter Knoten: dasselbe mit 10.10.10.2/30
   ```
   Prüfen mit `ping -c 3 10.10.10.2` vom ersten Knoten.

2. **Der erste Knoten nimmt den zweiten an:** `bash install.sh --link-addr 10.10.10.1` (ein Update behält die Daten).
   Die Steuerzentrale lauscht dann auf `10.10.10.1:18443` (gRPC) und `10.10.10.1:8080` (die API fürs Pairing); Gateway
   und Modelle werden nicht neu gestartet.

3. **Pairing-Code:** im Dashboard des ersten Knotens → Nodes → „Add node“, Name `spark-2`. Der Code gilt einmal und
   15 Minuten lang. Der Code selbst geht nie über das Netz: Beide Knoten beweisen damit, wer sie sind, sodass niemand am
   Link einen eigenen Schlüssel oder ein eigenes Zertifikat unterschieben kann. Dafür müssen beide Seiten 0.4.3 oder
   neuer sein.

4. **Der zweite Knoten:** aus dem Paket (oder mit dem Agent-Binary vom ersten Knoten, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <code>`. Die Adresse für Engines wird automatisch erkannt
   (`ip route get`), sonst `--bind 10.10.10.2`. Läuft auf dem zweiten Knoten schon ein eigenständiges System, führen
   Sie dort zuerst `bash install.sh --uninstall` aus.

   Danach wird der Agent ohne Konsole aktualisiert: Sobald der erste Knoten aktualisiert ist, zeigt die Seite Nodes
   „Update to …“ für den zweiten. Modelle laufen weiter; verbindet sich die neue Version nicht binnen einer Minute neu,
   kehrt der Agent von selbst zur vorherigen zurück.

5. **Images und Gewichte:** Der zweite Knoten braucht eigene. Engine-Images werden wie gewohnt installiert (Engines →
   auf dem Knoten installieren); lokal gebaute Images werden automatisch vom ersten Knoten kopiert. Gewichte lokaler
   Modelle: per `rsync` an denselben Pfad; Gewichte von Hugging Face lädt der Agent herunter.

## Das Dashboard im LAN (HTTPS)

Eine neue Installation bietet HTTPS nur auf `127.0.0.1:8443`; fürs LAN `bash install.sh --lan` oder
`--https 0.0.0.0:8443` verwenden. Ein Update ändert die Adresse nicht und schaltet HTTPS nicht von selbst ein.

- HTTP auf `127.0.0.1:8080` bleibt (Tunnel, Skripte, der Agent des Steuerknotens); HTTPS ist dieselbe Steuerzentrale
  im selben Prozess.
- Das Knotenzertifikat `data/pki/web.pem` (Leaf + Root, öffentlich) mit dem Schlüssel `data/pki/web.key` (0600) ist von
  der lokalen Root des Dashboards `data/pki/web-ca.pem` signiert (Schlüssel `web-ca.key`, 0600, nie kopieren). Das ist
  nicht die Cluster-CA. Die Root ist per NameConstraints auf die Namen dieses Knotens, localhost und die Netze
  beschränkt, in denen der Knoten ist, sodass selbst ihr Schlüssel keine fremde Website fälschen kann. Vor 0.4.3
  erstellte Roots decken zusätzlich alle privaten Adressen und `.local` ab; sie bleiben, wie sie sind. Das SAN des Leafs
  enthält den Hostnamen, hostname.local, localhost und die IPv4-Adressen der physischen Schnittstellen; weitere Namen mit
  `DGX_CP_TLS_NAMES=a,b` in `cp.local.env`. Das Leaf wird neu ausgestellt, wenn die Steuerzentrale innerhalb von
  30 Tagen vor Ablauf startet oder eine neue Adresse sieht (WLAN-DHCP, der QSFP-Link). Solange der Knoten in denselben
  Netzen bleibt, ist auf dem PC nichts zu tun: Das Vertrauen in die Root (10 Jahre) bleibt.
- In ein anderes Netz umgezogen, oder eine ältere Root einengen: `data/pki/web-ca.key` und `data/pki/web-ca.pem`
  löschen, `systemctl --user restart dgx-cp` ausführen und die neue `web-ca.pem` auf dem PC importieren. Das Protokoll
  nennt die Adressen, die die aktuelle Root nicht abdeckt.
- **Eigenes Zertifikat.** In `cp.local.env` `DGX_CP_TLS_CERT=/path/fullchain.pem` und `DGX_CP_TLS_KEY=/path/key.pem`
  setzen (ohne Passphrase, für den Installationsbenutzer lesbar), dann `systemctl --user restart dgx-cp`. Dashboard und
  ComfyUI nutzen es, und es wird keine lokale Root erstellt. Nach jeder Erneuerung erneut neu starten. Lassen sich die
  Dateien nicht lesen, bleibt HTTPS aus und das Protokoll sagt warum; `http://127.0.0.1:8080` funktioniert über einen
  Tunnel weiter.
- Vertrauen auf einem Windows-PC, für die Root, einmal (keine Adminrechte nötig; Chrome und Edge nutzen es, Firefox hat
  eine eigene Liste):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Vergleichen Sie den Fingerabdruck beim Import mit `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`
  auf dem Knoten.
- Unter HTTPS ist das Sitzungscookie immer `Secure`. Eine zusätzliche Adresse, die nicht verfügbar ist (Link-Kabel,
  DHCP-Wechsel), hindert die Steuerzentrale nicht am Start; sie wird mit einer Warnung im Protokoll übersprungen.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## Knotennetzwerk aus dem Dashboard (WLAN, IPv4)

Nodes → „Network“ (nur Admins, Knoten online): Ethernet- und WLAN-Schnittstellen, Verbindung mit einem WLAN
(Netzsuche, SSID, Passwort), IPv4 per DHCP oder statische Adresse, Gateway und DNS. Es arbeitet über NetworkManager auf
dem Knoten.

- Optional. Eine polkit-Regel gibt dem Agenten das Recht, das Netz zu ändern, einmal pro Knoten (braucht sudo):
  `bash ~/dgx/scripts/network-admin.sh on` (Ihr Installationsverzeichnis, zum Beispiel `~/dgx`) (`off` entfernt sie,
  `status` prüft sie). Ohne sie ist die Seite nur lesbar. Vier NetworkManager-Aktionen sind erlaubt
  (`network-admin.sh rule` zeigt die Regel). Vor 0.4.2 waren alle Aktionen erlaubt; führen Sie `on` erneut aus, um eine
  ältere Regel einzuengen.
- Jede Änderung läuft unter einem NetworkManager-Checkpoint: Drücken Sie nicht binnen 90 Sekunden „Keep“, stellt der
  Knoten die vorherigen Einstellungen selbst wieder her. Eine falsche Adresse oder ein falsches Passwort schneidet den
  Knoten nicht dauerhaft ab.
- Der direkte QSFP-Link (`dgx-link`) wird nie geändert. Die Schnittstelle, über die der Agent die Steuerzentrale
  erreicht oder über die Ihr Browser verbunden ist, ändert sich nur mit einem ausdrücklichen Häkchen.
- Das WLAN-Passwort gelangt über den Speicher der Steuerzentrale zum Knoten und wird nie in die Registry, Protokolle
  oder Prozessargumente geschrieben; auf dem Knoten liegt es nur im NetworkManager-Profil (0600).
- Auf einer Veranstaltung: Verbinden Sie den Spark mit dem WLAN vor Ort über „Network“ → „Wi-Fi network…“ → Netz wählen
  → Passwort → „Connect“, dann „Keep“, sobald sich das Dashboard unter der neuen Adresse öffnet. Ein Netz, mit dem der
  Knoten schon verbunden war (ein NetworkManager-Profil existiert), braucht kein Passwort: Das gespeicherte wird
  genutzt; ein neues Passwort ersetzt es im selben Profil, ohne Duplikate.

## Offline (air-gapped)

Ein mit `--engine …` gebautes Paket enthält alles: Python-Wheels, das Agent-Binary, die UI, Dienst- und Engine-Images.
Modellgewichte sind `source_kind=local` (ein Ordner auf dem Knoten) oder vorab auf der Seite Weights heruntergeladen.
Datensätze der Qualitäts-Benchmarks werden beim ersten Lauf auf einem Knoten mit Internet in `data/bench/datasets`
zwischengespeichert; diesen Ordner können Sie zusammen mit dem Paket auf einen Offline-Knoten mitnehmen.

### Ein Kit für eine Veranstaltung: Paket + fertige Modelle (`scripts/kit.py`)

Zu Hause, auf einem Knoten mit funktionierenden Modellen (eine externe Platte mit ~150 GB):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

Das Kit enthält `manifest.json` (Modelldefinitionen mit Drafts und Einstellungen fürs spekulative Dekodieren,
Engine-Umgebungen, Gateway-Namen), `files/` (Gewichte, alle GGUF-Shards, Drafts, Mounts, warme vLLM-JIT-Caches; ohne sie
kompiliert der erste Start etwa 20 Minuten), ein `release.sh`-Paket mit den Engine-Images der Modelle und `kit.py`.
Gewichte von Hugging Face und per URL werden lokal, offline wird also nichts heruntergeladen. Ein erneuter Export kopiert
nur, was sich geändert hat.

Auf einem sauberen Knoten ohne Internet:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import prüft die Größen (`kit.py verify`) und schreibt nur in Modellordner (`mount_allowed_roots`) und JIT-Caches; ein
Pfad außerhalb davon im Manifest stoppt den Import vor der ersten Datei. Die Dateien kommen an dieselben Pfade (für einen
anderen Benutzer wird das Home-Verzeichnis in Pfaden und Einstellungen durch seines ersetzt). Der Import registriert die
Umgebungen aus den geladenen Images (kein pull), legt die Modelle an (vLLM mit `HF_HUB_OFFLINE=1`), veröffentlicht sie
im Gateway unter ihren bisherigen Namen, startet sie nacheinander und legt einen Gateway-Schlüssel in
`~/dgx/client.key` (0600) für Ihre Client-App an. Die Gateway-Adresse ist die IP des Knotens im Veranstaltungsnetz,
Port 4000 (mit `--lan` installieren: ohne lauscht das Gateway nur auf 127.0.0.1).

**Ein Cluster-Knoten wird eigenständig (von Hand, bis es einen Modus im Dashboard gibt).** Die Gewichte sind schon auf
dem Knoten, also muss nichts kopiert werden: Auf dem ersten Knoten
`kit.py export --out ~/kit-spark2 --models <die Modelle des Knotens> --manifest-only` ausführen, den Ordner auf den
Knoten kopieren (`scp -r`), dort `bash install.sh --uninstall` (der Cluster-Agent), eine volle Installation aus dem
Paket (`install.sh`) und `kit.py import --kit ~/kit-spark2 --start`. Dateien, die schon mit der richtigen Größe auf dem
Knoten liegen, werden nicht kopiert. Zurück in den Cluster: `install.sh --uninstall`, dann
`install.sh --join 10.10.10.1 --code <code>`.

<a id="backups"></a>

## Sicherungen

Jede Nacht schreibt die Steuerzentrale `data/backups/dgx-backup-<zeit>.tar.gz` (14 werden behalten): die Registry, die
Schlüssel, die Cluster-CA, die Geheimnisse des Gateways und seine Datenbank. Wer eine solche Datei hat, hat die
Schlüssel; verschlüsseln Sie Sicherungen also, bevor Sie sie irgendwohin kopieren:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # gibt den geheimen Schlüssel einmal aus: in den Passwortmanager legen
.venv/bin/dgx-cp backup-key show     # ist Verschlüsselung an, und mit welchem öffentlichen Schlüssel
```

Ab dann sind Sicherungen `….tar.gz.age`, und die schon vorhandenen werden sofort verschlüsselt. Der geheime Schlüssel
wird nicht auf dem Knoten gespeichert, und ohne ihn lassen sich die Sicherungen nicht öffnen. Haben Sie schon einen
[age](https://age-encryption.org)-Schlüssel, nutzen Sie `backup-key set age1…`; `backup-key off` schaltet die
Verschlüsselung für neue Sicherungen ab. Die Kopien vor Updates (`pre-upgrade-*.sqlite`) bleiben unverschlüsselt auf dem
Knoten: Das Rollback braucht sie.

Wiederherstellen (der aktuelle Zustand wird beiseitegelegt, nicht gelöscht):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # Liste
bash scripts/spark/restore.sh --check --key key.txt data/backups/<datei>.age      # nur prüfen
bash scripts/spark/restore.sh --key key.txt data/backups/<datei>.age              # ohne --key fragt es nach dem Schlüssel
```

## Was der Agent erlaubt (`policy.json`)

Der Agent prüft die Befehle der Steuerzentrale selbst. Ohne Einstellungen mountet, lädt und löscht er nur im
Home-Verzeichnis des Installationsbenutzers, in `/mnt`, `/media`, `/srv` und `/data`. Das Verzeichnis des Managers
selbst und versteckte Dateien im Home-Verzeichnis (`.ssh`, `.config`; `.cache` ist erlaubt) sind immer gesperrt, auch
über Symlinks.

Liegen Ihre Gewichte anderswo, oder wollen Sie strengere Regeln, legen Sie `policy.json` im Zustandsverzeichnis des
Agenten auf diesem Knoten an (`~/dgx/agent-state/policy.json`). Sie gilt ab dem nächsten Befehl, und das Dashboard kann
sie nicht ändern:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` ersetzt die Standardliste der Ordner.
- `images` begrenzt, welche Images laufen dürfen: ein Präfix mit `/` am Ende oder ein voller Name ohne Tag. Leer heißt
  beliebig.
- `agent_update: false` verbietet, diesen Agenten aus dem Dashboard zu aktualisieren.
- `relaxed_containers: true` startet Engines wie vor 0.4.3. Standardmäßig laufen sie ohne Dockers zusätzliche
  Privilegien (`--cap-drop ALL`, `no-new-privileges`) und mit eigenem Shared Memory statt dem des Hosts. Nur nutzen,
  wenn ein Engine-Image so nicht funktioniert.

Ein Tippfehler in der Datei lässt den Agenten Befehle ablehnen und den Fehler nennen, statt den Knoten zu öffnen.

## Podman

Rootless Podman mit GPU auf DGX OS wurde nicht auf Hardware getestet; es ist ein Kandidat für ein späteres Release.
Vorerst wird Docker verwendet.
