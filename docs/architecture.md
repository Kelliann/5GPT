# Architecture et décisions

## Besoin métier

DockWatch aide un opérateur à comprendre l’état d’une flotte Docker locale, repérer les arrêts et consulter des éléments de diagnostic avant d’agir. L’IA propose une analyse fondée sur l’inventaire et les données de santé; elle ne prend pas de mesure corrective autonome.

## Vue d’ensemble

```text
Navigateur
   │ HTTP local + authentification
   ▼
FastAPI ─── SQLite (incidents et profils)
   │
   ├── Collecteur Docker ─── moteur Docker local
   ├── Routes opérateur ─── redémarrage/déploiement explicites
   └── Worker Pi (Node.js)
          ├── Orchestrateur ─── sous-agent spécialiste Docker
          ├── Hook Pi ─── allowlist des outils Docker
          └── Pont MCP stdio ─── serveur MCP Docker en lecture seule
                                      └── moteur Docker local
```

Le navigateur utilise une interface statique servie par FastAPI. Les runs d’agents et leurs événements sont conservés en mémoire pour l’affichage de la tâche; les incidents et profils sont stockés localement dans SQLite. Les conversations ne sont pas écrites dans les fichiers de session Pi.

## Décisions principales

| Choix | Justification | Limite |
|---|---|---|
| FastAPI et interface statique | Démarrage simple, API et interface dans un seul service Docker. | Pas de séparation de déploiement entre UI et API. |
| SQLite local | Aucun serveur de base de données supplémentaire pour un outil mono-opérateur. | Données locales non chiffrées; sauvegardes et accès au disque restent à protéger. |
| Orchestrateur et spécialiste séparés | Le spécialiste recueille les preuves; l’orchestrateur synthétise sans répéter la collecte. Le spécialiste peut aussi être interrogé seul. | Une seule tâche IA à la fois; coûts et limites du fournisseur s’appliquent. |
| Pi avec skills et hook | Skills dédiés pour les diagnostics; hook vérifie les outils Docker avant leur exécution. | Les instructions ne remplacent pas le filtrage des outils ni la validation backend. |
| MCP stdio limité à quatre lectures | Inventaire, logs expurgés, statistiques et santé sans donner à l’agent de capacité de modification. | Le service applicatif possède toujours un accès au socket Docker pour les opérations utilisateur explicites. |
| Actions d’opérateur séparées de l’IA | Redémarrage, déploiement et publication nécessitent une action explicite et une confirmation adaptée. | Le montage du socket Docker est privilégié et doit rester local. |
| Mot de passe Compose aléatoire au premier démarrage | `docker compose up` fonctionne sans fichier de configuration préalable tout en gardant l’authentification active. | Le premier mot de passe apparaît une fois dans la sortie Compose et est conservé dans `data/`. |
| OpenRouter pour les deux rôles | Un secret partagé réduit la configuration et chaque rôle choisit son modèle. | Une seule intégration parmi celles du sujet est fonctionnelle dans cette version. Le deuxième fournisseur est volontairement différé. |

## Sécurité et limites

- Compose ne publie le port que sur `127.0.0.1`; HTTP Basic ne chiffre pas un accès réseau. Un accès distant doit passer par un reverse proxy HTTPS.
- Le mot de passe initial est généré aléatoirement à l’exécution, ne figure ni dans l’image ni dans le dépôt, et persiste dans le dossier local `data/`. Ce dossier doit être protégé et exclu des archives de rendu.
- Le socket Docker donne au processus applicatif des pouvoirs importants sur l’hôte. Le suffixe `:ro` du montage ne rend pas les opérations de l’API Docker en lecture seule.
- Le hook bloque les outils Docker hors allowlist; le serveur MCP n’expose que quatre outils de diagnostic. Les données et journaux de conteneurs restent non fiables.
- Le filtre de données privées détecte des formats courants mais ne constitue pas une garantie de détection exhaustive.
- Le fournisseur IA reçoit les éléments autorisés du diagnostic. Ne transmettez aucun secret ou donnée personnelle.

## Déploiement et variantes

- `docker-compose.yml` est la configuration V1 utilisée par `docker compose up`.
- `docker-compose.v2.yml` surcharge le délai de collecte et fixe un plafond CPU/mémoire. La procédure de comparaison est décrite dans [`benchmark.md`](benchmark.md); aucun résultat de mesure n’est supposé.
- Le paquet de remise se crée avec `python scripts/package_pulse.py`. Il exclut les configurations locales, bases, dépendances installées et données d’exécution.

## Connexions IA

La configuration web actuelle utilise une clé OpenRouter et deux sélections de modèles. La consigne du TP demandant deux solutions IA, l’intégration d’un deuxième fournisseur avec authentification par compte personnel demeure un travail explicitement différé; cette limitation doit être dite pendant la démonstration.
