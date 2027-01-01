<!-- translated from docs/user-guide.md @ 7a7a863 -->
> Traduction de l’anglais. En cas de divergence, le [texte anglais](../../user-guide.md) fait foi.

# Guide du tableau de bord

Le tableau de bord s’ouvre sur `https://<nœud>:8443` (ou `https://localhost:8443` via un tunnel). Connectez-vous avec
le compte créé par l’installateur (`admin`, mot de passe dans `~/dgx/admin.pw`) et changez le mot de passe. La langue
(anglais ou russe) et le thème (clair, sombre ou celui du système) se choisissent dans la barre du haut et sont
enregistrés par utilisateur. L’interface existe en anglais et en russe ; les noms des pages et des boutons sont donnés
ici tels qu’ils apparaissent dans l’interface anglaise.

**Rôles.** Les *viewers* voient tout sauf les secrets. Les *operators* peuvent en plus démarrer et arrêter des
modèles, utiliser le chat et lancer des benchmarks. Les *admins* gèrent en plus les nœuds, les moteurs, les clés de la
passerelle, les utilisateurs, le réseau des nœuds et les mises à jour.

## Overview

L’état de tout le cluster d’un coup d’œil : santé, mémoire, température et charge de chaque nœud, modèles actifs, et
le graphique **Cluster load** avec une ligne par nœud (GPU, CPU, mémoire, température) ou par modèle (jetons par
seconde). Une ligne grise en pointillés donne le total du cluster.

## Models

Chaque modèle est une carte avec son état, son nœud, son moteur, son budget mémoire et des graphiques (débit,
latence, délai du premier jeton, succès du cache, acceptation du décodage spéculatif).

- **Créer** un modèle : choisissez un environnement de moteur, les poids (dossier local, fichier ou snapshot Hugging
  Face, ou URL), le budget mémoire, les arguments du moteur et les réglages d’échantillonnage par défaut. Pour le
  décodage spéculatif, ajoutez un modèle draft (local ou Hugging Face) ; les méthodes comme DFlash et DSpark sont
  détectées à partir du draft.
- La liste de contrôle indique ce qui manque encore : poids, environnement, mémoire. Avant un démarrage, le
  gestionnaire vérifie que le modèle tient dans la mémoire libre du nœud.
- **Start**, **Stop**, **Restart**. Les paramètres se modifient pendant que le modèle est arrêté.
- **Publish** rend le modèle visible aux clients de la passerelle sous son nom public. Les modèles publiés sont
  protégés par défaut contre les arrêts thermiques. Renommer un modèle publié redémarre la passerelle quelques secondes.
- **Replicas** exécutent le même modèle sur le second nœud ; la passerelle répartit les requêtes entre eux.
- Si un nœud est perdu, ses modèles sont déplacés vers l’autre nœud s’ils y tiennent.
- **Open in chat** sur une carte ouvre le chat de test avec ce modèle.

## Chat

Un chat de test pour les operators et les admins : parlez à un modèle directement ou via la passerelle, choisissez le
mode de raisonnement des modèles qui réfléchissent, voyez l’occupation du contexte, relancez, copiez et exportez la
conversation en Markdown. La recherche web optionnelle (🌐) utilise votre propre SearXNG sur le nœud et demande un
modèle capable d’appeler des outils.

## Requests

Le journal des requêtes de la passerelle (modèle, clé, état, jetons, latence), plus deux sections pour les admins :

- **Gateway keys :** créer des clés pour les applications clientes, les limiter à certains modèles, les renouveler
  (l’ancienne clé fonctionne encore une heure) et les révoquer.
- **Gateway routes :** un nom public pour plusieurs modèles, avec des poids ou un ordre de repli.

## Benchmark

Vitesse (code, prose, long contexte, courbe de charge avec 1/2/4/8 clients), aiguille dans une botte de foin, tests de
code dans un bac à sable sans réseau et jeux de qualité (GSM8K, MMLU-Pro, IFEval). Les résultats restent dans
l’historique pour comparaison. Un modèle protégé qui sert des clients est testé avec ménagement : pas de tests
lourds, d’abord une période calme, et l’exécution s’arrête dès qu’arrive du trafic client.

## Weights

La bibliothèque de poids de chaque nœud : ce qui est sur le disque, quels modèles l’utilisent et la place occupée.
Téléchargez des poids à l’avance depuis Hugging Face ou une URL, et supprimez ceux qu’aucun modèle n’utilise. Les
jetons Hugging Face sont stockés chiffrés. Le dossier des modèles de ComfyUI se gère ici aussi.

## Engines

Les environnements de moteurs (images de conteneur `engine:version`) et les nœuds où ils sont installés : installer
sur un nœud, voir la mémoire par environnement et désinstaller ceux dont aucun modèle n’a besoin. Les images
construites localement sur un nœud sont copiées automatiquement sur l’autre.

## Nodes

- **Add node** fournit un code d’appairage à usage unique pour le second Spark (voir [install.md](../../install.md#a-second-node-two-sparks-direct-qsfp-link)).
- **Reconnect** réappaire un nœud resté éteint plus longtemps que la durée de son certificat, en conservant son identité.
- **Network** modifie les réglages Wi-Fi et IPv4 avec retour arrière automatique (voir [install.md](../../install.md#node-network-from-the-dashboard-wi-fi-ipv4)).
- **Manager version** affiche la version installée, recherche de nouvelles versions et met à jour le gestionnaire et
  les agents en un clic, avec retour arrière automatique.

## Alerts

Les alertes ouvertes et leur historique (température, mémoire, disque, nœud perdu), et les **Thresholds** qui les
déclenchent. Une température d’avertissement bloque les nouveaux démarrages ; une température critique arrête les
modèles non protégés.

## Users

Les admins créent des utilisateurs, attribuent les rôles, réinitialisent les mots de passe et désactivent les comptes.
Le dernier admin actif ne peut pas être désactivé.

## ComfyUI

ComfyUI tourne comme un modèle du moteur `comfyui` et a sa propre page sur `https://<nœud>:8444/<nom du modèle>/`.
Les agents le pilotent via le serveur MCP. Voir [comfyui.md](comfyui.md).
