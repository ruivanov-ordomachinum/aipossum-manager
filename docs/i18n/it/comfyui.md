<!-- translated from docs/comfyui.md @ 7a7a863 -->
> Traduzione dall’inglese. In caso di differenze vale il [testo inglese](../../comfyui.md).

# ComfyUI nel manager

ComfyUI funziona come motore gestito (`comfyui`): un container sul nodo che scegli, con una riserva di memoria, avviato
e fermato dalla pagina Models. La cartella dei modelli di ComfyUI si gestisce nella pagina Weights.

## Accesso

Il manager serve ComfyUI su una propria porta HTTPS (predefinita `8444` sull’indirizzo HTTPS della dashboard;
`DGX_COMFY_LISTEN=host:port` in `cp.local.env` la cambia, `off` la disattiva). Il certificato è quello della dashboard.

- Browser: `https://<host>:8444/<nome del modello>/`. Si accede come alla dashboard (operator e admin).
- Agenti e script: crea una chiave agente nella scheda del modello ComfyUI, poi invia `Authorization: Bearer dgxk_…`.
  - La chiave raggiunge solo l’API batch: `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` e `ws`, sotto `https://<host>:8444/<nome del modello>/api/…`.
  - Le pagine, le impostazioni e il Manager di ComfyUI non sono raggiungibili con una chiave.

## Server MCP per gli agenti

`https://<host>:8444/mcp` parla MCP su Streamable HTTP (risposte JSON, niente SSE) e usa la stessa chiave agente.

```sh
claude mcp add --transport http comfyui https://<host>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

I client Node.js devono fidarsi della radice della dashboard: `NODE_EXTRA_CA_CERTS=web-ca.pem`.

I workflow vengono da ComfyUI stesso:

1. Salva il workflow nell’interfaccia di ComfyUI.
2. Esegui lì lo stesso workflow una volta e lascialo terminare con successo.

Il suo grafo API di quell’esecuzione diventa un template. Il template viene fissato in `user/<user>/dgx-templates/`,
quindi sopravvive a un riavvio di ComfyUI. Un’esecuzione riuscita più recente nell’interfaccia lo sostituisce; i
template fissati con `pin_run` restano come sono.

Le esecuzioni vengono associate ai workflow salvati in base al grafo stesso, perché i template integrati di ComfyUI
condividono spesso lo stesso id di workflow. Funziona anche eseguire un template e poi salvarlo senza modifiche. Se hai
modificato molto un workflow senza salvarlo, salvalo ed eseguilo di nuovo, oppure usa `pin_run`.

I nodi che chiamano API a pagamento di comfy.org (OpenAI e altre) usano l’accesso comfy.org della sessione del browser,
quindi non funzionano nelle esecuzioni degli agenti.

| Strumento | Cosa fa |
|---|---|
| `list_workflows` | Elenca i workflow salvati e i template fissati. Quando `runnable` è false, `reason_text` dice perché (`not_run`, `run_failed`). `unsaved_runs` elenca i grafi eseguiti ma mai salvati. |
| `recent_runs` | Elenca le esecuzioni recenti dall’interfaccia e dagli agenti: stato, errore del nodo, quale workflow, file prodotti. |
| `describe_workflow` | Elenca gli input modificabili, con chiavi `<id del nodo>.<input>` o `<titolo del nodo>.<input>`, e i loro valori attuali. |
| `run_workflow` | Mette in coda esecuzioni. Accetta `params` o `batch` (un elenco di oggetti params), più `count`. Se mette in coda più di un’esecuzione, i seed sono casuali salvo `randomize_seed` false. |
| `get_results` | Restituisce lo stato di ogni esecuzione e i file prodotti come URL del proxy, da scaricare con la stessa chiave. `wait_s` attende la fine; `inline_images` restituisce fino a 8 immagini nella risposta. |
| `upload_image` | Carica un’immagine di input per `LoadImage`. |
| `queue_status` | Mostra la coda in corso e in attesa e la VRAM libera. |
| `pin_run` | Fissa un’esecuzione riuscita specifica come template con nome, anche l’esecuzione di un workflow non salvato. |

Ogni strumento accetta un `instance` opzionale (il nome del modello ComfyUI). Serve solo se gira più di un ComfyUI.
