<!-- translated from docs/install.md @ f3ef48f -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../install.md) fait foi.

# Installer AIPossum Manager sur DGX OS

Une seule commande, avec ou sans accès à Internet. Deux étapes : construire un paquet là où vous avez Internet, puis
l’installer sur le nœud.

## 1. Le paquet (`scripts/release.sh`)

Sur une machine arm64 avec Docker et Internet (le Spark lui-même convient, depuis le dossier des sources) :

```bash
bash scripts/release.sh                                   # code, agent, UI, wheels Python, images des services
bash scripts/release.sh --engine vllm/vllm-openai:v0.30.0 # plus les images des moteurs, pour un nœud sans aucun réseau (des dizaines de Go)
bash scripts/release.sh --no-images                       # sans images : install.sh récupère lui-même les mêmes versions
```

Pour chaque version après v0.4.0, GitHub construit aussi un paquet sans images : Releases → Assets. À côté se trouvent
une somme de contrôle (`.sha256`) et la signature du propriétaire (`.sha256.sig`). Sur un nœud où le gestionnaire
tourne déjà, vérifiez un paquet téléchargé avec `~/dgx/.venv/bin/dgx-cp verify-package <paquet>.tar`. Avant la
première installation, utilisez OpenSSH :

```bash
P=dgx-spark-manager-<version>-<commit>-arm64.tar
echo 'aipossum-release ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINvpRNirDlhEJiYFVUrCFUdNaIABqjU3f0VY/QCfTr3E' > signers
ssh-keygen -Y verify -f signers -I aipossum-release -n aipossum-release -s $P.sha256.sig < $P.sha256 && sha256sum -c $P.sha256
```

Le résultat est `dist/dgx-spark-manager-<version>-<commit>-arm64.tar`. Il contient :

| | |
|---|---|
| `agent/dgx-agent` | le binaire statique de l’agent |
| `ui/dist` | le tableau de bord construit |
| `wheels/` | le plan de contrôle et toutes ses dépendances (cp312, aarch64), pour `pip install --no-index` |
| `cp/`, `db/`, `scripts/`, `openapi.yaml` | sources du plan de contrôle, migrations, scripts utilitaires |
| `images/` + `manifest` | `docker save` des images des services : la passerelle (LiteLLM), Postgres 16, Prometheus, le bac à sable des benchmarks python:3.12-slim, SearXNG ; avec `--engine`, les moteurs aussi |
| `install.sh`, `SHA256SUMS`, `VERSION` | installateur, sommes de contrôle, version |

## 2. Installation (`install.sh`)

En tant qu’utilisateur normal du groupe `docker` (pas root) :

```bash
tar -xf dgx-spark-manager-*.tar && cd dgx-spark-manager-*/
bash install.sh --check     # vérifications seulement, ne change rien
bash install.sh             # installe dans ~/dgx ; relancé avec le même paquet ou un plus récent, il met à jour
```

**Nouvelles versions.** Une fois par jour, le gestionnaire demande à GitHub le numéro de la dernière version et montre
aux admins la barre « Version … is available ». GitHub ne voit que l’adresse de la requête ; rien n’est téléchargé ni
installé de lui-même. Pour désactiver : Nodes → « Manager version », ou `DGX_UPDATE_CHECK=0` dans `cp.local.env`.

**Mise à jour en un clic** (admins) : Nodes → « Manager version » → « Update to … ». Le gestionnaire télécharge le
paquet de la version, vérifie la signature du propriétaire et l’installe avec le même `install.sh`. Le tableau de bord
est indisponible une ou deux minutes ; les modèles et la passerelle continuent de tourner. Si la nouvelle version doit
redémarrer la passerelle, elle le demande d’abord. Si la nouvelle version ne démarre pas, n’est pas prête, ou si
l’agent du nœud ne se reconnecte pas en trois minutes, le programme, les réglages et le registre précédents reviennent ;
c’est aussi le cas après une coupure de courant au milieu d’une installation. Sur un nœud sans Internet, utilisez
« Update from a file… » avec les trois fichiers de la page de la version (`.tar`, `.sha256`, `.sha256.sig`) ; si la
version change celle de Prometheus, chargez son image au préalable. Le journal d’installation est
`data/updates/install.log`. Le bouton n’existe que pour les installations faites depuis un paquet (`install.sh`). Les
agents des autres nœuds sont ensuite mis à jour depuis le même tableau Nodes.

Vérifiez un paquet téléchargé avec sa signature (section 1) : `SHA256SUMS` dans l’archive protège contre la
corruption, pas contre la substitution.

Vérifications : arm64, Docker sans sudo, le runtime nvidia, python3 ≥ 3.12 avec venv, ≥ 10 Go de disque, ports libres
(plan de contrôle 8080, HTTPS 8443, ComfyUI/MCP 8444, gRPC 18443, passerelle 4000 et sa base 15432, Prometheus
9090/9091), systemd `--user`, linger, les sommes de contrôle du paquet. Le dossier `--dir` doit être neuf, vide ou une
installation précédente ; l’installateur ne change rien dans un dossier qui appartient à autre chose.

Ensuite : `docker load` des images → code dans `~/dgx` → un venv à partir des wheels du paquet → `cp.env` → le Postgres
propre à la passerelle (`dgx-gateway-db`, 127.0.0.1:15432) et sa clé maîtresse (générée sur le nœud,
`data/gateway/*.env`, 0600) → le premier admin (mot de passe dans `~/dgx/admin.pw`, 0600) → les unités `dgx-cp` et
`dgx-agent` (systemd `--user`) → appairage de l’agent → `/readyz` et le nœud en ligne. Les secrets ne sont jamais
affichés. Si l’installation est interrompue, relancez la même commande : chaque étape vérifie son propre résultat et
reprend là où elle a échoué.

**Mise à jour** : le même `install.sh` depuis un nouveau paquet. Les services s’arrêtent, le registre est copié dans
`data/backups/pre-upgrade-*.sqlite` (avec l’ancien `cp.env` à côté) et le code est remplacé. `data/`, les clés, l’état
de l’agent, les utilisateurs, toutes les adresses et tous les ports et l’image de la passerelle sont conservés : les
clients de la passerelle ne remarquent rien. Les modèles et la passerelle sont des conteneurs ; une mise à jour ne les
redémarre pas. Le mot de passe admin n’est pas nécessaire.

Depuis 0.4.3, une mise à jour depuis la console est aussi sûre que le bouton : la version précédente est d’abord mise
de côté, et si la nouvelle ne démarre pas, n’est pas prête ou si son agent ne se reconnecte pas, le programme, les
réglages et le registre précédents reviennent. Ctrl+C les ramène aussi ; une session SSH coupée n’interrompt pas la mise
à jour.

**Qui écoute après l’installation** (l’installateur affiche la même liste) :

| Adresse | Quoi | Avec `--lan` |
|---|---|---|
| `127.0.0.1:8080` | tableau de bord et API en HTTP, passerelle via le plan de contrôle sur `/gateway/v1` | inchangé |
| `127.0.0.1:8443` | tableau de bord en HTTPS, aussi `/gateway/v1` | `0.0.0.0` |
| `127.0.0.1:8444` | ComfyUI et MCP en HTTPS | `0.0.0.0` |
| `127.0.0.1:4000` | passerelle des modèles (LiteLLM), HTTP | `0.0.0.0` |
| `127.0.0.1:18443` | canal des agents, mTLS | inchangé |
| `127.0.0.1:15432`, `9090`, `9091`, `18000…` | base de la passerelle, Prometheus, métriques du plan de contrôle, moteurs des modèles | inchangé |

Par défaut, rien n’est joignable depuis le réseau. Depuis un PC, utilisez un tunnel :
`ssh -L 8443:127.0.0.1:8443 <user>@<nœud>` et ouvrez `https://localhost:8443`. Pour ouvrir le nœud au réseau local :
`bash install.sh --lan` (refermer avec `--no-lan`) ; un par un : `--https ADDR:PORT|off`, `--comfy ADDR:PORT|off`,
`--gateway-host ADDR`. Sur `:4000`, les clés des clients circulent en clair ; sur un réseau,
`https://<nœud>:8443/gateway/v1` est plus sûr. `--link-addr` ouvre en plus 8080 et 18443 sur l’adresse du lien direct.

**Vos propres réglages du plan de contrôle** vont dans `~/dgx/cp.local.env` (lignes `KEY=value`, puis
`systemctl --user restart dgx-cp`). Ils priment sur `cp.env`, et les mises à jour ne touchent jamais ce fichier ; les
lignes ajoutées auparavant à `cp.env` y sont déplacées automatiquement. Exemples : `DGX_LOG_FORMAT=text` pour un
journal texte au lieu de JSON (`journalctl --user -u dgx-cp`) ; `DGX_TRUSTED_PROXIES=10.0.0.5` pour l’adresse de votre
propre proxy inverse, la seule source dont le plan de contrôle accepte `X-Forwarded-For` et `X-Forwarded-Proto`. Le
proxy doit transmettre le `Host` d’origine, car `Origin` est vérifié par rapport à lui.

**Une fois, avec sudo :** `sudo loginctl enable-linger $USER` (les services démarrent au boot sans connexion) ; si venv
manque, `sudo apt install python3-venv` ; si Docker exige sudo, `sudo usermod -aG docker $USER`. L’utilisateur doit
être dans le groupe docker **avant** le démarrage de `user@UID` (le gestionnaire systemd `--user`) ; sinon votre shell
peut utiliser Docker mais pas l’agent (« permission denied … docker.sock » lors de l’installation d’un environnement).
install.sh le vérifie et demande `sudo reboot` (ou `sudo systemctl restart user@$(id -u)`). Sur un nœud isolé, les
environnements de source pull (par exemple `llama.cpp:cuda13` depuis ghcr.io) ne peuvent pas être installés ; utilisez
les images du paquet ou du kit (`docker images | grep dgx-kit`, source build).

**Options :** `--dir`, `--cp-port`, `--grpc-port`, `--gateway-port 0` (pas de passerelle), `--no-prometheus`,
`--node-name`, `--suffix` (noms d’unités et étiquette de conteneurs d’agent propres, pour une deuxième installation à
côté de la première), les adresses ci-dessus.

**Désinstallation :** `bash install.sh --uninstall` arrête et supprime tout ce qui appartient à cette installation :
unités, passerelle, sa base, Prometheus, le service de recherche du chat et les conteneurs des modèles
(`--keep-models` les garde). Le dossier de données et les volumes Docker restent, et leur liste est affichée à la fin ;
relancer `install.sh` repart avec eux. `--uninstall --purge` supprime aussi les données (registre, clés, sauvegardes,
volumes) après confirmation (sans terminal, `--yes`). Les poids des modèles et les images Docker ne sont jamais
supprimés.

### Une installation de test à côté d’un système en marche

Une deuxième installation sur le même Spark ne dérange pas celle qui tourne : son propre dossier, ses ports, ses unités
et ses étiquettes de conteneurs d’agent (`DGX_AGENT_SCOPE`). La passerelle et Prometheus sont uniques par nœud, ils sont
donc désactivés :

```bash
bash install.sh --dir ~/dgx-test --cp-port 8180 --grpc-port 18543 --https off --gateway-port 0 --no-prometheus \
  --suffix -test --node-name spark-test
bash install.sh --uninstall --purge --dir ~/dgx-test --suffix -test
```

<a id="a-second-node-two-sparks-direct-qsfp-link"></a>

## Un second nœud (deux Spark, lien QSFP direct)

Jusqu’à deux Spark reliés par un câble QSFP. Le plan de contrôle, la passerelle et Prometheus ne tournent que sur le
premier nœud ; le second ne fait tourner que l’agent. L’agent du second nœud et ses moteurs passent par le lien direct :
le gRPC (mTLS) et l’appairage de l’agent vont vers l’adresse de lien du premier nœud, et les moteurs écoutent sur
l’adresse de lien du second (`DGX_AGENT_BIND`), où la passerelle, Prometheus, le chat et le benchmark les joignent. Rien
de nouveau n’est ouvert sur le réseau local.

1. **Adresses du lien** (sudo, une fois ; elles survivent aux redémarrages). L’interface est le port ConnectX avec le
   câble (`ip -br link`, par exemple `enp1s0f0np0`) :

   ```
   # premier nœud
   sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name dgx-link ipv4.method manual \
     ipv4.addresses 10.10.10.1/30 ipv6.method link-local 802-3-ethernet.mtu 9000
   sudo nmcli con up dgx-link
   # second nœud : la même chose avec 10.10.10.2/30
   ```
   Vérifiez avec `ping -c 3 10.10.10.2` depuis le premier nœud.

2. **Le premier nœud accepte le second :** `bash install.sh --link-addr 10.10.10.1` (une mise à jour conserve les
   données). Le plan de contrôle écoute alors sur `10.10.10.1:18443` (gRPC) et `10.10.10.1:8080` (l’API d’appairage) ;
   la passerelle et les modèles ne redémarrent pas.

3. **Code d’appairage :** sur le tableau de bord du premier nœud → Nodes → « Add node », nom `spark-2`. Le code est à
   usage unique et valable 15 minutes. Le code lui-même ne passe jamais sur le réseau : les deux nœuds s’en servent pour
   prouver qui ils sont, si bien que personne sur le lien ne peut glisser sa propre clé ou son propre certificat. Les
   deux côtés doivent être en 0.4.3 ou plus récent pour cela.

4. **Le second nœud :** depuis le paquet (ou avec le binaire de l’agent du premier nœud, `--agent-bin`) :
   `bash install.sh --join 10.10.10.1 --code <code>`. L’adresse des moteurs est détectée automatiquement
   (`ip route get`), sinon `--bind 10.10.10.2`. Si le second nœud fait déjà tourner un système autonome, lancez d’abord
   `bash install.sh --uninstall` sur celui-ci.

   Ensuite l’agent se met à jour sans console : dès que le premier nœud est à jour, la page Nodes affiche « Update to … »
   pour le second. Les modèles continuent de tourner ; si la nouvelle version ne se reconnecte pas en une minute, l’agent
   revient de lui-même à la précédente.

5. **Images et poids :** le second nœud a besoin des siens. Les images des moteurs s’installent comme d’habitude
   (Engines → installer sur le nœud) ; les images construites localement sont copiées automatiquement depuis le premier
   nœud. Poids des modèles locaux : `rsync` vers le même chemin ; les poids Hugging Face sont téléchargés par l’agent.

## Le tableau de bord sur le réseau local (HTTPS)

Une nouvelle installation ne sert HTTPS que sur `127.0.0.1:8443` ; pour le réseau local, utilisez
`bash install.sh --lan` ou `--https 0.0.0.0:8443`. Une mise à jour ne change pas l’adresse et n’active pas HTTPS d’elle-même.

- HTTP sur `127.0.0.1:8080` reste (tunnels, scripts, l’agent du nœud de contrôle) ; HTTPS, c’est le même plan de
  contrôle dans le même processus.
- Le certificat du nœud `data/pki/web.pem` (feuille + racine, public) avec la clé `data/pki/web.key` (0600) est signé
  par la racine locale du tableau de bord `data/pki/web-ca.pem` (clé `web-ca.key`, 0600, ne la copiez jamais). Ce
  n’est pas l’AC du cluster. La racine est restreinte par NameConstraints aux noms de ce nœud, à localhost et aux réseaux
  où se trouve le nœud, si bien que même sa clé ne peut pas imiter le site de quelqu’un d’autre. Les racines créées avant
  0.4.3 couvrent aussi toutes les adresses privées et `.local` ; elles restent telles quelles. Le SAN de la feuille
  contient le nom d’hôte, nomdhôte.local, localhost et les adresses IPv4 des interfaces physiques ; ajoutez des noms avec
  `DGX_CP_TLS_NAMES=a,b` dans `cp.local.env`. La feuille est réémise quand le plan de contrôle démarre à moins de
  30 jours de l’expiration ou voit une nouvelle adresse (DHCP Wi-Fi, le lien QSFP). Tant que le nœud reste dans les
  mêmes réseaux, rien à faire sur le PC : la confiance dans la racine (10 ans) demeure.
- Déménagé sur un autre réseau, ou envie de restreindre une racine plus ancienne : supprimez `data/pki/web-ca.key` et
  `data/pki/web-ca.pem`, lancez `systemctl --user restart dgx-cp` et importez le nouveau `web-ca.pem` sur le PC. Le
  journal indique les adresses que la racine actuelle ne couvre pas.
- **Votre propre certificat.** Dans `cp.local.env`, définissez `DGX_CP_TLS_CERT=/path/fullchain.pem` et
  `DGX_CP_TLS_KEY=/path/key.pem` (sans phrase de passe, lisibles par l’utilisateur de l’installation), puis
  `systemctl --user restart dgx-cp`. Le tableau de bord et ComfyUI l’utilisent, et aucune racine locale n’est créée.
  Redémarrez après chaque renouvellement. Si les fichiers ne peuvent pas être lus, HTTPS reste désactivé et le journal
  dit pourquoi ; `http://127.0.0.1:8080` continue de fonctionner via un tunnel.
- Confiance sur un PC Windows, pour la racine, une fois (pas besoin de droits admin ; Chrome et Edge l’utilisent,
  Firefox a sa propre liste) :
  ```powershell
  scp <user>@<node>:dgx/data/pki/web-ca.pem spark-web-ca.pem
  Import-Certificate -FilePath spark-web-ca.pem -CertStoreLocation Cert:\CurrentUser\Root
  ```
  Comparez l’empreinte pendant l’import avec `openssl x509 -noout -fingerprint -sha256 -in ~/dgx/data/pki/web-ca.pem`
  sur le nœud.
- En HTTPS, le cookie de session est toujours `Secure`. Une adresse supplémentaire indisponible (câble du lien,
  changement DHCP) n’empêche pas le plan de contrôle de démarrer ; elle est ignorée avec un avertissement dans le journal.

<a id="node-network-from-the-dashboard-wi-fi-ipv4"></a>

## Réseau du nœud depuis le tableau de bord (Wi-Fi, IPv4)

Nodes → « Network » (admins seulement, nœud en ligne) : interfaces Ethernet et Wi-Fi, connexion à un Wi-Fi (recherche
de réseaux, SSID, mot de passe), IPv4 par DHCP ou adresse statique, passerelle et DNS. Cela passe par NetworkManager sur
le nœud.

- Optionnel. Une règle polkit donne à l’agent le droit de changer le réseau, une fois par nœud (sudo nécessaire) :
  `bash ~/dgx/scripts/network-admin.sh on` (utilisez votre dossier d’installation, par exemple `~/dgx`) (`off` la
  retire, `status` la vérifie). Sans elle, la page est en lecture seule. Quatre actions NetworkManager sont autorisées
  (`network-admin.sh rule` affiche la règle). Avant 0.4.2, toutes les actions étaient autorisées ; relancez `on` pour
  restreindre une ancienne règle.
- Chaque changement s’exécute sous un point de contrôle NetworkManager : sans appui sur « Keep » dans les 90 secondes,
  le nœud restaure lui-même les réglages précédents. Une mauvaise adresse ou un mauvais mot de passe ne coupe pas le
  nœud pour de bon.
- Le lien QSFP direct (`dgx-link`) n’est jamais modifié. L’interface par laquelle l’agent joint le plan de contrôle, ou
  par laquelle votre navigateur est connecté, ne change qu’avec une case cochée explicitement.
- Le mot de passe Wi-Fi transite vers le nœud par la mémoire du plan de contrôle et n’est jamais écrit dans le
  registre, les journaux ou les arguments de processus ; sur le nœud, il n’est gardé que dans le profil NetworkManager
  (0600).
- Sur un événement : connectez le Spark au Wi-Fi du lieu avec « Network » → « Wi-Fi network… » → choisissez le réseau →
  mot de passe → « Connect », puis « Keep » une fois que le tableau de bord s’ouvre à la nouvelle adresse. Un réseau
  auquel le nœud s’est déjà connecté (un profil NetworkManager existe) n’a pas besoin de mot de passe : celui enregistré
  est utilisé ; un nouveau mot de passe le remplace dans le même profil, sans doublon.

## Hors ligne (isolé)

Un paquet construit avec `--engine …` contient tout : wheels Python, binaire de l’agent, UI, images des services et des
moteurs. Les poids des modèles sont en `source_kind=local` (un dossier sur le nœud) ou téléchargés à l’avance sur la
page Weights. Les jeux de données des benchmarks de qualité sont mis en cache dans `data/bench/datasets` lors du premier
lancement sur un nœud avec Internet ; vous pouvez emporter ce dossier vers un nœud hors ligne avec le paquet.

### Un kit pour un événement : paquet + modèles prêts (`scripts/kit.py`)

À la maison, sur un nœud avec des modèles qui fonctionnent (un disque externe de ~150 Go) :

```bash
python3 scripts/kit.py export --out /media/$USER/SSD/dgx-kit --models model-a,model-b
```

Le kit contient `manifest.json` (définitions des modèles avec brouillons et réglages de décodage spéculatif,
environnements des moteurs, noms dans la passerelle), `files/` (poids, tous les fragments GGUF, brouillons, montages,
caches JIT vLLM chauds ; sans eux, le premier démarrage passe environ 20 minutes à compiler), un paquet `release.sh` avec
les images des moteurs des modèles, et `kit.py`. Les poids Hugging Face et URL deviennent locaux, donc rien n’est
téléchargé hors ligne. Exporter à nouveau ne copie que ce qui a changé.

Sur un nœud vierge sans Internet :

```bash
tar -xf /media/$USER/SSD/dgx-kit/dgx-spark-manager-*.tar && bash dgx-spark-manager-*/install.sh --lan
python3 /media/$USER/SSD/dgx-kit/kit.py import --start --client-key client
```

import vérifie les tailles (`kit.py verify`) et n’écrit que dans les dossiers des modèles (`mount_allowed_roots`) et les
caches JIT ; un chemin hors de ceux-ci dans le manifeste arrête l’import avant le premier fichier. Les fichiers vont aux
mêmes chemins (pour un autre utilisateur, le dossier personnel dans les chemins et réglages est remplacé par le sien).
L’import enregistre les environnements à partir des images chargées (pas de pull), crée les modèles (vLLM avec
`HF_HUB_OFFLINE=1`), les publie dans la passerelle sous leurs anciens noms, les démarre un par un et crée une clé de
passerelle dans `~/dgx/client.key` (0600) pour votre application cliente. L’adresse de la passerelle est l’IP du nœud
sur le réseau de l’événement, port 4000 (installez avec `--lan` : sans cela la passerelle n’écoute que sur 127.0.0.1).

**Un nœud de cluster devient autonome (à la main, en attendant un mode dans le tableau de bord).** Les poids sont déjà
sur le nœud, donc rien à copier : sur le premier nœud, lancez
`kit.py export --out ~/kit-spark2 --models <les modèles du nœud> --manifest-only`, copiez le dossier sur le nœud
(`scp -r`), puis là-bas lancez `bash install.sh --uninstall` (l’agent du cluster), une installation complète depuis le
paquet (`install.sh`) et `kit.py import --kit ~/kit-spark2 --start`. Les fichiers déjà présents sur le nœud avec la bonne
taille ne sont pas copiés. Retour dans le cluster : `install.sh --uninstall`, puis
`install.sh --join 10.10.10.1 --code <code>`.

<a id="backups"></a>

## Sauvegardes

Chaque nuit, le plan de contrôle écrit `data/backups/dgx-backup-<heure>.tar.gz` (14 conservées) : le registre, les clés,
l’AC du cluster, les secrets de la passerelle et sa base. Qui possède un tel fichier possède les clés : chiffrez donc les
sauvegardes avant de les copier où que ce soit :

```bash
cd ~/dgx && export DGX_DATA_DIR=~/dgx/data
.venv/bin/dgx-cp backup-key new      # affiche la clé secrète une seule fois : mettez-la dans votre gestionnaire de mots de passe
.venv/bin/dgx-cp backup-key show     # le chiffrement est-il actif, et avec quelle clé publique
```

Dès lors, les sauvegardes sont des `….tar.gz.age`, et celles déjà faites sont chiffrées aussitôt. La clé secrète n’est
pas stockée sur le nœud, et sans elle les sauvegardes ne peuvent pas être ouvertes. Si vous avez déjà une clé
[age](https://age-encryption.org), utilisez `backup-key set age1…` ; `backup-key off` désactive le chiffrement pour les
nouvelles sauvegardes. Les copies faites avant les mises à jour (`pre-upgrade-*.sqlite`) restent non chiffrées sur le
nœud : le retour arrière en a besoin.

Restauration (l’état actuel est mis de côté, pas supprimé) :

```bash
cd ~/dgx && export DGX_STAGE_DIR=~/dgx
bash scripts/spark/restore.sh                                                     # liste
bash scripts/spark/restore.sh --check --key key.txt data/backups/<fichier>.age    # vérifier seulement
bash scripts/spark/restore.sh --key key.txt data/backups/<fichier>.age            # sans --key, la clé est demandée
```

## Ce que l’agent autorise (`policy.json`)

L’agent vérifie lui-même les commandes du plan de contrôle. Sans réglage, il ne monte, ne télécharge et ne supprime que
dans le dossier personnel de l’utilisateur de l’installation, `/mnt`, `/media`, `/srv` et `/data`. Le dossier du
gestionnaire lui-même et les fichiers cachés du dossier personnel (`.ssh`, `.config` ; `.cache` est autorisé) sont
toujours fermés, y compris via des liens symboliques.

Si vos poids sont ailleurs, ou si vous voulez des règles plus strictes, créez `policy.json` dans le dossier d’état de
l’agent sur ce nœud (`~/dgx/agent-state/policy.json`). Il s’applique dès la commande suivante, et le tableau de bord ne
peut pas le modifier :

```json
{
  "roots": ["/home/me/models", "/home/me/.cache", "/opt/models"],
  "images": ["dgx-kit/", "vllm/vllm-openai"],
  "agent_update": false
}
```

- `roots` remplace la liste de dossiers par défaut.
- `images` limite les images autorisées : un préfixe se terminant par `/`, ou un nom complet sans tag. Vide signifie
  n’importe laquelle.
- `agent_update: false` interdit de mettre à jour cet agent depuis le tableau de bord.
- `relaxed_containers: true` lance les moteurs comme avant 0.4.3. Par défaut, ils tournent sans les privilèges
  supplémentaires de Docker (`--cap-drop ALL`, `no-new-privileges`) et avec leur propre mémoire partagée au lieu de
  celle de l’hôte. À n’utiliser que si une image de moteur ne fonctionne pas ainsi.

Une faute de frappe dans le fichier fait refuser les commandes par l’agent, avec l’erreur, plutôt que d’ouvrir le nœud.

## Podman

Podman sans root avec GPU sur DGX OS n’a pas été testé sur du matériel ; c’est un candidat pour une version ultérieure.
Docker est utilisé pour l’instant.
