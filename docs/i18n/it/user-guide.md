<!-- translated from docs/user-guide.md @ 7a7a863 -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../user-guide.md).

# Guida alla dashboard

La dashboard si apre su `https://<nodo>:8443` (o `https://localhost:8443` tramite un tunnel). Accedi con l’account
creato dall’installer (`admin`, password in `~/dgx/admin.pw`) e cambia la password. La lingua (inglese o russo) e il
tema (chiaro, scuro o di sistema) si scelgono nella barra in alto e vengono salvati per ogni utente. L’interfaccia
esiste in inglese e in russo; i nomi di pagine e pulsanti sono riportati qui come appaiono nell’interfaccia inglese.

**Ruoli.** I *viewer* vedono tutto tranne i segreti. Gli *operator* in più avviano e fermano i modelli, usano la chat e
lanciano i benchmark. Gli *admin* in più gestiscono nodi, motori, chiavi del gateway, utenti, rete dei nodi e aggiornamenti.

## Overview

Lo stato di tutto il cluster a colpo d’occhio: salute, memoria, temperatura e carico di ogni nodo, modelli attivi e il
grafico **Cluster load** con una linea per nodo (GPU, CPU, memoria, temperatura) o per modello (token al secondo). Una
linea grigia tratteggiata mostra il totale del cluster.

## Models

Ogni modello è una scheda con stato, nodo, motore, budget di memoria e grafici (throughput, latenza, tempo al primo
token, hit della cache, accettazione speculativa).

- **Crea** un modello: scegli un ambiente del motore, i pesi (cartella locale, file o snapshot di Hugging Face, oppure
  un URL), il budget di memoria, gli argomenti del motore e le impostazioni di campionamento predefinite. Per la
  decodifica speculativa aggiungi un modello draft (locale o da Hugging Face); metodi come DFlash e DSpark vengono
  riconosciuti dal draft.
- La checklist di prontezza mostra cosa manca ancora: pesi, ambiente, memoria. Prima di un avvio il manager verifica
  che il modello entri nella memoria libera del nodo.
- **Start**, **Stop**, **Restart**. I parametri si cambiano a modello fermo.
- **Publish** rende il modello visibile ai client del gateway con il suo nome pubblico. I modelli pubblicati sono
  protetti per impostazione predefinita dagli arresti termici. Rinominare un modello pubblicato riavvia il gateway per
  qualche secondo.
- **Replicas** eseguono lo stesso modello sul secondo nodo; il gateway distribuisce le richieste tra loro.
- Se un nodo si perde, i suoi modelli si spostano sull’altro nodo se ci stanno.
- **Open in chat** su una scheda apre la chat di prova con quel modello.

## Chat

Una chat di prova per operator e admin: parla con un modello direttamente o tramite il gateway, scegli la modalità di
ragionamento per i modelli che pensano, guarda l’uso del contesto, riprova, copia ed esporta la conversazione in
Markdown. La ricerca web opzionale (🌐) usa il tuo SearXNG sul nodo e richiede un modello con chiamata di strumenti.

## Requests

Il registro delle richieste del gateway (modello, chiave, stato, token, latenza), più due sezioni per gli admin:

- **Gateway keys:** creare chiavi per le app client, limitarle a certi modelli, ruotarle (la vecchia chiave funziona
  ancora per un’ora) e revocarle.
- **Gateway routes:** un nome pubblico per più modelli, con pesi o un ordine di fallback.

## Benchmark

Velocità (codice, prosa, contesto lungo, una curva di carico con 1/2/4/8 client), ago nel pagliaio, test di codice in
una sandbox senza rete e set di qualità (GSM8K, MMLU-Pro, IFEval). I risultati restano nello storico per il confronto.
Un modello protetto che serve client viene provato con delicatezza: niente test pesanti, prima un periodo tranquillo,
e l’esecuzione si ferma se arriva traffico dai client.

## Weights

La libreria dei pesi di ogni nodo: cosa c’è sul disco, quali modelli lo usano e quanto spazio occupa. Scarica i pesi
in anticipo da Hugging Face o da un URL ed elimina quelli che nessun modello usa. I token Hugging Face sono salvati
cifrati. Qui si gestisce anche la cartella dei modelli di ComfyUI.

## Engines

Gli ambienti dei motori (immagini container `engine:version`) e dove sono installati: installare su un nodo, vedere la
memoria per ambiente e disinstallare quelli che nessun modello usa. Le immagini compilate localmente su un nodo vengono
copiate automaticamente sull’altro.

## Nodes

- **Add node** fornisce un codice di abbinamento monouso per il secondo Spark (vedi [install.md](../../install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** riabbina un nodo rimasto spento più a lungo della validità del suo certificato, mantenendone l’identità.
- **Network** cambia le impostazioni Wi-Fi e IPv4 con ripristino automatico (vedi [install.md](../../install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** mostra la versione installata, cerca nuove release e aggiorna manager e agenti con un clic, con
  ripristino automatico.

## Alerts

Gli avvisi aperti e il loro storico (temperatura, memoria, disco, nodo perso), e le **Thresholds** che li fanno
scattare. Una temperatura di avviso blocca nuovi avvii; una critica ferma i modelli non protetti.

## Users

Gli admin creano utenti, assegnano ruoli, reimpostano password e disattivano account. L’ultimo admin attivo non può
essere disattivato.

## ComfyUI

ComfyUI gira come modello del motore `comfyui` e ha una sua pagina su `https://<nodo>:8444/<nome del modello>/`. Gli
agenti lo controllano tramite il server MCP. Vedi [comfyui.md](comfyui.md).
