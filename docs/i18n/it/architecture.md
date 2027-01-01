<!-- translated from docs/architecture.md @ f3ef48f -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../architecture.md).

# Architettura

AIPossum Manager esegue LLM e altri server di modelli su una o due macchine NVIDIA DGX Spark (GB10). Questa pagina
descrive il sistema così com’è costruito oggi. I documenti di progetto originali (specifica v0.3, ADR, piano a fasi)
sono conservati in [`design/`](../../design/) come archivio storico.

## Componenti

```mermaid
flowchart LR
  subgraph clients[Client]
    B[Browser]
    A[App con chiave del gateway]
    M[Agenti MCP]
  end
  subgraph n1[Nodo 1: nodo di controllo]
    CP[Piano di controllo<br/>dgx-cp]
    AG1[Agente<br/>dgx-agent]
    GW[Gateway<br/>LiteLLM :4000]
    PG[(Postgres del gateway)]
    PR[(Prometheus)]
    E1[Container dei motori<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Nodo 2: opzionale]
    AG2[Agente<br/>dgx-agent]
    E2[Container dei motori]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 o :8443/gateway/v1 --> GW
  CP -- proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- link QSFP --> E2
  AG1 -- gRPC mTLS :18443 --> CP
  AG2 -- gRPC mTLS via QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Componente | Cos’è | Dove gira |
|---|---|---|
| **Piano di controllo** (`cp/`, servizio `dgx-cp`) | Python 3.12, FastAPI, un solo processo. API REST `/api/v1`, la dashboard, il proxy `/gateway/v1`, il proxy ComfyUI/MCP, il server gRPC per gli agenti, lo scheduler e tutti i processi in background. | Nodo 1, systemd `--user` |
| **Registro** | SQLite (`data/registry.sqlite`), schema in `db/migrations/` (applicate in ordine, mai modificate). Nodi, modelli, motori, pesi, utenti, chiavi, avvisi, operazioni, esecuzioni di benchmark. | Nodo 1 |
| **Agente** (`agent/`, servizio `dgx-agent`) | Binario Go statico. Apre un unico flusso gRPC mTLS in uscita verso il piano di controllo e non ha porte di controllo in ingresso. Invia telemetria, avvia i container dei motori tramite Docker, inventaria e scarica i pesi, applica le impostazioni di rete tramite NetworkManager, si aggiorna da solo. | Ogni nodo |
| **Gateway** (`dgx-gateway`) | Container LiteLLM, API compatibile con OpenAI su `:4000/v1`. Chiavi virtuali, route con fallback, registro delle richieste. Modelli e chiavi stanno in un Postgres dedicato (`dgx-gateway-db`) gestito dal piano di controllo, quindi avviare o fermare un modello non riavvia il gateway. | Nodo 1 |
| **Prometheus** (`dgx-prometheus`) | L’unico archivio delle metriche (30 giorni). Trova i target dei motori tramite la service discovery HTTP del piano di controllo; le regole di avviso sono generate dal registro. | Nodo 1 |
| **Motori** | Un container per ogni modello in esecuzione, da un’immagine per `engine:version` (vLLM, llama.cpp, ComfyUI). Più versioni dello stesso motore possono funzionare insieme. Porte 18000–18999. | Qualsiasi nodo |
| **Dashboard** (`ui/`) | Single-page app React + Vite, servita dal piano di controllo. Inglese/russo, tema chiaro/scuro. | Browser |
| **Servizi opzionali** | SearXNG per la ricerca web nella chat di prova (`127.0.0.1:18888`), un container sandbox Python per i test di codice del benchmark (senza rete). | Nodo 1 |

## Rete e porte

Dopo un’installazione predefinita tutto ascolta su `127.0.0.1`. `install.sh --lan` apre dashboard, ComfyUI e gateway
alla rete locale.

| Porta | Servizio | Predefinito | Con `--lan` |
|---|---|---|---|
| 8080 | Dashboard e API in HTTP, `/gateway/v1` | 127.0.0.1 | invariato |
| 8443 | Dashboard e API in HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI e MCP in HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Gateway (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Canale degli agenti, gRPC mTLS | 127.0.0.1 | invariato |
| 15432, 9090, 9091 | Postgres del gateway, Prometheus, metriche del piano di controllo | 127.0.0.1 | invariato |
| 18000–18999 | Container dei motori | 127.0.0.1 (nodo 1) o l’indirizzo del link (nodo 2) | invariato |

Con due nodi, il secondo Spark è collegato da un cavo QSFP diretto (per esempio `10.10.10.1` ↔ `10.10.10.2`). Il piano
di controllo ascolta anche sul proprio indirizzo del link per l’abbinamento (`8080`) e il canale degli agenti
(`18443`). I motori del nodo 2 ascoltano sull’indirizzo del link del nodo 2; gateway, Prometheus, chat e benchmark li
raggiungono tramite il link. In LAN non si apre nulla di nuovo.

## Modello di sicurezza

- **Utenti:** account locali (argon2id) con i ruoli viewer, operator e admin. La dashboard usa un cookie di sessione
  HttpOnly; gli script usano JWT di breve durata (`dgx-cp admin-token` sul nodo). I tentativi di accesso sono limitati.
- **Agenti:** una CA di cluster nel piano di controllo (`data/pki/`) rilascia a ogni agente un certificato (30 giorni,
  rinnovato automaticamente all’80 %). L’abbinamento usa un codice monouso dalla pagina Nodes (15 minuti); il codice non
  attraversa mai la rete, entrambe le parti dimostrano di conoscerlo. Un nodo revocato viene rifiutato a ogni
  connessione. Un nodo rimasto spento più a lungo della validità del certificato si riabbina con «Reconnect».
- **HTTPS della dashboard:** una radice locale separata (`data/pki/web-ca.pem`) limitata da NameConstraints ai nomi
  del nodo, a `localhost` e alle reti in cui si trova il nodo. Fidati di essa una volta sul tuo PC; il certificato del
  nodo viene riemesso automaticamente. Puoi anche usare un certificato tuo (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Client del gateway:** chiavi virtuali LiteLLM, create e ruotate nella pagina del gateway. Su `:4000` viaggiano in
  chiaro; in rete è preferibile `https://<nodo>:8443/gateway/v1`.
- **ComfyUI e MCP:** accesso della dashboard nel browser, oppure una chiave agente per istanza (`dgxk_…`) che raggiunge
  solo l’API batch e `/mcp`.
- **Segreti su disco:** i token Hugging Face e gli altri segreti sono cifrati con AES-GCM (`data/keys/secrets.key`).
- **Regole del nodo:** l’agente verifica ogni comando secondo le regole proprie del nodo in `policy.json` (cartelle
  consentite, immagini, se la dashboard può aggiornare l’agente). Le chiavi e i file del manager stesso sono sempre
  chiusi.
- **Backup:** cifrati con una chiave [age](https://age-encryption.org) la cui parte segreta non è conservata sul nodo
  (`dgx-cp backup-key new`).
- **Release:** i pacchetti sono firmati dal proprietario; il manager verifica la firma prima di un aggiornamento con un
  clic.

Leggi [SECURITY.md](SECURITY.md) prima di esporre un nodo su una rete che non controlli.

## Ciclo di vita di un modello

1. **Motore.** Un ambiente è un’immagine container per `engine:version`. Viene scaricata, compilata da `docker/` oppure
   copiata dal nodo 1 al nodo 2 quando solo il nodo 1 la possiede.
2. **Pesi.** I pesi di un modello sono locali (una cartella sul nodo), da Hugging Face (file o snapshot, con un token
   cifrato opzionale) o da un URL. L’agente li scarica nella cache dei pesi e verifica gli hash. I draft per la
   decodifica speculativa si scaricano allo stesso modo.
3. **Collocazione.** Lo scheduler sceglie un nodo che ha il motore e abbastanza memoria libera (la memoria del GB10 è
   unificata; CUDA ha bisogno di memoria *libera*, non *disponibile*, quindi l’agente prima toglie dalla page cache i
   file dei pesi che vi si trovano). Preferisce il nodo che ha già i pesi.
4. **Avvio.** L’agente verifica il comando secondo il `policy.json` del nodo, avvia il container con argomenti, mount e
   cache JIT generati (senza capability Linux aggiuntive, con `no-new-privileges`) e riporta lo stato. Il termine di
   avvio si allunga finché il motore sta ancora compilando kernel.
5. **Servizio.** Un modello pubblicato compare nel gateway con il suo nome pubblico. Le metriche vanno a Prometheus.
6. **Spostamento.** Se un nodo smette di inviare heartbeat per 30 secondi, i suoi modelli passano a `needs_relocation`
   e si spostano sull’altro nodo se ci stanno. Quando il nodo perso torna, i container rimasti vengono fermati.
7. **Politica termica.** Soglie per sensore: un avviso blocca nuovi avvii, una temperatura critica ferma i modelli non
   protetti. I modelli pubblicati nel gateway sono protetti per impostazione predefinita.

## Gestione

- **Installazione e aggiornamento:** `scripts/release.sh` crea un pacchetto offline; `install.sh` lo installa o lo
  aggiorna in `~/dgx` come servizi utente systemd. Un aggiornamento fallito viene annullato. Vedi
  [install.md](install.md).
- **Aggiornamenti con un clic:** una volta al giorno il manager chiede a GitHub se c’è una nuova release. Un admin
  aggiorna dalla pagina Nodes; se la nuova versione non parte o l’agente non si riconnette, vengono ripristinati
  versione, impostazioni e registro precedenti. Gli agenti degli altri nodi si aggiornano dalla stessa pagina e
  tornano indietro da soli.
- **Backup:** registro, chiavi, CA del cluster e database del gateway vengono salvati ogni notte in `data/backups/`
  (se ne tengono 14) e cifrati appena è impostata una chiave per i backup; `scripts/spark/restore.sh` li ripristina.
  Vedi [install.md](install.md#backups).
- **Kit offline:** `scripts/kit.py export|verify|import` copia un pacchetto, immagini dei motori, pesi e cache JIT già
  calde su un disco esterno e li ripristina su un nodo senza Internet.
- **Rete del nodo:** impostazioni Wi-Fi e IPv4 dalla pagina Nodes, applicate sotto un checkpoint di NetworkManager che
  torna indietro dopo 90 secondi se non confermate. Il link QSFP non viene mai modificato.
- **Osservabilità:** grafici di nodi e modelli, avvisi (il piano di controllo interroga Prometheus), registro delle
  richieste del gateway, log JSON con `trace_id` (`journalctl --user -u dgx-cp`).

## Struttura del repository

| Percorso | Contenuto |
|---|---|
| `cp/` | Piano di controllo (Python) |
| `agent/` | Agente di nodo (Go) |
| `ui/` | Dashboard (React + Vite) |
| `db/migrations/` | Schema del registro |
| `docker/` | Ricette delle immagini dei motori per GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, script di nodo in `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | Contratti REST e gRPC |
| `docs/` | Questa documentazione; `docs/design/` contiene i documenti di progetto originali e i mockup dell’interfaccia |
