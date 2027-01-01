<!-- translated from docs/install.md @ f3ef48f -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../install.md).

# Installare AIPossum Manager su DGX OS

Un solo comando, con o senza accesso a Internet. Due passi: creare un pacchetto dove c’è Internet, poi installarlo sul
nodo.

## 1. Il pacchetto (`scripts/release.sh`)

Su una macchina arm64 con Docker e Internet (va bene anche lo Spark stesso, dalla cartella dei sorgenti):

```bash
bash scripts/release.sh                                   # codice, agente, UI, wheel Python, immagini dei servizi
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # più le immagini dei motori, per un nodo senza alcuna rete (decine di GB)
bash scripts/release.sh --no-images                       # senza immagini: install.sh scarica da sé le stesse versioni
```

Per ogni release dopo la v0.4.0, GitHub crea anche un pacchetto senza immagini: Releases → Assets. Accanto ci sono un
checksum (`.sha256`) e la firma del proprietario (`.sha256.sig`). Su un nodo dove il manager è già in funzione,
verifica un pacchetto scaricato con `~/dgx/.venv/bin/dgx-cp verify-package <pacchetto>.tar`. Prima della prima
installazione, usa OpenSSH:

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

Il risultato è `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. Contiene:

| | |
|---|---|
| `agent/dgx-agent` | il binario statico dell’agente |
| `ui/dist` | la dashboard compilata |
| `wheels/` | il piano di controllo e tutte le sue dipendenze (cp312, aarch64), per `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | sorgenti del piano di controllo, migrazioni, script di supporto |
| `images/` + `manifest` | `docker save` delle immagini dei servizi: il gateway (LiteLLM), Postgres 16, Prometheus, la sandbox dei benchmark python:3.12-slim, SearXNG; con `--engine`, anche i motori |
| `install.sh`, `SHA256SUMS`, `VERSION` | installer, checksum, versione |

## 2. Installazione (`install.sh`)

Come utente normale del gruppo `docker` (non root):

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # solo controlli, non cambia nulla
bash install.sh             # installa in ~/dgx; rieseguito con lo stesso pacchetto o uno più nuovo, aggiorna
```

**Nuove versioni.** Una volta al giorno il manager chiede a GitHub il numero dell’ultima release e mostra agli admin la
barra «Version … is available». GitHub vede solo l’indirizzo della richiesta; nulla viene scaricato o installato da sé.
Per disattivare: Nodes → «Manager version», oppure `DGX_UPDATE_CHECK=0` in `cp.local.env`.

**Aggiornamento con un clic** (admin): Nodes → «Manager version» → «Update to …». Il manager scarica il pacchetto della
release, verifica la firma del proprietario e lo installa con lo stesso `install.sh`. La dashboard non è disponibile
per un paio di minuti; modelli e gateway continuano a funzionare. Se la nuova versione deve riavviare il gateway, lo
chiede prima. Se la nuova versione non si avvia, non è pronta o l’agente del nodo non si riconnette entro tre minuti,
tornano il programma, le impostazioni e il registro precedenti; lo stesso accade dopo un’interruzione di corrente a metà
installazione. Su un nodo senza Internet, usa «Update from a file…» con i tre file della pagina della release (`.tar`,
`.sha256`, `.sha256.sig`); se la release cambia la versione di Prometheus, carica prima la sua immagine. Il log
dell’installazione è `data/updates/install.log`. Il pulsante esiste solo nelle installazioni fatte da un pacchetto
(`install.sh`). Gli agenti degli altri nodi si aggiornano poi dalla stessa tabella Nodes.

Verifica un pacchetto scaricato con la sua firma (sezione 1): `SHA256SUMS` dentro l’archivio protegge dai danni, non
dalle sostituzioni.

Controlli: arm64, Docker senza sudo, il runtime nvidia, python3 ≥ 3.12 con venv, ≥ 10 GB di disco, porte libere (piano
di controllo 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, gateway 4000 e il suo database 15432, Prometheus
9090/9091), systemd `--user`, linger, i checksum del pacchetto. La cartella `--dir` deve essere nuova, vuota o
un’installazione precedente; l’installer non cambia nulla in una cartella che appartiene ad altro.

Poi: `docker load` delle immagini → codice in `~/dgx` → un venv dai wheel del pacchetto → `cp.env` → il Postgres del
gateway (`dgx-gateway-db`, 127.0.0.1:15432) e la chiave master (generata sul nodo, `data/gateway/*.env`, 0600) → il
primo admin (password in `~/dgx/admin.pw`, 0600) → le unità `dgx-cp` e `dgx-agent` (systemd `--user`) → abbinamento
dell’agente → `/readyz` e il nodo online. I segreti non vengono mai stampati. Se l’installazione si interrompe, esegui
di nuovo lo stesso comando: ogni passo verifica il proprio risultato e riprende da dove è fallito.

**Aggiornamento**: lo stesso `install.sh` da un pacchetto nuovo. I servizi si fermano, il registro viene copiato in
`data/backups/pre-upgrade-*.sqlite` (con il `cp.env` precedente accanto) e il codice viene sostituito. `data/`, le
chiavi, lo stato dell’agente, gli utenti, tutti gli indirizzi e le porte e l’immagine del gateway restano, quindi i
client del gateway non notano nulla. Modelli e gateway sono container; un aggiornamento non li riavvia. La password di
admin non serve.

Dalla 0.4.3 un aggiornamento dalla console è sicuro quanto il pulsante: la versione precedente viene prima messa da
parte, e se la nuova non si avvia, non è pronta o il suo agente non si riconnette, tornano il programma, le
impostazioni e il registro precedenti. Anche Ctrl+C li riporta indietro; una sessione SSH caduta non interrompe
l’aggiornamento.

**Chi ascolta dopo l’installazione** (l’installer stampa la stessa lista):

| Indirizzo | Cosa | Con `--lan` |
|---|---|---|
| `127.0.0.1:8080` | dashboard e API su HTTP, gateway tramite il piano di controllo su `/gateway/v1` | invariato |
| `127.0.0.1:8443` | dashboard su HTTPS, anche `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI e MCP su HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | gateway dei modelli (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | canale degli agenti, mTLS | invariato |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | database del gateway, Prometheus, metriche del piano di controllo, motori dei modelli | invariato |

Di default nulla è raggiungibile dalla rete. Da un PC, usa un tunnel: `ssh -L 8443:127.0.0.1:8443 <utente>@<nodo>` e
apri `https://localhost:8443`. Per aprire il nodo alla rete locale: `bash install.sh --lan` (richiudere con
`--no-lan`); uno alla volta: `--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`, `--gateway-host ADDR`. Su `:4000` le
chiavi dei client viaggiano in chiaro; in rete è più sicuro `https://<nodo>:8443/gateway/v1`. `--link-addr` apre in
più 8080 e 18443 sull’indirizzo del collegamento diretto.

**Le tue impostazioni del piano di controllo** vanno in `~/dgx/cp.local.env` (righe `KEY=value`, poi
`systemctl --user restart dgx-cp`). Prevalgono su `cp.env`, e gli aggiornamenti non toccano mai questo file; le righe
aggiunte in precedenza a `cp.env` vengono spostate lì automaticamente. Esempi: `DGX_LOG_FORMAT=text` per un log di
testo invece di JSON (`journalctl --user -u dgx-cp`); `DGX_TRUSTED_PROXIES=10.0.0.5` per l’indirizzo del tuo reverse
proxy, l’unica sorgente da cui il piano di controllo accetta `X-Forwarded-For` e `X-Forwarded-Proto`. Il proxy deve
passare l’`Host` originale, perché `Origin` viene confrontato con esso.

**Una volta, con sudo:** `sudo loginctl enable-linger $USER` (i servizi partono all’avvio senza login); se manca venv,
`sudo apt install python3-venv`; se Docker richiede sudo, `sudo usermod -aG docker $USER`. L’utente deve essere nel
gruppo docker **prima** che parta `user@UID` (il gestore systemd `--user`); altrimenti la tua shell può usare Docker ma
l’agente no («permission denied … docker.sock» installando un ambiente). install.sh lo verifica e chiede `sudo reboot`
(o `sudo systemctl restart user@$(id -u)`). Su un nodo isolato non si possono installare ambienti con sorgente pull
(per esempio `llama.cpp:cuda13` da ghcr.io); usa immagini dal pacchetto o dal kit (`docker images | grep dgx-kit`,
sorgente build).

**Opzioni:** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (senza gateway), `--no-prometheus`, `--node-name`,
`--suffix` (nomi delle unità e etichetta dei container dell’agente propri, per una seconda installazione accanto alla
prima), gli indirizzi sopra.

**Disinstallazione:** `bash install.sh --uninstall` ferma e rimuove tutto ciò che appartiene a questa installazione:
unità, il gateway, il suo database, Prometheus, il servizio di ricerca della chat e i container dei modelli
(`--keep-models` li mantiene). La cartella dei dati e i volumi Docker restano, e il loro elenco viene stampato alla
fine; rieseguire `install.sh` riparte da lì. `--uninstall --purge` elimina anche i dati (registro, chiavi, backup,
volumi) dopo una conferma (senza terminale, `--yes`). Pesi dei modelli e immagini Docker non vengono mai eliminati.

### Un’installazione di prova accanto a un sistema in funzione

Una seconda installazione sullo stesso Spark non disturba quella in funzione: propria cartella, porte, unità ed
etichette dei container dell’agente (`DGX_AGENT_SCOPE`). Gateway e Prometheus sono uno per nodo, quindi sono spenti:

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## Un secondo nodo (due Spark, collegamento QSFP diretto)

Fino a due Spark uniti da un cavo QSFP. Piano di controllo, gateway e Prometheus girano solo sul primo nodo; il secondo
esegue solo l’agente. L’agente del secondo nodo e i suoi motori lavorano sul collegamento diretto: il gRPC (mTLS) e
l’abbinamento dell’agente vanno all’indirizzo di collegamento del primo nodo, e i motori ascoltano sull’indirizzo di
collegamento del secondo (`DGX_AGENT_BIND`), dove li raggiungono gateway, Prometheus, chat e benchmark. Sulla rete
locale non si apre nulla di nuovo.

1. **Indirizzi del collegamento** (sudo, una volta; sopravvivono ai riavvii). L’interfaccia è la porta ConnectX con il
   cavo (`ip -br link`, per esempio `enp1s0f0np0`):

   ```
   # primo nodo
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # secondo nodo: lo stesso con 10.10.10.2/30
   ```
   Verifica con `ping -c 3 10.10.10.2` dal primo nodo.

2. **Il primo nodo accetta il secondo:** `bash install.sh --link-addr 10.10.10.1` (un aggiornamento conserva i dati).
   Il piano di controllo inizia ad ascoltare su `10.10.10.1:18443` (gRPC) e `10.10.10.1:8080` (l’API per
   l’abbinamento); gateway e modelli non vengono riavviati.

3. **Codice di abbinamento:** sulla dashboard del primo nodo → Nodes → «Add node», nome `spark-2`. Il codice è monouso
   e vale 15 minuti. Il codice stesso non attraversa mai la rete: entrambi i nodi lo usano per dimostrare chi sono,
   così nessuno sul collegamento può infilare una propria chiave o un proprio certificato. Per questo entrambe le parti
   devono essere 0.4.3 o più recenti.

4. **Il secondo nodo:** dal pacchetto (o con il binario dell’agente dal primo nodo, `--agent-bin`):
   `bash install.sh --join 10.10.10.1 --code <codice>`. L’indirizzo per i motori viene rilevato automaticamente
   (`ip route get`), altrimenti `--bind 10.10.10.2`. Se sul secondo nodo gira già un sistema autonomo, esegui prima lì
   `bash install.sh --uninstall`.

   Poi l’agente si aggiorna senza console: appena il primo nodo è aggiornato, la pagina Nodes mostra «Update to …» per
   il secondo. I modelli continuano a funzionare; se la nuova versione non si riconnette entro un minuto, l’agente torna
   da solo alla precedente.

5. **Immagini e pesi:** il secondo nodo ha bisogno dei propri. Le immagini dei motori si installano come al solito
   (Engines → installa sul nodo); le immagini compilate localmente vengono copiate automaticamente dal primo nodo. Pesi
   dei modelli locali: `rsync` allo stesso percorso; i pesi da Hugging Face li scarica l’agente.

## La dashboard sulla rete locale (HTTPS)

Una nuova installazione serve HTTPS solo su `127.0.0.1:8443`; per la rete locale usa `bash install.sh --lan` o
`--https 0.0.0.0:8443`. Un aggiornamento non cambia l’indirizzo e non attiva HTTPS da sé.

- HTTP su `127.0.0.1:8080` resta (tunnel, script, l’agente del nodo di controllo); HTTPS è lo stesso piano di
  controllo nello stesso processo.
- Il certificato del nodo `data/pki/web.pem` (foglia + radice, pubblico) con la chiave `data/pki/web.key` (0600) è
  firmato dalla radice locale della dashboard `data/pki/web-ca.pem` (chiave `web-ca.key`, 0600, non copiarla mai). Non
  è la CA del cluster. La radice è limitata da NameConstraints ai nomi di questo nodo, a localhost e alle reti in cui si
  trova il nodo, così nemmeno la sua chiave può falsificare il sito di qualcun altro. Le radici create prima della 0.4.3
  coprono anche tutti gli indirizzi privati e `.local`; restano come sono. Il SAN della foglia contiene l’hostname,
  hostname.local, localhost e gli indirizzi IPv4 delle interfacce fisiche; aggiungi nomi con `DGX_CP_TLS_NAMES=a,b` in
  `cp.local.env`. La foglia viene riemessa quando il piano di controllo si avvia a meno di 30 giorni dalla scadenza o
  vede un nuovo indirizzo (DHCP Wi-Fi, il collegamento QSFP). Finché il nodo resta nelle stesse reti, sul PC non serve
  fare nulla: la fiducia nella radice (10 anni) resta.
- Trasferito in un’altra rete, o vuoi restringere una radice più vecchia: elimina `data/pki/web-ca.key` e
  `data/pki/web-ca.pem`, esegui `systemctl --user restart dgx-cp` e importa il nuovo `web-ca.pem` sul PC. Il log indica
  gli indirizzi che la radice attuale non copre.
- **Il tuo certificato.** In `cp.local.env` imposta `DGX_CP_TLS_CERT=/path/fullchain.pem` e
  `DGX_CP_TLS_KEY=/path/key.pem` (senza passphrase, leggibili dall’utente dell’installazione), poi
  `systemctl --user restart dgx-cp`. Dashboard e ComfyUI lo usano, e non viene creata alcuna radice locale. Riavvia di
  nuovo dopo ogni rinnovo. Se i file non si possono leggere, HTTPS resta spento e il log spiega perché;
  `http://127.0.0.1:8080` continua a funzionare tramite un tunnel.
- Fiducia su un PC Windows, per la radice, una volta (non servono diritti di amministratore; Chrome ed Edge la usano,
  Firefox ha un proprio elenco):
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Confronta l’impronta durante l’importazione con `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`
  sul nodo.
- Su HTTPS il cookie di sessione è sempre `Secure`. Un indirizzo aggiuntivo non disponibile (cavo del collegamento,
  cambio DHCP) non impedisce l’avvio del piano di controllo; viene saltato con un avviso nel log.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## Rete del nodo dalla dashboard (Wi-Fi, IPv4)

Nodes → «Network» (solo admin, nodo online): interfacce Ethernet e Wi-Fi, connessione a una Wi-Fi (ricerca reti, SSID,
password), IPv4 tramite DHCP o indirizzo statico, gateway e DNS. Funziona tramite NetworkManager sul nodo.

- Facoltativo. Una regola polkit dà all’agente il diritto di cambiare la rete, una volta per nodo (serve sudo):
  `bash ~/dgx/scripts/network-admin.sh on` (usa la tua cartella di installazione, per esempio `~/dgx`) (`off` la
  rimuove, `status` la verifica). Senza di essa la pagina è in sola lettura. Sono consentite quattro azioni di
  NetworkManager (`network-admin.sh rule` mostra la regola). Prima della 0.4.2 erano consentite tutte le azioni;
  esegui di nuovo `on` per restringere una regola vecchia.
- Ogni modifica avviene sotto un checkpoint di NetworkManager: se non premi «Keep» entro 90 secondi, il nodo ripristina
  da solo le impostazioni precedenti. Un indirizzo o una password sbagliati non isolano il nodo per sempre.
- Il collegamento QSFP diretto (`dgx-link`) non viene mai cambiato. L’interfaccia con cui l’agente raggiunge il piano di
  controllo, o con cui è connesso il tuo browser, cambia solo con una casella spuntata esplicitamente.
- La password Wi-Fi arriva al nodo attraverso la memoria del piano di controllo e non viene mai scritta nel registro,
  nei log o negli argomenti dei processi; sul nodo è conservata solo nel profilo NetworkManager (0600).
- A un evento: collega lo Spark alla Wi-Fi del luogo con «Network» → «Wi-Fi network…» → scegli la rete → password →
  «Connect», poi «Keep» quando la dashboard si apre al nuovo indirizzo. Una rete a cui il nodo si è già collegato
  (esiste un profilo NetworkManager) non chiede password: si usa quella salvata; una nuova password la sostituisce nello
  stesso profilo, senza duplicati.

## Offline (isolato)

Un pacchetto creato con `--engine …` contiene tutto: wheel Python, il binario dell’agente, la UI, immagini dei servizi e
dei motori. I pesi dei modelli sono `source_kind=local` (una cartella sul nodo) o scaricati in anticipo nella pagina
Weights. I dataset dei benchmark di qualità vengono messi in cache in `data/bench/datasets` alla prima esecuzione su un
nodo con Internet; puoi portare quella cartella su un nodo offline insieme al pacchetto.

### Un kit per un evento: pacchetto + modelli pronti (`scripts/kit.py`)

A casa, su un nodo con modelli funzionanti (un disco esterno da ~150 GB):

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

Il kit contiene `manifest.json` (definizioni dei modelli con draft e impostazioni di decodifica speculativa, ambienti
dei motori, nomi nel gateway), `files/` (pesi, tutti gli shard GGUF, draft, mount, cache JIT di vLLM già calde; senza
di esse il primo avvio passa circa 20 minuti a compilare), un pacchetto `release.sh` con le immagini dei motori dei
modelli e `kit.py`. I pesi da Hugging Face e da URL diventano locali, quindi offline non si scarica nulla. Esportare di
nuovo copia solo ciò che è cambiato.

Su un nodo pulito senza Internet:

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import verifica le dimensioni (`kit.py verify`) e scrive solo nelle cartelle dei modelli (`mount_allowed_roots`) e
nelle cache JIT; un percorso fuori da esse nel manifest ferma l’importazione prima del primo file. I file vanno negli
stessi percorsi (per un altro utente, la cartella home in percorsi e impostazioni viene sostituita con la sua).
L’importazione registra gli ambienti dalle immagini caricate (senza pull), crea i modelli (vLLM con
`HF_HUB_OFFLINE=1`), li pubblica nel gateway con i nomi precedenti, li avvia uno alla volta e crea una chiave del
gateway in `~/dgx/client.key` (0600) per la tua app client. L’indirizzo del gateway è l’IP del nodo sulla rete
dell’evento, porta 4000 (installa con `--lan`: senza, il gateway ascolta solo su 127.0.0.1).

**Un nodo del cluster diventa autonomo (a mano, finché non c’è una modalità nella dashboard).** I pesi sono già sul
nodo, quindi non serve copiare nulla: sul primo nodo esegui
`kit.py export --out ~/kit-spark2 --models <i modelli del nodo> --manifest-only`, copia la cartella sul nodo
(`scp -r`), lì esegui `bash install.sh --uninstall` (l’agente del cluster), un’installazione completa dal pacchetto
(`install.sh`) e `kit.py import --kit ~/kit-spark2 --start`. I file già presenti sul nodo con la dimensione giusta non
vengono copiati. Per tornare nel cluster: `install.sh --uninstall`, poi `install.sh --join 10.10.10.1 --code <codice>`.

<a id="backups"></a>

## Backup

Ogni notte il piano di controllo scrive `data/backups/dgx-backup-<ora>.tar.gz` (se ne tengono 14): il registro, le
chiavi, la CA del cluster, i segreti del gateway e il suo database. Chi ha un file del genere ha le chiavi, quindi
cifra i backup prima di copiarli altrove:

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # stampa la chiave segreta una sola volta: mettila nel tuo password manager
.venv/bin/dgx-cp backup-key show     # la cifratura è attiva, e con quale chiave pubblica
```

Da quel momento i backup sono `….tar.gz.age`, e quelli già fatti vengono cifrati subito. La chiave segreta non è
conservata sul nodo, e senza di essa i backup non si aprono. Se hai già una chiave [age](https://age-encryption.org),
usa `backup-key set age1…`; `backup-key off` disattiva la cifratura per i nuovi backup. Le copie fatte prima degli
aggiornamenti (`pre-upgrade-*.sqlite`) restano sul nodo non cifrate: servono al ripristino della versione precedente.

Ripristino (lo stato attuale viene messo da parte, non eliminato):

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # elenco
bash scripts/spark/restore.sh --check --key key.txt data/backups/<file>.age       # solo verifica
bash scripts/spark/restore.sh --key key.txt data/backups/<file>.age               # senza --key chiede la chiave
```

## Cosa consente l’agente (`policy.json`)

L’agente verifica da sé i comandi del piano di controllo. Senza impostazioni monta, scarica ed elimina solo nella
cartella home dell’utente dell’installazione, `/mnt`, `/media`, `/srv` e `/data`. La cartella del manager stesso e i
file nascosti della cartella home (`.ssh`, `.config`; `.cache` è consentita) sono sempre chiusi, anche tramite
collegamenti simbolici.

Se i tuoi pesi stanno altrove, o vuoi regole più strette, crea `policy.json` nella cartella di stato dell’agente su quel
nodo (`~/dgx/agent-state/policy.json`). Vale dal comando successivo, e la dashboard non può modificarlo:

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` sostituisce l’elenco di cartelle predefinito.
- `images` limita quali immagini possono girare: un prefisso che termina con `/`, o un nome completo senza tag. Vuoto
  significa qualsiasi.
- `agent_update: false` vieta di aggiornare questo agente dalla dashboard.
- `relaxed_containers: true` avvia i motori come prima della 0.4.3. Di default girano senza i privilegi aggiuntivi di
  Docker (`--cap-drop ALL`, `no-new-privileges`) e con una propria memoria condivisa invece di quella dell’host. Usalo
  solo se un’immagine di motore non funziona così.

Un errore di battitura nel file fa sì che l’agente rifiuti i comandi e indichi l’errore, invece di aprire il nodo.

## Podman

Podman rootless con GPU su DGX OS non è stato provato su hardware; è candidato per una release successiva. Per ora si
usa Docker.
