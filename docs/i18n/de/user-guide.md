<!-- translated from docs/user-guide.md @ 7a7a863 -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../user-guide.md).

# Dashboard-Anleitung

Das Dashboard öffnet sich unter `https://<knoten>:8443` (oder `https://localhost:8443` über einen Tunnel). Melden Sie
sich mit dem Konto an, das der Installer angelegt hat (`admin`, Passwort in `~/dgx/admin.pw`), und ändern Sie das
Passwort. Sprache (Englisch oder Russisch) und Design (hell, dunkel oder wie das System) werden in der oberen Leiste
gewählt und je Benutzer gespeichert. Die Oberfläche gibt es auf Englisch und Russisch; die Namen der Seiten und
Schaltflächen stehen hier so, wie sie in der englischen Oberfläche heißen.

**Rollen.** *Viewer* sehen alles außer Geheimnissen. *Operators* starten und stoppen zusätzlich Modelle, nutzen den
Chat und starten Benchmarks. *Admins* verwalten zusätzlich Knoten, Engines, Gateway-Schlüssel, Benutzer, das
Knotennetzwerk und Updates.

## Overview

Der Zustand des ganzen Clusters auf einen Blick: Zustand, Speicher, Temperatur und Last jedes Knotens, aktive Modelle
und das Diagramm **Cluster load** mit einer Linie je Knoten (GPU, CPU, Speicher, Temperatur) oder je Modell (Tokens
pro Sekunde). Eine graue gestrichelte Linie zeigt die Summe des Clusters.

## Models

Jedes Modell ist eine Karte mit Status, Knoten, Engine, Speicherbudget und Diagrammen (Durchsatz, Latenz, Zeit bis
zum ersten Token, Cache-Treffer, Annahme beim spekulativen Decoding).

- **Anlegen** eines Modells: Engine-Umgebung, Gewichte (lokales Verzeichnis, Datei oder Snapshot von Hugging Face
  oder eine URL), Speicherbudget, Engine-Argumente und Standardwerte für das Sampling. Für spekulatives Decoding
  fügen Sie ein Draft-Modell hinzu (lokal oder von Hugging Face); Verfahren wie DFlash und DSpark werden am Draft erkannt.
- Die Bereitschafts-Checkliste zeigt, was noch fehlt: Gewichte, Umgebung, Speicher. Vor einem Start prüft der
  Manager, ob das Modell in den freien Speicher des Knotens passt.
- **Start**, **Stop**, **Restart**. Parameter lassen sich ändern, solange das Modell gestoppt ist.
- **Publish** macht das Modell für Gateway-Clients unter seinem öffentlichen Namen sichtbar. Veröffentlichte Modelle
  sind standardmäßig vor Temperaturstopps geschützt. Das Umbenennen eines veröffentlichten Modells startet das
  Gateway für einige Sekunden neu.
- **Replicas** betreiben dasselbe Modell auf dem zweiten Knoten; das Gateway verteilt die Anfragen.
- Fällt ein Knoten aus, werden seine Modelle auf den anderen Knoten verschoben, wenn sie passen.
- **Open in chat** auf einer Karte öffnet den Test-Chat mit diesem Modell.

## Chat

Ein Test-Chat für Operators und Admins: mit einem Modell direkt oder über das Gateway sprechen, den Denkmodus für
Reasoning-Modelle wählen, die Kontextauslastung sehen, wiederholen, kopieren und das Gespräch als Markdown
exportieren. Die optionale Websuche (🌐) nutzt Ihr eigenes SearXNG auf dem Knoten und braucht ein Modell mit Tool-Calling.

## Requests

Das Anfrageprotokoll des Gateways (Modell, Schlüssel, Status, Tokens, Latenz) und zwei Bereiche für Admins:

- **Gateway keys:** Schlüssel für Client-Apps anlegen, auf Modelle beschränken, rotieren (der alte Schlüssel
  funktioniert noch eine Stunde) und widerrufen.
- **Gateway routes:** ein öffentlicher Name für mehrere Modelle, mit Gewichten oder einer Reihenfolge für den Fallback.

## Benchmark

Geschwindigkeit (Code, Prosa, langer Kontext, eine Lastkurve mit 1/2/4/8 Clients), Needle-in-a-Haystack, Code-Tests
in einer Sandbox ohne Netz und Qualitätssätze (GSM8K, MMLU-Pro, IFEval). Die Ergebnisse bleiben im Verlauf zum
Vergleich erhalten. Ein geschütztes Modell, das Clients bedient, wird schonend getestet: keine schweren Tests, erst
eine ruhige Phase, und der Lauf stoppt, sobald Client-Verkehr eintrifft.

## Weights

Die Gewichte-Bibliothek jedes Knotens: was auf der Platte liegt, welche Modelle es nutzen und wie viel Platz es
belegt. Laden Sie Gewichte vorab von Hugging Face oder einer URL und löschen Sie Gewichte, die kein Modell nutzt.
Hugging-Face-Tokens werden verschlüsselt gespeichert. Auch der Modellordner von ComfyUI wird hier verwaltet.

## Engines

Engine-Umgebungen (Container-Images `engine:version`) und wo sie installiert sind: auf einem Knoten installieren,
Speicher je Umgebung sehen und Umgebungen deinstallieren, die kein Modell braucht. Lokal auf einem Knoten gebaute
Images werden automatisch auf den anderen kopiert.

## Nodes

- **Add node** liefert einen Einmal-Pairing-Code für den zweiten Spark (siehe [install.md](../../install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** koppelt einen Knoten neu, der länger als seine Zertifikatslaufzeit aus war, und behält seine Identität.
- **Network** ändert WLAN- und IPv4-Einstellungen mit automatischem Rollback (siehe [install.md](../../install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** zeigt die installierte Version, prüft auf neue Releases und aktualisiert Manager und Agenten
  per Klick mit automatischem Rollback.

## Alerts

Offene Alarme und ihr Verlauf (Temperatur, Speicher, Platte, verlorener Knoten) sowie die **Thresholds**, die sie
auslösen. Eine Warntemperatur blockiert neue Starts; eine kritische stoppt ungeschützte Modelle.

## Users

Admins legen Benutzer an, vergeben Rollen, setzen Passwörter zurück und sperren Konten. Der letzte aktive Admin kann
nicht gesperrt werden.

## ComfyUI

ComfyUI läuft als Modell der Engine `comfyui` und hat eine eigene Seite unter `https://<knoten>:8444/<modellname>/`.
Agenten steuern es über den MCP-Server. Siehe [comfyui.md](comfyui.md).
