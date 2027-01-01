<!-- translated from public/README.md @ f1cd1c3 -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../../README.md) fait foi.

# AIPossum Manager pour NVIDIA DGX Spark

Un plan de contrôle auto-hébergé pour exécuter des LLM et ComfyUI sur une ou deux machines NVIDIA DGX Spark (GB10).
Vous obtenez un tableau de bord web, la gestion du cycle de vie des modèles, des moteurs vLLM et llama.cpp isolés dans
des conteneurs et une passerelle LiteLLM compatible OpenAI avec clés d’API. Télémétrie, alertes et suite de
benchmarks sont incluses.

> Projet communautaire indépendant. Non affilié à NVIDIA, ni approuvé ni soutenu par NVIDIA. « NVIDIA » et
> « DGX Spark » sont des marques de NVIDIA Corporation.

**[Essayer la démo](https://ruivanov-ordomachinum.github.io/aipossum-manager/)** : le vrai tableau de bord dans votre navigateur, avec des données inventées de deux Spark. Rien à installer.

## Fonctionnalités

- **Tableau de bord (10 langues, clair/sombre) :** nœuds, graphiques GPU/CPU/mémoire/température, débit par modèle, alertes.
- **Modèles :** à partir de poids locaux ou de Hugging Face. Démarrage, arrêt, redémarrage, contrôles de santé,
  vérification de la mémoire avant le démarrage, déplacement automatique en cas de perte d’un nœud, répliques sur deux
  nœuds, modèles protégés.
- **Moteurs :** vLLM et llama.cpp en images de conteneur construites pour GB10 (`docker/`), plus le décodage spéculatif
  (drafts DFlash/DSpark/EAGLE). Le script `scripts/spark/vllm-update.py` ajoute une nouvelle version ou une nightly de vLLM en une commande.
- **ComfyUI :** génération d’images et de vidéos à côté de vos LLM, derrière la même connexion, avec un serveur MCP pour les agents IA. [Plus de détails ci-dessous](#comfyui).
- **Bibliothèque de poids :** inventaire, téléchargement et suppression des poids par nœud ; les jetons Hugging Face
  sont stockés chiffrés.
- **Passerelle :** LiteLLM sur `:4000/v1` avec son propre Postgres, clés virtuelles (création, rotation, restrictions),
  routes avec repli et journal des requêtes.
- **Chat et benchmark :** chat de test (direct ou via la passerelle, recherche web optionnelle via votre propre
  SearXNG), benchmarks de vitesse, « aiguille dans une botte de foin », tests de code dans un bac à sable, GSM8K,
  MMLU-Pro et IFEval.
- **Exploitation :** politique thermique, sauvegardes nocturnes (chiffrées si vous le souhaitez), kit hors ligne pour
  les installations sans réseau (`scripts/kit.py`), mise à jour du gestionnaire et des agents depuis des versions
  signées, par le tableau de bord ou la console (une version défaillante est annulée), réglages réseau des nœuds
  (Wi-Fi/IPv4 avec retour arrière automatique), HTTPS sur le réseau local avec une AC locale restreinte par noms.

## ComfyUI

La génération d’images et de vidéos fonctionne sous le même gestionnaire que vos LLM :

- **Se démarre et s’arrête comme un modèle**, sur le nœud de votre choix. Vous indiquez la mémoire à lui réserver, et le
  gestionnaire la compte avec celle des LLM avant chaque démarrage.
- **S’ouvre derrière la connexion au tableau de bord** à l’adresse `https://<nœud>:8444/<nom du modèle>/`, pour les opérateurs et
  les administrateurs.
- **Les fichiers de modèles** sont sur la page Weights : classés par catégorie, téléchargés depuis Hugging Face, Civitai ou un
  lien. La page indique aussi les modèles qui manquent à vos workflows enregistrés.
- **Les agents IA** utilisent le serveur MCP intégré à `https://<nœud>:8444/mcp` : ils lancent vos workflows enregistrés avec de
  nouveaux prompts et réglages, mettent des séries en file et récupèrent les résultats. Une clé d’agent ne donne accès qu’à la
  génération, pas aux pages de ComfyUI.

Pour l’installer, lancez `bash scripts/spark/build-comfyui.sh` sur le nœud (environ 10 minutes) et ajoutez l’image sur la page Engines.
Définissez ensuite le dossier des modèles sur la page Weights et créez un modèle avec le moteur `comfyui`. ComfyUI-Manager n’est
pas inclus : les nœuds personnalisés demandent votre propre image. Détails : [comfyui.md](comfyui.md).

## Prérequis

- NVIDIA DGX Spark ou un autre système GB10 sous DGX OS (Ubuntu 24.04, arm64), avec pilote NVIDIA et Docker.
  `nvidia-smi` doit fonctionner.
- Python ≥ 3.12 avec venv, services utilisateur systemd (`loginctl enable-linger`), ≥ 10 Go d’espace libre plus la
  place pour les modèles et les images de moteurs.
- Jusqu’à deux nœuds ; un second Spark se connecte par un lien QSFP direct.

## Démarrage rapide

Sur une machine arm64 avec Docker et un accès à Internet (le Spark lui-même convient) :

```bash
bash scripts/release.sh             # construit dist/dgx-spark-manager-<version>-<commit>-arm64.tar
tar -xf dist/dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check             # vérifications seulement, ne modifie rien
bash install.sh                     # installe dans ~/dgx en services systemd --user, accessible depuis cette machine seulement
bash install.sh --lan               # idem, ouvert au réseau local : tableau de bord :8443, ComfyUI :8444, passerelle :4000
```

Les versions postérieures à v0.4.0 proposent aussi, dans Assets, un paquet prêt à l’emploi sans images, pour les
nœuds ayant accès à Internet.

Le premier mot de passe administrateur est dans `~/dgx/admin.pw` (0600). Le tableau de bord est servi sur
`https://localhost:8443` et la passerelle sur `http://localhost:4000/v1` ; avec `--lan`, remplacez `localhost` par
l’adresse du nœud. Sans cette option, passez par un tunnel : `ssh -L 8443:127.0.0.1:8443 <user>@<nœud>`. La mise à jour se fait avec le même script ; une mise à jour ratée est annulée. Vos propres réglages vont dans `~/dgx/cp.local.env`.

Les images de moteurs ne sont pas publiées. Construisez-les sur le nœud, depuis `docker/` ou avec
`vllm-update.py`, `build-llamacpp.sh` et `build-comfyui.sh` de `scripts/spark/`, puis ajoutez-les sur la page Engines.

Le guide complet est dans [install.md](install.md) : mises à jour, second nœud, confiance
HTTPS sous Windows et installation sans réseau.

Les noms internes (services `dgx-cp` et `dgx-agent`, `~/dgx`, images `dgx-kit/*`) sont antérieurs au nom AIPossum et
sont conservés pour la compatibilité avec les installations existantes.

## Organisation du dépôt

| Chemin | Contenu |
|---|---|
| `cp/` | Plan de contrôle (Python, FastAPI) : API REST, ordonnanceur, gestion de la passerelle |
| `agent/` | Agent de nœud (Go) : télémétrie, conteneurs, poids ; gRPC mTLS vers le plan de contrôle |
| `ui/` | Tableau de bord (React + Vite) |
| `db/migrations/` | Schéma du registre SQLite |
| `docker/` | Images de moteurs pour GB10 |
| `scripts/` | Publication, installation, kit hors ligne, scripts de nœud (`scripts/spark/`) |
| `openapi.yaml`, `proto/` | Contrats REST et gRPC |

Comment les parties s’articulent : [architecture](architecture.md). Visite des pages : [guide du tableau de bord](user-guide.md).
Toute la documentation : [`docs/`](../../README.md). Les documents de conception d’origine et les maquettes de l’interface
sont conservés en russe dans [`docs/design/`](../../design/).

## Développement

```bash
cd cp && python -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest -q
cd agent && go test ./...
cd ui && npm ci && npm run build
bash scripts/gate0.sh               # vérifications de cohérence des contrats
```

## Sécurité

Lisez [SECURITY.md](SECURITY.md) avant d’exposer un nœud sur un réseau que vous ne contrôlez pas.

## Remerciements

Salut et respect à [q-a-z](https://github.com/q-a-z), l’auteur de **[DGX-kit](https://github.com/q-a-z/dgx-kit)**.
C’est le projet qui a inspiré celui-ci : nous avons d’abord fait tourner notre Spark avec, et il a montré à quel point
un tableau de bord auto-hébergé pour cette machine peut être réussi. Les idées de placer tous les modèles derrière une
seule adresse LiteLLM compatible OpenAI et de tester les modèles directement depuis le tableau de bord viennent de là.
Allez le voir, et merci !

AIPossum Manager est un projet distinct. Signalez ses bogues ici, et non à DGX-kit.

## Licence

[Apache License 2.0](../../../LICENSE).
