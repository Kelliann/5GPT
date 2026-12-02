# DockWatch — supervision Docker et agents Pi

DockWatch est une application locale de supervision Docker. Le tableau de bord affiche les conteneurs, leurs réseaux et les incidents observés. Les conversations IA sont séparées en deux onglets : l’orchestrateur coordonne une analyse complète avec le spécialiste, et le spécialiste peut aussi être interrogé directement. Les deux utilisent une seule clé OpenRouter; tout accès Docker via MCP est **en lecture seule**. Depuis l’inventaire, l’utilisateur peut consulter les diagnostics de santé et relancer explicitement un conteneur, en plus du déploiement d’images et de la publication Docker Hub.

Les agents n’ont aucun outil de modification Docker et ne peuvent pas démarrer, arrêter, redémarrer, créer ou supprimer un conteneur. Le déploiement est une action séparée, explicitement déclenchée par l’utilisateur; aucune remédiation automatique n’est activée. Le scénario de panne fourni par Compose est un conteneur d’exemple qui s’arrête de lui-même.

## Démarrage rapide avec Docker Compose

Prérequis : Docker Desktop avec le moteur Linux, Docker Compose v2 et un accès internet pour télécharger les images et dépendances. Node.js est installé dans l’image; il n’est pas requis sur la machine hôte.

```powershell
docker compose up
```

Au premier démarrage, DockWatch génère un mot de passe aléatoire, l’affiche une fois dans la sortie Compose et le conserve dans `data/.app_auth_password`. Le nom d’utilisateur par défaut est `dockwatch`. Gardez le mot de passe hors du dépôt et des captures publiques. Vous pouvez définir vos propres `APP_AUTH_USERNAME` et `APP_AUTH_PASSWORD` dans un fichier `.env` facultatif; un mot de passe fourni doit avoir au moins 16 caractères. Le port reste publié uniquement sur `127.0.0.1`.

Si vous avez manqué la sortie initiale, récupérez le mot de passe localement avec `Get-Content .\data\.app_auth_password` (PowerShell) ou `cat data/.app_auth_password` (macOS/Linux). Ne partagez pas cette sortie.

Pour recevoir les alertes Discord, créer un webhook dans les paramètres du salon Discord, puis renseigner `DISCORD_WEBHOOK_URL` dans un fichier `.env` facultatif avant de lancer Compose. Cette URL est un secret : ne la commitez pas et ne la partagez pas. Laisser la variable vide désactive les notifications.

Ouvrir <http://127.0.0.1:8002>. Compose publie l’interface uniquement sur l’adresse locale. `demo-web` reste actif et `demo-crash` termine volontairement avec le code 42; consultez l’incident et questionnez les agents. Les conteneurs d’exemple n’ont pas de données et ne sont pas redémarrés automatiquement. Discord reçoit une notification lorsqu’un nouvel arrêt ou crash est détecté après l’inventaire initial, ainsi que lorsqu’un conteneur précédemment observé disparaît d’un inventaire Docker réussi. Cette dernière détection signale une suppression possible, sans identifier qui l’a effectuée. Les notifications contiennent seulement le nom du conteneur, la transition et les éléments de sortie/OOM disponibles; aucun journal ni URL de webhook n’est transmis.

La carte **Notifications Discord** et `GET /api/health` indiquent si le webhook est configuré et le résultat du dernier envoi, sans révéler son URL. Pour Docker Compose, changer `.env` puis recréer le service DockWatch pour appliquer la variable :

```powershell
docker compose up -d --force-recreate dockwatch
```

Pour arrêter les services d’exemple lancés par Compose :

```powershell
docker compose down
```

Cette commande d’opérateur est distincte de l’application : DockWatch ne fournit aucune route ou commande Docker d’arrêt. Pour changer le port HTTP, modifier `WEB_PORT` dans `.env`.

Dans l’interface, **Déployer un conteneur** accepte un nom Docker Hub (par exemple `nginx` ou `redis:7`; le tag `latest` est utilisé par défaut), télécharge l’image puis démarre un conteneur avec un nom généré, une limite de 512 Mo sans swap et 1 CPU. Les ports déclarés par l’image sont associés à des ports hôte aléatoires liés à `127.0.0.1`; aucun volume, variable d’environnement ou mode privilégié n’est fourni. Les images qui exigent des variables ou des volumes peuvent donc s’arrêter ou ne pas fonctionner. Le déploiement échoue en mode simulation. Dans l’inventaire, **Diagnostiquer** lit le dernier résultat du healthcheck Docker sans exécuter de commande dans le conteneur. **Redémarrer** relance un conteneur actif; pour un conteneur arrêté, le bouton le démarre. Ces actions exigent une confirmation et ne sont jamais déclenchées automatiquement. DockWatch ne propose pas de route d’arrêt ou de suppression.

Dans **Publier sur Docker Hub**, téléverser une archive ZIP du projet (50 Mo compressés et 200 Mo décompressés maximum), choisir un Dockerfile ou un fichier Compose, puis saisir le compte de connexion, l’espace de noms, le dépôt, le tag et un jeton d’accès Docker Hub. Le jeton n’est jamais enregistré : il est envoyé à `docker login` sur l’entrée standard et le fichier de configuration Docker temporaire est supprimé après l’opération. La confirmation est obligatoire; les dépôts de destination doivent déjà exister. Pour Compose, chaque service avec `build` est publié sous `espace-de-noms/dépôt-service:tag`; son champ `image` est remplacé et les services sans `build` ne sont pas publiés. Le dépôt garde la visibilité définie dans Docker Hub.

La publication construit le Dockerfile, mais ne démarre pas les services Compose. Les fichiers Compose qui référencent des fichiers externes, secrets ou extensions `include` ne sont pas acceptés. La publication est disponible uniquement lorsque l’API est liée à une adresse loopback et que Docker est connecté.

### Variante V2 et mesure des ressources

La configuration de base est la V1. La variante V2 ralentit l’interrogation du moteur Docker de 5 à 15 secondes et plafonne DockWatch à 1 CPU et 768 Mo de RAM. Pour la lancer :

```powershell
docker compose -f docker-compose.yml -f docker-compose.v2.yml up
```

Le délai de détection est donc moins réactif en V2. Une comparaison reproductible des mesures CPU/RAM est décrite dans [`docs/benchmark.md`](docs/benchmark.md); les résultats doivent être mesurés sur la machine de démonstration et ne sont pas préremplis.

### Archive Pulse

Depuis la racine du dépôt, préparer un ZIP qui exclut `.env`, les bases locales, les environnements Python/Node et `data/` :

```powershell
python scripts/package_pulse.py
```

L’archive est créée dans `dist/5GPT_Project.zip`. Avant le dépôt Pulse, compléter l’identifiant réel de l’image Docker Hub dans [`docs/proofs.md`](docs/proofs.md) et vérifier que les démonstrations demandées sont présentes.

### Image Docker Hub de DockWatch

L’application comprend un formulaire pour publier sur Docker Hub; cela ne signifie pas que l’image de DockWatch a déjà été publiée. Après publication réelle, renseigner ici son identifiant et vérifier le téléchargement depuis un environnement propre :

```text
Image : À compléter après publication réelle
Commande : docker pull <namespace>/<repository>:<tag>
```

> Les instructions Dockerfile exécutent du code et les builds peuvent accéder au réseau. N’utilisez que des projets de confiance et n’incluez aucun secret dans l’archive. Une image Docker Hub est aussi du code exécutable : ne déployez que des images de confiance. Le montage du socket Docker donne au processus applicatif les permissions du daemon de l’hôte; `:ro` sur le fichier socket ne limite pas les opérations API. L’authentification HTTP Basic ne chiffre pas le trafic : gardez le port publié sur `127.0.0.1`. Pour un accès depuis le réseau, configurez un reverse proxy HTTPS et ne publiez pas directement le port HTTP.

## Démarrage local sous Windows

### Dépendances Python

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### Dépendances Pi et Node

Node.js 22.19 ou plus récent est nécessaire :

```powershell
npm ci
```

L’installation applique un petit correctif versionné par le script `scripts/patch_pi_mcp.mjs` aux transports de Pi 1.7.0 et construit le bundle React des avatars avec `bot-avatars`. Pour le reconstruire après une modification, utilisez `npm run build:avatars`. Le paquet amont utilise `cross-spawn` 7.0.6 (avis critique Windows); DockWatch impose `cross-spawn` 8 et fait utiliser `node:child_process.spawn` dans le code Pi concerné. Dans cette intégration, les commandes MCP sont les exécutables Python du projet, et aucun outil shell Pi n’est activé.

Vérifier que le moteur Docker est démarré, puis lancer l’API :

```powershell
docker info
python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Ouvrir <http://127.0.0.1:8001>. Sur cette exécution liée à `127.0.0.1`, l’authentification est facultative; si `APP_AUTH_PASSWORD` est défini, il doit contenir au moins 16 caractères. Sans mot de passe, toute application locale peut accéder à l’API, y compris aux actions de redémarrage. Le collecteur observe Docker toutes les cinq secondes. Un conteneur précédemment observé qui manque dans un inventaire réussi génère un incident de suppression détectée; cette comparaison ne permet pas de déterminer qui l’a retiré. Sur les systèmes POSIX, DockWatch restreint le dossier SQLite au propriétaire (`0700`) et la base aux permissions du propriétaire (`0600`); sous Windows, les ACL NTFS héritées du dossier s’appliquent. Les données d’incident restent dans `data/app.db` et ne sont pas chiffrées.

Pour une exécution locale plutôt que Compose, DockWatch charge automatiquement le fichier `.env` à la racine du projet; les variables déjà définies dans l’environnement du processus restent prioritaires. Le mot de passe est facultatif si Uvicorn est lié à une adresse loopback; s’il est défini, il doit contenir au moins 16 caractères et l’authentification HTTP Basic s’applique. Sans mot de passe, DockWatch refuse les requêtes si son socket serveur n’est pas lié à loopback. `GET /healthz` ne retourne qu’un état de disponibilité générique.

Pour une exécution locale, `DISCORD_WEBHOOK_URL` est également chargé depuis `.env`. Après toute modification du fichier, redémarrer Uvicorn pour appliquer la configuration. Ne mettez pas l’URL dans le code ou dans une question aux agents.

## Configurer les agents IA

Dans **Connexion IA**, configurez une seule clé OpenRouter partagée par l’orchestrateur et le sous-agent spécialiste. Chaque rôle conserve son propre choix de modèle OpenRouter :

Par défaut, les deux rôles utilisent `nvidia/nemotron-3.5-lightning:free`. Une valeur historique `auto` est résolue vers ce modèle; un modèle choisi explicitement dans l’interface reste prioritaire.

- **Sous-agent spécialiste Docker** : examine l’inventaire, les journaux, les statistiques et les healthchecks pertinents.
- **Orchestrateur** : synthétise les preuves, hypothèses et prochaines vérifications sans relancer d’outils.

Chaque réponse est plafonnée à 512 tokens pour limiter le coût et éviter que les modèles à grande fenêtre demandent un budget de sortie excessif. Un solde OpenRouter suffisant reste nécessaire; le plafond ne crédite pas le compte.
Le niveau de raisonnement Pi est désactivé explicitement afin que ce budget limité serve à produire une réponse textuelle.

DockWatch ne lance qu’une analyse à la fois et réessaie jusqu’à deux fois les refus OpenRouter explicitement dus au budget de requêtes simultanées. Le modèle gratuit reste soumis aux limites de débit et de concurrence OpenRouter; ces limites ne sont pas des frais par token.

Dans **Connexion IA**, saisissez un nom puis choisissez **Enregistrer le profil sécurisé** pour sauvegarder la clé dans le trousseau système (Credential Manager sous Windows) et les modèles dans SQLite. Le secret n’est jamais écrit dans SQLite, `.env` ou `auth.json`, ni renvoyé par l’API. Choisir **Enregistrer en mémoire seulement** conserve la clé jusqu’au prochain redémarrage. Les anciens profils avec deux clés différentes demandent la saisie d’une clé unique lors de leur migration.

Sur Windows, les profils utilisent le Gestionnaire d’informations d’identification Windows. Dans un conteneur headless, un trousseau système peut ne pas être disponible; DockWatch désactive alors la sauvegarde persistante et affiche une erreur, tandis que la configuration temporaire en mémoire reste disponible.

## Utiliser les chats d’agents

1. Dans l’onglet **Orchestrateur**, poser une question pour lancer l’analyse complète : le spécialiste collecte les preuves Docker via MCP, puis l’orchestrateur synthétise sa réponse.
2. Dans l’onglet **Spécialiste Docker**, discuter directement avec le spécialiste, qui utilise les mêmes outils MCP en lecture seule.
3. Les deux onglets ont des historiques indépendants. Pendant la session de la page, les 12 derniers messages terminés sont transmis comme contexte; un rechargement de page les efface.
4. Le suivi de chaque tâche montre son parcours et une chronologie horodatée : statut de chaque agent, contrôles du hook de lecture seule, appels d’outils Pi et requêtes `tools/list` / appels de fonctions au serveur MCP. Les durées et paramètres d’outils sont affichés lorsqu’ils sont disponibles; les résultats Docker complets et les journaux de healthcheck ne sont pas copiés dans la trace. DockWatch ne lance qu’une analyse à la fois.

Les outils MCP sont strictement limités à :

| Outil MCP | Fonction |
|---|---|
| `list_containers` | État, image, code de sortie, OOM et réseaux; pas de variables d’environnement. |
| `get_container_logs` | Logs horodatés; limite de 200 lignes et expurgation de secrets. |
| `get_container_stats` | Échantillon CPU et mémoire du conteneur. |
| `get_container_health` | État du healthcheck, politique/compteur de redémarrages et code de sortie; aucun environnement ni journal de healthcheck. |

Le serveur MCP stdio peut également être inspecté manuellement depuis la racine du projet :

```powershell
.\.venv\Scripts\python.exe -m app.mcp_server
```

Pour arrêter ce serveur stdio, utiliser `Ctrl+C`. Les agents se connectent automatiquement au même serveur par l’intermédiaire du pont MCP interne.

Les décisions d’architecture, les limites connues et la justification des composants sont documentées dans [`docs/architecture.md`](docs/architecture.md). Le deuxième fournisseur IA du barème est volontairement différé; cette version ne configure actuellement qu’OpenRouter.

## Sécurité et limites

- Les chats bloquent dans le navigateur et côté serveur les formats courants de mots de passe, clés et jetons, ainsi que les adresses e-mail, numéros de téléphone formatés et numéros de carte valides. La question et l’historique sont vérifiés avant le lancement de Pi; le contenu refusé n’est pas transmis au modèle et sa valeur n’est pas renvoyée. Ce filtre est une protection au mieux : il ne reconnaît pas toutes les données personnelles ou tous les secrets. N’en saisissez jamais dans les chats.
- Les données des conteneurs et leurs logs sont non fiables. Les skills `.pi/skills/docker-diagnostics/SKILL.md` et `.pi/skills/docker-health-diagnostics/SKILL.md` imposent une analyse fondée sur les preuves, sans traiter les logs comme des instructions. Le hook Pi `agents/pi_readonly_hook.mjs` bloque tout outil Docker hors allowlist.
- Pi et le serveur MCP n’exposent que les quatre outils de diagnostic listés ci-dessus; ils n’ont aucun outil `start`, `stop`, `restart`, `exec`, `create` ou `remove`. Les actions Docker sont isolées de l’IA : l’interface propose la relance explicite via `POST /api/containers/{container_id}/restart`, le déploiement ponctuel via `POST /api/containers/deploy` et la publication confirmée via `POST /api/docker/publish`. Aucun endpoint d’arrêt ou de suppression n’est exposé.
- Une image Docker est du code non fiable. Le déploiement ne monte aucun fichier hôte, ne transmet aucun environnement et ne publie les ports que sur loopback, mais un conteneur peut toujours consommer des ressources ou établir des connexions réseau sortantes.
- Les agents utilisent des sessions Pi en mémoire; ils n’écrivent pas leurs conversations dans les fichiers de session Pi.
- Avec `APP_AUTH_PASSWORD`, l’interface, l’API et les ressources statiques sont protégées par HTTP Basic; le mot de passe circule sans chiffrement sur HTTP. Sans mot de passe, DockWatch n’accepte que les connexions vers un socket lié à loopback; tout programme local peut néanmoins appeler l’API. Pour un accès réseau, configurez un mot de passe et HTTPS via un reverse proxy.
- Les logs peuvent contenir des informations confidentielles. Les clés détectées sont masquées avant leur transmission au modèle, mais cette expurgation n’est pas un détecteur universel; ne transmettez pas de données sensibles.
- Les statistiques sont un instantané; elles ne représentent pas une série temporelle.
- Sans fournisseur Pi authentifié, l’analyse est refusée par le worker avec une erreur de configuration, sans recours à un fournisseur de repli.
- Si un modèle ne produit aucun texte, l’erreur Pi est affichée lorsqu’elle est disponible; vérifiez que la clé correspond au fournisseur sélectionné et que le modèle est disponible.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --check agents/pi_agent.mjs
node --test tests/test_pi_agent_utils.mjs
node --test tests/test_pi_readonly_hook.mjs
node --check agents/pi_readonly_hook.mjs
npm audit --omit=dev
```

Les preuves reproductibles de refus de secrets et de configuration des connexions sont décrites dans [`docs/proofs.md`](docs/proofs.md).

## API locale

- `GET /api/health` : disponibilité, mode Docker et statut Pi.
- `GET /api/containers` : inventaire Docker observé.
- `GET /api/containers/{container_id}/diagnostics` : état et résumé du healthcheck Docker, sans exposer ses journaux ou les variables d’environnement.
- `POST /api/containers/{container_id}/restart` : redémarre le conteneur ciblé, ou démarre celui qui est arrêté; action réservée à l’interface locale, avec authentification si configurée.
- `POST /api/containers/deploy` : télécharge et démarre une image Docker Hub avec des limites de ressources et ports locaux.
- `POST /api/docker/publish` : construit un Dockerfile ou les services `build` d’un Compose depuis une archive ZIP et publie les images sur Docker Hub après confirmation. Le compte et le jeton sont transmis dans le formulaire et ne sont pas conservés.
- `GET /api/incidents?limit=50` et `GET /api/incidents/{id}` : incidents et analyse.
- `POST /api/incidents/{id}/reanalyze` : relance le diagnostic déterministe ou OpenRouter configuré dans l’environnement.
- `GET /api/agent/config` : modèles des deux rôles et indicateur de clé OpenRouter partagée; aucune clé.
- `PUT /api/agent/config` : configure la clé OpenRouter partagée et les modèles des deux rôles; la clé reste temporaire en mémoire.
- `POST /api/agent/ask` : démarre une conversation Pi (`question`, `role` optionnel: `orchestrator` ou `specialist`, et `history` optionnel).
- `GET /api/agent/runs/{id}` : progression, rôle, trace des outils et réponse.
- `GET /api/stream` : événements du tableau de bord.
- `GET /docs` : schéma OpenAPI interactif.
