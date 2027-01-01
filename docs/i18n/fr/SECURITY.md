<!-- translated from public/SECURITY.md @ f3ef48f -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../../SECURITY.md) fait foi.

# Sécurité

## Signaler une vulnérabilité

Signalez les vulnérabilités en privé avec le bouton « Report a vulnerability » de GitHub (onglet Security de ce
dépôt). N’ouvrez pas d’issue publique pour cela.

## Notes de déploiement

- **Les opérateurs et les admins contrôlent de fait le nœud.** Ils choisissent les images de conteneurs, les commandes
  et les montages, et l’utilisateur de l’agent est dans le groupe `docker`, ce qui équivaut à root. Ne donnez ces rôles
  qu’à des personnes à qui vous donneriez un shell.
- L’agent vérifie les commandes du plan de contrôle selon les règles propres au nœud : dossiers, images, et droit du
  tableau de bord de mettre l’agent à jour (`policy.json`, voir [install.md](install.md)). Les clés et les dossiers
  système sont toujours fermés. Les moteurs tournent sans capacités Linux supplémentaires et avec `no-new-privileges`,
  mais sur le réseau de l’hôte, donc ils peuvent joindre les services sur 127.0.0.1. Cela limite les dégâts d’un plan de
  contrôle volé ; ce n’est pas un bac à sable. Par défaut, le plan de contrôle peut aussi remplacer l’agent : définissez
  `"agent_update": false` si vous ne voulez pas lui confier cela.
- Par défaut, tout n’écoute que sur 127.0.0.1. `install.sh --lan` ouvre trois ports au réseau : `:8443` (tableau de
  bord, HTTPS), `:8444` (ComfyUI et son serveur MCP, HTTPS) et `:4000` (passerelle des modèles, HTTP simple, donc les
  clés des clients sont lisibles sur le fil). Sur un réseau, préférez la même passerelle à
  `https://<nœud>:8443/gateway/v1`. L’installateur affiche à la fin chaque adresse en écoute. Le gestionnaire est conçu
  pour un réseau local de confiance : n’exposez pas ces ports à Internet.
- Avec un second nœud (`--link-addr`), le plan de contrôle écoute aussi sur l’adresse du lien direct : `:18443` (mTLS)
  et `:8080` (HTTP, pour l’appairage). Le code d’appairage n’est jamais envoyé : les deux côtés prouvent qu’ils le
  connaissent, et l’agent rejette une réponse modifiée. Les images de moteurs construites localement sont aussi copiées
  par ce port HTTP sans signature : utilisez un câble direct, pas un réseau partagé.
- Derrière votre propre proxy inverse, définissez `DGX_TRUSTED_PROXIES` dans `cp.local.env`. Sinon, les adresses de
  clients transmises sont ignorées.
- Les secrets sont générés sur le nœud et ne le quittent jamais : `~/dgx/admin.pw`, `data/gateway/*.env` (clé maîtresse
  de la passerelle, mot de passe de la base), `data/keys/secrets.key` (chiffre les jetons HF), `data/pki/*.key`. Tous
  sont en 0600. Gardez-les hors du contrôle de version. Les sauvegardes nocturnes dans `data/backups` contiennent ces
  clés. Lancez `dgx-cp backup-key new` pour les chiffrer avec une clé qui n’est pas stockée sur le nœud ; d’ici là elles
  ne sont pas chiffrées, alors protégez chaque copie.
- Changez le mot de passe admin initial après la première connexion. Les mises à jour et les scripts du nœud n’en ont
  pas besoin.
- Un jeton de téléchargement enregistré n’est envoyé qu’à ses propres hôtes (Hugging Face par défaut) et seulement en
  HTTPS.
- HTTPS utilise une racine locale `data/pki/web-ca.pem`. Ses NameConstraints n’autorisent que les noms du nœud,
  `localhost` et les réseaux où se trouve le nœud (racines créées avant 0.4.3 : toutes les adresses privées et
  `.local`). Faites confiance à cette racine sur votre PC au lieu de désactiver la vérification des certificats, ou
  utilisez votre propre certificat (`DGX_CP_TLS_CERT`, `DGX_CP_TLS_KEY`).
- Les agents se connectent au plan de contrôle en mTLS avec des certificats de sa propre AC de cluster, donc un nœud
  peut être révoqué depuis le tableau de bord.
- Le code écrit par les modèles pendant les benchmarks s’exécute dans un bac à sable Docker sans réseau, avec des
  limites de CPU et de temps.
- Une fois par jour, le gestionnaire demande à `api.github.com` le numéro de la dernière version, pour prévenir un admin
  d’une nouvelle version. La requête ne transporte aucune donnée sur l’installation, et rien n’est téléchargé ni
  installé. Désactivez-la sur la page Nodes ou avec `DGX_UPDATE_CHECK=0` dans `cp.local.env`.
- Une mise à jour ne démarre que quand un admin appuie sur le bouton. Le gestionnaire n’installe un paquet que si sa
  somme de contrôle est signée avec la clé de version intégrée à la version en cours (`cp/dgx_cp/relsig.py`) et que sa
  version est plus récente. Cette clé n’est pas conservée sur GitHub : l’accès au dépôt seul ne suffit pas pour publier
  une mise à jour.
- Analyse des dépendances et des images : `.github/workflows/security.yml` (pip-audit, govulncheck, npm audit) et
  `scripts/spark/vulncheck.sh` (trivy sur le nœud).
