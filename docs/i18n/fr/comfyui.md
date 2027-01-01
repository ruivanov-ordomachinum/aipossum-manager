<!-- translated from docs/comfyui.md @ 7a7a863 -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../comfyui.md) fait foi.

# ComfyUI dans le gestionnaire

ComfyUI fonctionne comme un moteur géré (`comfyui`) : un conteneur sur le nœud de votre choix, avec une réservation de
mémoire, démarré et arrêté depuis la page Models. Le dossier des modèles de ComfyUI se gère sur la page Weights.

## Accès

Le gestionnaire sert ComfyUI sur son propre port HTTPS (par défaut `8444` sur l’adresse HTTPS du tableau de bord ;
`DGX_COMFY_LISTEN=host:port` dans `cp.local.env` le change, `off` le désactive). Le certificat est celui du tableau de bord.

- Navigateur : `https://<hôte>:8444/<nom du modèle>/`. La connexion est la même que pour le tableau de bord
  (operators et admins).
- Agents et scripts : créez une clé d’agent sur la carte du modèle ComfyUI, puis envoyez `Authorization: Bearer dgxk_…`.
  - La clé n’atteint que l’API batch : `prompt`, `queue`, `history`, `view`, `upload/image`, `object_info`,
    `interrupt`, `free` et `ws`, sous `https://<hôte>:8444/<nom du modèle>/api/…`.
  - Les pages, les réglages et le Manager de ComfyUI ne sont pas accessibles avec une clé.

## Serveur MCP pour les agents

`https://<hôte>:8444/mcp` parle MCP en Streamable HTTP (réponses JSON, sans SSE) et utilise la même clé d’agent.

```sh
claude mcp add --transport http comfyui https://<hôte>:8444/mcp --header "Authorization: Bearer $COMFY_KEY"
```

Les clients Node.js doivent faire confiance à la racine du tableau de bord : `NODE_EXTRA_CA_CERTS=web-ca.pem`.

Les workflows viennent de ComfyUI lui-même :

1. Enregistrez le workflow dans l’interface de ComfyUI.
2. Exécutez ce même workflow une fois dans l’interface et laissez-le se terminer avec succès.

Son graphe d’API issu de cette exécution devient un modèle (template). Le template est épinglé dans
`user/<user>/dgx-templates/` et survit donc à un redémarrage de ComfyUI. Une exécution réussie plus récente dans
l’interface le remplace ; les templates épinglés avec `pin_run` restent tels quels.

Les exécutions sont rattachées aux workflows enregistrés d’après le graphe lui-même, car les templates intégrés de
ComfyUI partagent souvent le même identifiant de workflow. Exécuter un template puis l’enregistrer sans le modifier
fonctionne aussi. Si vous avez beaucoup modifié un workflow sans l’enregistrer, enregistrez-le et exécutez-le de
nouveau, ou utilisez `pin_run`.

Les nœuds qui appellent des API payantes de comfy.org (OpenAI et autres) utilisent la connexion comfy.org de la
session du navigateur ; ils ne fonctionnent donc pas dans les exécutions lancées par des agents.

| Outil | Ce qu’il fait |
|---|---|
| `list_workflows` | Liste les workflows enregistrés et les templates épinglés. Quand `runnable` vaut false, `reason_text` en donne la raison (`not_run`, `run_failed`). `unsaved_runs` liste les graphes exécutés mais jamais enregistrés. |
| `recent_runs` | Liste les exécutions récentes depuis l’interface et depuis les agents : état, erreur de nœud, workflow concerné, fichiers produits. |
| `describe_workflow` | Liste les entrées modifiables, sous la forme `<id du nœud>.<entrée>` ou `<titre du nœud>.<entrée>`, avec leurs valeurs actuelles. |
| `run_workflow` | Met des exécutions en file. Accepte `params` ou `batch` (une liste d’objets params), plus `count`. Quand plus d’une exécution est mise en file, les seeds sont tirées au hasard sauf si `randomize_seed` vaut false. |
| `get_results` | Renvoie l’état de chaque exécution et ses fichiers produits sous forme d’URL de proxy, à récupérer avec la même clé. `wait_s` attend la fin des exécutions ; `inline_images` renvoie jusqu’à 8 images dans la réponse. |
| `upload_image` | Envoie une image d’entrée pour `LoadImage`. |
| `queue_status` | Affiche la file en cours et en attente et la VRAM libre. |
| `pin_run` | Épingle une exécution réussie précise comme template nommé, y compris l’exécution d’un workflow non enregistré. |

Chaque outil accepte un `instance` optionnel (le nom du modèle ComfyUI). Il n’est utile que si plusieurs ComfyUI tournent.
