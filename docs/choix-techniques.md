# UMI : choix techniques

Ce qu'on utilise pour faire passer les données du Clip jusqu'au cloud, et pourquoi. Version courte, pour l'équipe. Le détail est dans `protocol/README.md` et `docs/architecture/`.

## Comment ça marche

1. Pendant le trajet, le Clip enregistre ses capteurs (GPS, mouvement, particules, bruit) dans un fichier, sur sa mémoire. Il détecte lui-même les freinages et les nids-de-poule.
2. À la fin, le téléphone récupère le fichier par Bluetooth (BLE).
3. Le téléphone coupe les 200 premiers et derniers mètres (pour ne pas révéler le domicile), puis envoie le fichier au cloud par MQTT.
4. Le backend vérifie le fichier, le place sur les rues, calcule les scores et l'enregistre en base.
5. Il renvoie un accusé de réception au téléphone. Le Clip peut alors effacer le trajet.
6. L'app et le tableau de bord de la ville lisent les résultats.

## Protocole

- Clip vers téléphone : Bluetooth Low Energy. Le Clip n'a pas d'accès internet, sauf la version flotte (LTE-M).
- Téléphone vers cloud : MQTT 5, chiffré en TLS.
- Format des données : un seul format binaire (`.umis`), le même du Clip à la base. Un trajet de 30 min pèse environ 30 Ko.

## Quel type de requête

Deux types, chacun pour ce qu'il fait bien :

- MQTT (publish/subscribe) pour envoyer les trajets. Le téléphone garde une connexion ouverte avec un serveur central, le broker. Il publie chaque trajet sur un topic, par exemple `umi/v1/clips/<id du Clip>/sessions`, et reçoit la réponse sur `umi/v1/clips/<id du Clip>/receipts`. Si le réseau coupe, le message est renvoyé (QoS 1). C'est léger et adapté au mobile et à l'IoT.
- HTTPS (API REST) pour lire : l'app et le tableau de bord demandent les cartes, les trajets et les scores (`GET /v1/...`).

Remarque : MQTT passe lui aussi par TCP/IP, comme tout ce qui va sur internet. Ce qui change par rapport à HTTP, c'est le modèle : une connexion qui reste ouverte et des messages poussés, au lieu d'une requête et d'une réponse à chaque fois.

## Est-ce qu'on reconnaît un Clip par son adresse IP ?

Non. L'adresse IP d'un téléphone change sans arrêt (4G, Wi-Fi, NAT) et plusieurs appareils peuvent partager la même. On identifie chaque Clip par :

- son identifiant unique sur 64 bits, gravé à la fabrication (`deviceId`) ;
- sa paire de clés : le Clip signe ses signalements, et le backend vérifie la signature avec la clé publique enregistrée à l'appairage ;
- en production, un identifiant MQTT propre à chaque Clip (ou installation de l'app). Le broker n'autorise un client à publier que sous son propre `deviceId`.

L'appairage relie un Clip à un compte rider. Le backend sait donc à qui appartient un trajet sans jamais regarder l'IP.

## Quelle base de données

PostgreSQL. Ce sont des données relationnelles (riders, Clips, trajets, rues, scores), et Postgres est fiable, gratuit et proposé par tous les clouds. En local et dans les tests, on utilise SQLite pour démarrer sans rien installer.

Plus tard, si le volume le demande : PostGIS pour les requêtes géographiques, et TimescaleDB pour les séries temporelles. Les deux sont des extensions de Postgres, donc pas de changement de base.

## Quel backend

- Python avec FastAPI : l'API REST et l'ingestion des trajets.
- SQLAlchemy pour parler à la base.
- Mosquitto comme broker MQTT en local.
- Le même code d'ingestion sert pour MQTT et pour HTTPS.

## Quel cloud

AWS, dans une région de l'UE (Francfort ou Espagne), pour rester sous le RGPD.

| Besoin | Service AWS |
| --- | --- |
| Broker MQTT | AWS IoT Core (un certificat par Clip, règles d'accès) |
| API et ingestion | ECS Fargate (conteneurs Docker) |
| Base de données | RDS PostgreSQL |
| Fichiers bruts des trajets | S3 |

Tout tourne dans des conteneurs Docker. On peut donc changer de cloud, ou héberger Mosquitto nous-mêmes, sans réécrire le code.

## Où le voir

`scripts/mqtt-demo.sh` lance le broker, l'API et le site en local, puis des Clips simulés qui publient leurs trajets. La page http://localhost:3000/live montre les messages MQTT et les rues qui s'allument en direct.
