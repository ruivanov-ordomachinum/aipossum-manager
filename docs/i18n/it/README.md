<!-- translated from public/README.md @ f1cd1c3 -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../../README.md).

# AIPossum Manager per NVIDIA DGX Spark

Un piano di controllo self-hosted per eseguire LLM e ComfyUI su una o due macchine NVIDIA DGX Spark (GB10). Offre una
dashboard web, la gestione del ciclo di vita dei modelli, motori vLLM e llama.cpp isolati in container e un gateway
LiteLLM compatibile con OpenAI con chiavi API. Telemetria, avvisi e una suite di benchmark sono inclusi.

> Progetto indipendente della comunità. Non affiliato a NVIDIA, né approvato o supportato da NVIDIA. «NVIDIA» e
> «DGX Spark» sono marchi di NVIDIA Corporation.

**[Prova la demo](https://ruivanov-ordomachinum.github.io/aipossum-manager/)**: la vera dashboard nel browser, con dati inventati di due Spark. Niente da installare.

## Funzionalità

- **Dashboard (10 lingue, chiaro/scuro):** nodi, grafici di GPU/CPU/memoria/temperatura, throughput per modello, avvisi.
- **Modelli:** da pesi locali o da Hugging Face. Avvio, arresto, riavvio, controlli di salute, verifica della memoria
  prima dell’avvio, spostamento automatico se un nodo si perde, repliche su due nodi, modelli protetti.
- **Motori:** vLLM e llama.cpp come immagini container compilate per GB10 (`docker/`), più la decodifica speculativa
  (draft DFlash/DSpark/EAGLE). Lo script `scripts/spark/vllm-update.py` aggiunge una nuova release o nightly di vLLM con un solo comando.
- **ComfyUI:** generazione di immagini e video accanto ai tuoi LLM, dietro lo stesso accesso, con un server MCP per gli agenti IA. [Dettagli più sotto](#comfyui).
- **Libreria dei pesi:** inventario, download ed eliminazione dei pesi per nodo; i token Hugging Face sono salvati cifrati.
- **Gateway:** LiteLLM su `:4000/v1` con un proprio Postgres, chiavi virtuali (creazione, rotazione, limiti), route con
  fallback e registro delle richieste.
- **Chat e benchmark:** chat di prova (diretta o tramite il gateway, con ricerca web opzionale tramite il tuo SearXNG),
  benchmark di velocità, «ago nel pagliaio», test di codice in una sandbox, GSM8K, MMLU-Pro e IFEval.
- **Gestione:** politica termica, backup notturni (cifrati se vuoi), un kit offline per installazioni senza rete
  (`scripts/kit.py`), aggiornamento del manager e degli agenti da release firmate, dalla dashboard o dalla console (una
  versione difettosa viene annullata), impostazioni di rete dei nodi (Wi-Fi/IPv4 con ripristino automatico), HTTPS in
  LAN con una CA locale limitata per nomi.

## ComfyUI

La generazione di immagini e video funziona sotto lo stesso manager dei tuoi LLM:

- **Si avvia e si arresta come un modello**, sul nodo che scegli. Tu indichi quanta memoria riservargli e il manager la conta
  insieme a quella degli LLM prima di ogni avvio.
- **Si apre dietro l’accesso alla dashboard** su `https://<nodo>:8444/<nome del modello>/`, per operatori e amministratori.
- **I file dei modelli** sono nella pagina Weights: ordinati per categoria, scaricati da Hugging Face, Civitai o da un link. La
  pagina mostra anche quali modelli mancano ai tuoi workflow salvati.
- **Gli agenti IA** usano il server MCP integrato su `https://<nodo>:8444/mcp`: eseguono i tuoi workflow salvati con nuovi prompt e
  impostazioni, mettono in coda serie di esecuzioni e raccolgono i risultati. Una chiave agente dà accesso solo alla
  generazione, non alle pagine di ComfyUI.

Per configurarlo, esegui `bash scripts/spark/build-comfyui.sh` sul nodo (circa 10 minuti) e aggiungi l’immagine nella pagina Engines.
Poi imposta la cartella dei modelli nella pagina Weights e crea un modello con il motore `comfyui`. ComfyUI-Manager non è
incluso, quindi i nodi personalizzati richiedono una tua immagine. Dettagli: [comfyui.md](comfyui.md).

## Requisiti

- NVIDIA DGX Spark o un altro sistema GB10 con DGX OS (Ubuntu 24.04, arm64), driver NVIDIA e Docker.
  `nvidia-smi` deve funzionare.
- Python ≥ 3.12 con venv, servizi utente di systemd (`loginctl enable-linger`), ≥ 10 GB liberi più lo spazio per
  modelli e immagini dei motori.
- Fino a due nodi; un secondo Spark si collega con un link QSFP diretto.

## Avvio rapido

Su una macchina arm64 con Docker e accesso a Internet (va bene lo Spark stesso):

```bash
bash scripts/release.sh             # crea dist/dgx-spark-manager-<versione>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # solo controlli, non cambia nulla
bash install.sh                     # installa in ~/dgx come servizi systemd --user, raggiungibile solo da questa macchina
bash install.sh --lan               # lo stesso, aperto alla rete locale: dashboard :8443, ComfyUI :8444, gateway :4000
```

Le release successive a v0.4.0 hanno anche, tra gli Assets, un pacchetto pronto senza immagini, per nodi con accesso a Internet.

La prima password di amministratore è in `~/dgx/admin.pw` (0600). La dashboard è servita su `https://localhost:8443` e
il gateway su `http://localhost:4000/v1`; con `--lan`, sostituisci `localhost` con l’indirizzo del nodo. Senza, usa un
tunnel: `ssh -L 8443:127.0.0.1:8443 <utente>@<nodo>`. Per aggiornare si usa lo stesso script; un aggiornamento fallito viene annullato. Le tue impostazioni
vanno in `~/dgx/cp.local.env`.

Le immagini dei motori non vengono pubblicate. Compilale sul nodo, da `docker/` oppure con
`vllm-update.py`, `build-llamacpp.sh` e `build-comfyui.sh` in `scripts/spark/`, poi aggiungile nella pagina Engines.

La guida completa è in [install.md](install.md): aggiornamenti, un secondo nodo, fiducia
HTTPS su Windows e installazione senza rete.

I nomi interni (servizi `dgx-cp` e `dgx-agent`, `~/dgx`, immagini `dgx-kit/*`) sono precedenti al nome AIPossum e
restano per compatibilità con le installazioni esistenti.

## Struttura del repository

| Percorso | Contenuto |
|---|---|
| `cp/` | Piano di controllo (Python, FastAPI): API REST, scheduler, gestione del gateway |
| `agent/` | Agente di nodo (Go): telemetria, container, pesi; gRPC mTLS verso il piano di controllo |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | Schema del registro SQLite |
| `docker/` | Immagini dei motori per GB10 |
| `scripts/` | Release, installazione, kit offline, script di nodo (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | Contratti REST e gRPC |

Come si combinano le parti: [architettura](architecture.md). Giro delle pagine: [guida alla dashboard](user-guide.md).
Tutta la documentazione: [`docs/`](../../README.md). I documenti di progetto originali e i mockup dell’interfaccia sono
conservati in russo in [`docs/design/`](../../design/).

## Sviluppo

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # controlli di coerenza dei contratti
```

## Sicurezza

Leggi [SECURITY.md](SECURITY.md) prima di esporre un nodo su una rete che non controlli.

## Ringraziamenti

Saluti e rispetto a [q-a-z](https://github.com/q-a-z), autore di **[DGX-kit](https://github.com/q-a-z/dgx-kit)**. È il
progetto che ha ispirato questo: prima abbiamo fatto girare il nostro Spark con esso, e ci ha mostrato quanto può essere
buona una dashboard self-hosted per questa macchina. Le idee di mettere tutti i modelli dietro un unico indirizzo
LiteLLM compatibile con OpenAI e di provare i modelli direttamente dalla dashboard vengono da lì. Dagli un’occhiata, e grazie!

AIPossum Manager è un progetto separato. Segnala i suoi bug qui, non a DGX-kit.

## Licenza

[Apache License 2.0](../../../LICENSE).
