<!-- translated from docs/architecture.md @ f3ef48f -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../architecture.md) fait foi.

# Architecture

AIPossum Manager exécute des LLM et d’autres serveurs de modèles sur une ou deux machines NVIDIA DGX Spark (GB10).
Cette page décrit le système tel qu’il est construit aujourd’hui. Les documents de conception d’origine
(spécification v0.3, ADR, plan par étapes) sont conservés dans [`design/`](../../design/) à titre historique.

## Composants

```mermaid
flowchart LR
  subgraph clients[Clients]
    B[Navigateur]
    A[Applications avec une clé de passerelle]
    M[Agents MCP]
  end
  subgraph n1[Nœud 1 : nœud de contrôle]
    CP[Plan de contrôle<br/>dgx-cp]
    AG1[Agent<br/>dgx-agent]
    GW[Passerelle<br/>LiteLLM :4000]
    PG[(Postgres de la passerelle)]
    PR[(Prometheus)]
    E1[Conteneurs de moteurs<br/>vLLM · llama.cpp · ComfyUI]
  end
  subgraph n2[Nœud 2 : optionnel]
    AG2[Agent<br/>dgx-agent]
    E2[Conteneurs de moteurs]
  end
  B -- HTTPS :8443 --> CP
  M -- HTTPS :8444 /mcp --> CP
  A -- :4000 ou :8443/gateway/v1 --> GW
  CP -- proxy /gateway/v1 --> GW
  GW --> PG
  GW --> E1
  GW -- lien QSFP --> E2
  AG1 -- gRPC mTLS :18443 --> CP
  AG2 -- gRPC mTLS via QSFP --> CP
  AG1 --> E1
  AG2 --> E2
  PR -- scrape --> E1
  PR -- scrape --> E2
  CP -- PromQL --> PR
```

| Composant | Ce que c’est | Où il tourne |
|---|---|---|
| **Plan de contrôle** (`cp/`, service `dgx-cp`) | Python 3.12, FastAPI, un seul processus. API REST `/api/v1`, le tableau de bord, le proxy `/gateway/v1`, le proxy ComfyUI/MCP, le serveur gRPC des agents, l’ordonnanceur et toutes les tâches de fond. | Nœud 1, systemd `--user` |
| **Registre** | SQLite (`data/registry.sqlite`), schéma dans `db/migrations/` (appliquées dans l’ordre, jamais modifiées). Nœuds, modèles, moteurs, poids, utilisateurs, clés, alertes, opérations, exécutions de benchmark. | Nœud 1 |
| **Agent** (`agent/`, service `dgx-agent`) | Binaire Go statique. Ouvre un unique flux gRPC mTLS sortant vers le plan de contrôle et n’a aucun port de contrôle entrant. Envoie la télémétrie, lance les conteneurs de moteurs via Docker, inventorie et télécharge les poids, applique les réglages réseau via NetworkManager, se met à jour lui-même. | Chaque nœud |
| **Passerelle** (`dgx-gateway`) | Conteneur LiteLLM, API compatible OpenAI sur `:4000/v1`. Clés virtuelles, routes avec repli, journal des requêtes. Modèles et clés vivent dans son propre Postgres (`dgx-gateway-db`), géré par le plan de contrôle : démarrer ou arrêter un modèle ne redémarre donc pas la passerelle. | Nœud 1 |
| **Prometheus** (`dgx-prometheus`) | Seul stockage de métriques (30 jours). Il trouve les cibles des moteurs par la découverte de services HTTP du plan de contrôle ; les règles d’alerte sont générées à partir du registre. | Nœud 1 |
| **Moteurs** | Un conteneur par modèle en cours d’exécution, à partir d’une image par `engine:version` (vLLM, llama.cpp, ComfyUI). Plusieurs versions d’un même moteur peuvent cohabiter. Ports 18000–18999. | N’importe quel nœud |
| **Tableau de bord** (`ui/`) | Application monopage React + Vite, servie par le plan de contrôle. Anglais/russe, thème clair/sombre. | Navigateur |
| **Services optionnels** | SearXNG pour la recherche web dans le chat de test (`127.0.0.1:18888`), un conteneur bac à sable Python pour les tests de code du benchmark (sans réseau). | Nœud 1 |

## Réseau et ports

Après une installation par défaut, tout écoute sur `127.0.0.1`. `install.sh --lan` ouvre le tableau de bord,
ComfyUI et la passerelle au réseau local.

| Port | Service | Par défaut | Avec `--lan` |
|---|---|---|---|
| 8080 | Tableau de bord et API en HTTP, `/gateway/v1` | 127.0.0.1 | inchangé |
| 8443 | Tableau de bord et API en HTTPS, `/gateway/v1` | 127.0.0.1 | 0.0.0.0 |
| 8444 | ComfyUI et MCP en HTTPS | 127.0.0.1 | 0.0.0.0 |
| 4000 | Passerelle (LiteLLM), HTTP | 127.0.0.1 | 0.0.0.0 |
| 18443 | Canal des agents, gRPC mTLS | 127.0.0.1 | inchangé |
| 15432, 9090, 9091 | Postgres de la passerelle, Prometheus, métriques du plan de contrôle | 127.0.0.1 | inchangé |
| 18000–18999 | Conteneurs de moteurs | 127.0.0.1 (nœud 1) ou adresse du lien (nœud 2) | inchangé |

Avec deux nœuds, le second Spark est relié par un câble QSFP direct (par exemple `10.10.10.1` ↔ `10.10.10.2`). Le plan
de contrôle écoute aussi sur son adresse de lien pour l’appairage (`8080`) et le canal des agents (`18443`). Les
moteurs du nœud 2 écoutent sur l’adresse de lien du nœud 2 ; la passerelle, Prometheus, le chat et le benchmark les
joignent par le lien. Rien de nouveau n’est ouvert sur le réseau local.

## Modèle de sécurité

- **Utilisateurs :** comptes locaux (argon2id) avec les rôles viewer, operator et admin. Le tableau de bord utilise un
  cookie de session HttpOnly ; les scripts utilisent des JWT de courte durée (`dgx-cp admin-token` sur le nœud). Les
  tentatives de connexion sont limitées.
- **Agents :** une AC de cluster dans le plan de contrôle (`data/pki/`) délivre à chaque agent un certificat (30 jours,
  renouvelé automatiquement à 80 %). L’appairage utilise un code à usage unique depuis la page Nodes (15 minutes) ; le
  code ne passe jamais sur le réseau, les deux côtés prouvent qu’ils le connaissent. Un nœud révoqué est refusé à chaque
  connexion. Un nœud resté éteint plus longtemps que la durée de son certificat est réappairé avec « Reconnect ».
- **HTTPS du tableau de bord :** une racine locale distincte (`data/pki/web-ca.pem`) restreinte par NameConstraints
  aux noms du nœud, à `localhost` et aux réseaux où se trouve le nœud. Faites-lui confiance une fois sur votre PC ; le
  certificat du nœud est réémis automatiquement. Vous pouvez aussi utiliser votre propre certificat
  (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- **Clients de la passerelle :** clés virtuelles LiteLLM, créées et renouvelées sur la page de la passerelle. Sur
  `:4000` elles circulent en clair ; sur un réseau, préférez `https://<nœud>:8443/gateway/v1`.
- **ComfyUI et MCP :** connexion du tableau de bord dans le navigateur, ou clé d’agent par instance (`dgxk_…`) qui
  n’atteint que l’API batch et `/mcp`.
- **Secrets au repos :** les jetons Hugging Face et autres secrets sont chiffrés en AES-GCM (`data/keys/secrets.key`).
- **Règles du nœud :** l’agent vérifie chaque commande selon les règles propres au nœud dans `policy.json` (dossiers
  autorisés, images, droit du tableau de bord de mettre l’agent à jour). Les clés et les fichiers du gestionnaire
  lui-même sont toujours fermés.
- **Sauvegardes :** chiffrées avec une clé [age](https://age-encryption.org) dont la partie secrète n’est pas gardée sur
  le nœud (`dgx-cp backup-key new`).
- **Versions :** les paquets sont signés par le propriétaire ; le gestionnaire vérifie la signature avant une mise à
  jour en un clic.

Lisez [SECURITY.md](SECURITY.md) avant d’exposer un nœud sur un réseau que vous ne contrôlez pas.

## Cycle de vie d’un modèle

1. **Moteur.** Un environnement est une image de conteneur pour `engine:version`. Elle est téléchargée, construite
   depuis `docker/` ou copiée du nœud 1 vers le nœud 2 quand seul le nœud 1 la possède.
2. **Poids.** Les poids d’un modèle sont locaux (un dossier sur le nœud), issus de Hugging Face (fichier ou snapshot,
   avec un jeton chiffré optionnel) ou d’une URL. L’agent les télécharge dans le cache de poids et vérifie les
   empreintes. Les drafts du décodage spéculatif sont téléchargés de la même manière.
3. **Placement.** L’ordonnanceur choisit un nœud qui possède le moteur et assez de mémoire libre (la mémoire du GB10
   est unifiée ; CUDA a besoin de mémoire *libre* et non *disponible*, l’agent retire donc d’abord du cache de pages
   les fichiers de poids mis en cache). Il privilégie le nœud qui a déjà les poids.
4. **Démarrage.** L’agent vérifie la commande selon le `policy.json` du nœud, lance le conteneur avec les arguments,
   montages et caches JIT générés (sans capacités Linux supplémentaires, avec `no-new-privileges`), puis signale son
   état. Le délai de démarrage est prolongé tant que le moteur compile encore des noyaux.
5. **Service.** Un modèle publié apparaît dans la passerelle sous son nom public. Les métriques vont à Prometheus.
6. **Déplacement.** Si un nœud cesse d’envoyer des battements de cœur pendant 30 secondes, ses modèles passent en
   `needs_relocation` et sont déplacés vers l’autre nœud s’ils y tiennent. Au retour du nœud perdu, ses conteneurs
   restants sont arrêtés.
7. **Politique thermique.** Seuils par capteur : un avertissement bloque les nouveaux démarrages, une température
   critique arrête les modèles non protégés. Les modèles publiés dans la passerelle sont protégés par défaut.

## Exploitation

- **Installation et mise à jour :** `scripts/release.sh` construit un paquet hors ligne ; `install.sh` l’installe ou
  le met à jour dans `~/dgx` en services utilisateur systemd. Une mise à jour ratée est annulée. Voir
  [install.md](install.md).
- **Mises à jour en un clic :** le gestionnaire interroge GitHub une fois par jour pour une nouvelle version. Un
  administrateur met à jour depuis la page Nodes ; si la nouvelle version ne démarre pas ou si l’agent ne se
  reconnecte pas, la version, les réglages et le registre précédents sont restaurés. Les agents des autres nœuds sont
  mis à jour depuis la même page et reviennent seuls en arrière.
- **Sauvegardes :** le registre, les clés, l’AC du cluster et la base de la passerelle sont sauvegardés chaque nuit
  dans `data/backups/` (14 conservées), chiffrés dès qu’une clé de sauvegarde est définie ; `scripts/spark/restore.sh`
  les restaure. Voir [install.md](install.md#backups).
- **Kit hors ligne :** `scripts/kit.py export|verify|import` copie un paquet, des images de moteurs, des poids et des
  caches JIT chauds sur un disque externe et les restaure sur un nœud sans Internet.
- **Réseau des nœuds :** réglages Wi-Fi et IPv4 depuis la page Nodes, appliqués sous un checkpoint NetworkManager qui
  revient en arrière après 90 secondes sans confirmation. Le lien QSFP n’est jamais modifié.
- **Observabilité :** graphiques des nœuds et des modèles, alertes (le plan de contrôle interroge Prometheus), journal
  des requêtes de la passerelle, journaux JSON avec `trace_id` (`journalctl --user -u dgx-cp`).

## Organisation du dépôt

| Chemin | Contenu |
|---|---|
| `cp/` | Plan de contrôle (Python) |
| `agent/` | Agent de nœud (Go) |
| `ui/` | Tableau de bord (React + Vite) |
| `db/migrations/` | Schéma du registre |
| `docker/` | Recettes d’images de moteurs pour GB10 |
| `scripts/` | `release.sh`, `install.sh`, `kit.py`, scripts de nœud dans `scripts/spark/` |
| `openapi.yaml`, `proto/agent.proto` | Contrats REST et gRPC |
| `docs/` | Cette documentation ; `docs/design/` contient les documents de conception d’origine et les maquettes de l’interface |
