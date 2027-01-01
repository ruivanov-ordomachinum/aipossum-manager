<!-- translated from public/SECURITY.md @ f3ef48f -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../../SECURITY.md).

# Sicherheit

## Eine Schwachstelle melden

Bitte melden Sie Schwachstellen vertraulich über GitHubs Knopf „Report a vulnerability“ (Reiter Security dieses
Repositorys). Eröffnen Sie dafür kein öffentliches Issue.

## Hinweise zum Betrieb

- **Operatoren und Admins kontrollieren den Knoten faktisch.** Sie wählen Container-Images, Befehle und Mounts, und der
  Benutzer des Agenten ist in der Gruppe `docker`, was root gleichkommt. Geben Sie diese Rollen nur Personen, denen Sie
  eine Shell geben würden.
- Der Agent prüft die Befehle der Steuerzentrale gegen die eigenen Regeln des Knotens: Ordner, Images und ob das
  Dashboard den Agenten aktualisieren darf (`policy.json`, siehe [install.md](install.md)). Schlüssel und Systemordner
  sind immer gesperrt. Engines laufen ohne zusätzliche Linux-Capabilities und mit `no-new-privileges`, aber im
  Host-Netz, sodass sie Dienste auf 127.0.0.1 erreichen können. Das begrenzt den Schaden durch eine übernommene
  Steuerzentrale; eine Sandbox ist es nicht. Standardmäßig kann die Steuerzentrale auch den Agenten ersetzen; setzen Sie
  `"agent_update": false`, wenn Sie ihr das nicht anvertrauen wollen.
- Standardmäßig lauscht alles nur auf 127.0.0.1. `install.sh --lan` öffnet drei Ports ins Netz: `:8443` (Dashboard,
  HTTPS), `:8444` (ComfyUI und sein MCP-Server, HTTPS) und `:4000` (Modell-Gateway, einfaches HTTP, Client-Schlüssel
  sind also in der Leitung lesbar). Im Netz ist dasselbe Gateway unter `https://<knoten>:8443/gateway/v1` vorzuziehen.
  Der Installer gibt am Ende jede lauschende Adresse aus. Der Manager ist für ein vertrauenswürdiges LAN gebaut: Öffnen
  Sie diese Ports nicht ins Internet.
- Mit einem zweiten Knoten (`--link-addr`) lauscht die Steuerzentrale auch auf der Adresse des Direktlinks: `:18443`
  (mTLS) und `:8080` (HTTP, fürs Pairing). Der Pairing-Code wird nie gesendet: Beide Seiten beweisen, dass sie ihn
  kennen, und der Agent weist eine veränderte Antwort ab. Lokal gebaute Engine-Images werden ebenfalls über diesen
  HTTP-Port ohne Signatur kopiert; nutzen Sie also ein direktes Kabel, kein gemeinsames Netz.
- Hinter Ihrem eigenen Reverse-Proxy setzen Sie `DGX_TRUSTED_PROXIES` in `cp.local.env`. Sonst werden weitergeleitete
  Client-Adressen ignoriert.
- Geheimnisse werden auf dem Knoten erzeugt und verlassen ihn nie: `~/dgx/admin.pw`, `data/gateway/*.env`
  (Master-Key des Gateways, DB-Passwort), `data/keys/secrets.key` (verschlüsselt HF-Tokens), `data/pki/*.key`. Alle sind
  0600. Halten Sie sie aus der Versionsverwaltung heraus. Die nächtlichen Sicherungen in `data/backups` enthalten diese
  Schlüssel. Führen Sie `dgx-cp backup-key new` aus, um sie mit einem Schlüssel zu verschlüsseln, der nicht auf dem
  Knoten liegt; bis dahin sind sie unverschlüsselt, schützen Sie also jede Kopie.
- Ändern Sie das anfängliche Admin-Passwort nach der ersten Anmeldung. Updates und Knotenskripte brauchen es nicht.
- Ein gespeichertes Download-Token wird nur an seine eigenen Hosts (standardmäßig Hugging Face) und nur über HTTPS
  gesendet.
- HTTPS nutzt eine lokale Root `data/pki/web-ca.pem`. Ihre NameConstraints erlauben nur die Namen des Knotens,
  `localhost` und die Netze, in denen der Knoten ist (vor 0.4.3 erstellte Roots: alle privaten Adressen und `.local`).
  Vertrauen Sie dieser Root auf Ihrem PC, statt Zertifikatsprüfungen abzuschalten, oder nutzen Sie ein eigenes
  Zertifikat (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- Agenten verbinden sich per mTLS mit Zertifikaten der eigenen Cluster-CA der Steuerzentrale mit ihr, daher kann ein
  Knoten im Dashboard widerrufen werden.
- Code, den Modelle während Benchmarks schreiben, läuft in einer Docker-Sandbox ohne Netz mit CPU- und Zeitlimits.
- Einmal täglich fragt der Manager `api.github.com` nach der neuesten Release-Nummer, um einen Admin über eine neue
  Version zu informieren. Die Anfrage enthält keine Daten über die Installation, und nichts wird heruntergeladen oder
  installiert. Abschalten auf der Seite Nodes oder mit `DGX_UPDATE_CHECK=0` in `cp.local.env`.
- Ein Update startet nur, wenn ein Admin den Knopf drückt. Der Manager installiert ein Paket nur, wenn seine Prüfsumme
  mit dem in die laufende Version eingebauten Release-Schlüssel signiert ist (`cp/dgx_cp/relsig.py`) und seine Version
  neuer ist. Dieser Schlüssel liegt nicht auf GitHub, Zugriff auf das Repository allein reicht also nicht, um ein
  Update auszuliefern.
- Prüfung von Abhängigkeiten und Images: `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) und
  `scripts/spark/vulncheck.sh` (trivy auf dem Knoten).
