<!-- translated from docs/comfyui.md @ 7a7a863 -->
> Übersetzung aus dem Englischen. Bei Abweichungen gilt der [englische Text](../../comfyui.md).

# ComfyUI im Manager

ComfyUI läuft als verwaltete Engine (`comfyui`): ein Container auf dem gewählten Knoten mit einer Speicherreservierung,
gestartet und gestoppt auf der Seite Models. Der Modellordner von ComfyUI wird auf der Seite Weights verwaltet.

## Zugriff

Der Manager stellt ComfyUI auf einem eigenen HTTPS-Port bereit (standardmäßig `8444` auf der HTTPS-Adresse des
Dashboards; `DGX_COMFY_LISTEN=host:port` in `cp.local.env` ändert ihn, `off` schaltet ihn ab). Das Zertifikat ist
das des Dashboards.

- Browser: `https://<host>:8444/<modellname>/`. Die Anmeldung ist dieselbe wie beim Dashboard (Operators und Admins).
- Agenten und Skripte: Legen Sie auf der Karte des ComfyUI-Modells einen Agentenschlüssel an und senden Sie
  `Authorization: Bearer dgxk_…`.
  - Der Schlüssel erreicht nur die Batch-API: `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` und `ws`, unter `https://<host>:8444/<modellname>/api/…`.
  - Die Seiten, Einstellungen und der Manager von ComfyUI sind mit einem Schlüssel nicht erreichbar.

## MCP-Server für Agenten

`https://<host>:8444/mcp` spricht MCP über Streamable HTTP (JSON-Antworten, kein SSE) und nutzt denselben Agentenschlüssel.

```sh
claude mcp add --transport http comfyui https://<host>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Node.js-Clients müssen der Root des Dashboards vertrauen: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

Workflows stammen aus ComfyUI selbst:

1. Speichern Sie den Workflow in der ComfyUI-Oberfläche.
2. Führen Sie denselben Workflow dort einmal aus und lassen Sie ihn erfolgreich beenden.

Sein API-Graph aus diesem Lauf wird zur Vorlage. Die Vorlage wird in `user/<user>/dgx-templates/` festgehalten und
übersteht so einen Neustart von ComfyUI. Ein neuerer erfolgreicher Lauf in der Oberfläche ersetzt sie; mit `pin_run`
festgehaltene Vorlagen bleiben unverändert.

Läufe werden gespeicherten Workflows anhand des Graphen selbst zugeordnet, da die eingebauten Vorlagen von ComfyUI
oft dieselbe Workflow-ID haben. Eine Vorlage auszuführen und sie dann unverändert zu speichern, funktioniert ebenfalls.
Wenn Sie einen Workflow stark geändert haben, ohne ihn zu speichern, speichern Sie ihn und führen ihn erneut aus,
oder verwenden Sie `pin_run`.

Nodes, die kostenpflichtige APIs von comfy.org aufrufen (OpenAI und andere), nutzen die comfy.org-Anmeldung der
Browsersitzung und funktionieren daher nicht in Läufen von Agenten.

| Werkzeug | Was es tut |
|---|---|
| `list_workflows` | Listet gespeicherte Workflows und festgehaltene Vorlagen. Ist `runnable` false, nennt `reason_text` den Grund (`not_run`, `run_failed`). `unsaved_runs` listet Graphen, die ausgeführt, aber nie gespeichert wurden. |
| `recent_runs` | Listet die letzten Läufe aus der Oberfläche und von Agenten: Status, Node-Fehler, welcher Workflow, Ausgabedateien. |
| `describe_workflow` | Listet die änderbaren Eingaben mit Schlüsseln `<node id>.<input>` oder `<node title>.<input>` und ihren aktuellen Werten. |
| `run_workflow` | Stellt Läufe in die Warteschlange. Nimmt `params` oder `batch` (eine Liste von params-Objekten) und `count`. Werden mehrere Läufe eingereiht, werden Seeds zufällig gewählt, außer `randomize_seed` ist false. |
| `get_results` | Liefert Status und Ausgabedateien jedes Laufs als Proxy-URLs, die mit demselben Schlüssel abgerufen werden. `wait_s` wartet auf das Ende; `inline_images` liefert bis zu 8 Bilder direkt in der Antwort. |
| `upload_image` | Lädt ein Eingabebild für `LoadImage` hoch. |
| `queue_status` | Zeigt laufende und wartende Aufträge und den freien VRAM. |
| `pin_run` | Hält einen bestimmten erfolgreichen Lauf als benannte Vorlage fest, auch den Lauf eines ungespeicherten Workflows. |

Jedes Werkzeug nimmt ein optionales `instance` (den Namen des ComfyUI-Modells). Es wird nur gebraucht, wenn mehr als ein ComfyUI läuft.
