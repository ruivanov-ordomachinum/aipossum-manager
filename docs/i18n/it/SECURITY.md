<!-- translated from public/SECURITY.md @ f3ef48f -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../../SECURITY.md).

# Sicurezza

## Segnalare una vulnerabilità

Segnala le vulnerabilità in privato con il pulsante «Report a vulnerability» di GitHub (scheda Security di questo
repository). Non aprire una issue pubblica per esse.

## Note sul deployment

- **Operatori e admin controllano di fatto il nodo.** Scelgono immagini dei container, comandi e mount, e l’utente
  dell’agente è nel gruppo `docker`, il che equivale a root. Dai questi ruoli solo a persone a cui daresti una shell.
- L’agente verifica i comandi del piano di controllo secondo le regole proprie del nodo: cartelle, immagini e se la
  dashboard può aggiornare l’agente (`policy.json`, vedi [install.md](install.md)). Chiavi e cartelle di sistema sono
  sempre chiuse. I motori girano senza capability Linux aggiuntive e con `no-new-privileges`, ma sulla rete dell’host,
  quindi possono raggiungere i servizi su 127.0.0.1. Questo limita i danni di un piano di controllo rubato; non è una
  sandbox. Di default il piano di controllo può anche sostituire l’agente: imposta `"agent_update": false` se non vuoi
  affidargli questo.
- Di default tutto ascolta solo su 127.0.0.1. `install.sh --lan` apre tre porte verso la rete: `:8443` (dashboard,
  HTTPS), `:8444` (ComfyUI e il suo server MCP, HTTPS) e `:4000` (gateway dei modelli, HTTP semplice, quindi le chiavi
  dei client sono leggibili in rete). In rete è meglio lo stesso gateway su `https://<nodo>:8443/gateway/v1`.
  L’installer stampa alla fine ogni indirizzo in ascolto. Il manager è pensato per una LAN fidata: non esporre queste
  porte a Internet.
- Con un secondo nodo (`--link-addr`), il piano di controllo ascolta anche sull’indirizzo del collegamento diretto:
  `:18443` (mTLS) e `:8080` (HTTP, per l’abbinamento). Il codice di abbinamento non viene mai inviato: entrambe le parti
  dimostrano di conoscerlo, e l’agente rifiuta una risposta alterata. Anche le immagini dei motori compilate localmente
  vengono copiate su questa porta HTTP senza firma, quindi usa un cavo diretto, non una rete condivisa.
- Dietro un tuo reverse proxy, imposta `DGX_TRUSTED_PROXIES` in `cp.local.env`. Altrimenti gli indirizzi dei client
  inoltrati vengono ignorati.
- I segreti vengono generati sul nodo e non lo lasciano mai: `~/dgx/admin.pw`, `data/gateway/*.env` (chiave master del
  gateway, password del database), `data/keys/secrets.key` (cifra i token HF), `data/pki/*.key`. Tutti sono 0600.
  Tienili fuori dal controllo di versione. I backup notturni in `data/backups` contengono queste chiavi. Esegui
  `dgx-cp backup-key new` per cifrarli con una chiave che non è conservata sul nodo; fino ad allora non sono cifrati,
  quindi proteggi ogni copia.
- Cambia la password iniziale di admin dopo il primo accesso. Aggiornamenti e script del nodo non ne hanno bisogno.
- Un token di download salvato viene inviato solo ai suoi host (Hugging Face di default) e solo su HTTPS.
- HTTPS usa una radice locale `data/pki/web-ca.pem`. I suoi NameConstraints consentono solo i nomi del nodo, `localhost`
  e le reti in cui si trova il nodo (radici create prima della 0.4.3: tutti gli indirizzi privati e `.local`). Fidati di
  quella radice sul tuo PC invece di disattivare il controllo dei certificati, oppure usa un certificato tuo
  (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- Gli agenti si connettono al piano di controllo via mTLS con certificati della sua CA di cluster, quindi un nodo può
  essere revocato dalla dashboard.
- Il codice scritto dai modelli durante i benchmark gira in una sandbox Docker senza rete, con limiti di CPU e tempo.
- Una volta al giorno il manager chiede a `api.github.com` il numero dell’ultima release, per avvisare un admin di una
  nuova versione. La richiesta non porta dati sull’installazione, e nulla viene scaricato o installato. Si disattiva
  nella pagina Nodes o con `DGX_UPDATE_CHECK=0` in `cp.local.env`.
- Un aggiornamento parte solo quando un admin preme il pulsante. Il manager installa un pacchetto solo se il suo
  checksum è firmato con la chiave delle release integrata nella versione in esecuzione (`cp/dgx_cp/relsig.py`) e la
  sua versione è più recente. Quella chiave non è conservata su GitHub, quindi il solo accesso al repository non basta
  per distribuire un aggiornamento.
- Analisi di dipendenze e immagini: `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) e
  `scripts/spark/vulncheck.sh` (trivy sul nodo).
