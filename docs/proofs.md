# Preuves reproductibles

Toutes les valeurs ci-dessous sont synthétiques. Ne collez jamais de vraie clé API dans une question ou dans les commandes de démonstration.

## Exécution multi-agent et visibilité

Démonstration réelle exécutée le 2026-12-02 avec le profil OpenRouter configuré dans **Réglages IA** et une démo Docker isolée. L’analyse a terminé avec succès en 31 événements. La trace montre le spécialiste, les vérifications du hook, les appels MCP `docker_list_containers`, `docker_get_container_health` et `docker_get_container_logs`, puis la synthèse de l’orchestrateur. Le conteneur synthétique `dockwatch-ai-proof-demo-crash-1` s’était arrêté volontairement avec le code 42; l’IA a confirmé la cause depuis ses journaux. Aucun conteneur n’a été redémarré, modifié ou supprimé par l’agent. Les conteneurs temporaires de démonstration ont ensuite été arrêtés et supprimés.

La requête a utilisé le fournisseur OpenRouter et lui a transmis l’inventaire visible via MCP ainsi que les données du conteneur de démonstration ciblé. Ne pas joindre de journaux complets, d’identifiants de conteneur ou de réponses contenant des données sensibles. Une trace est conservée sous le message correspondant jusqu’au rechargement de la page.

Les tests automatisés valident les décisions du hook et le filtrage des événements, mais ne remplacent pas cette démonstration réelle. Pour le rendu, joindre une capture de la trace en masquant les identifiants de conteneurs et toute information privée. Ne pas joindre de clés, de journaux complets ou de réponses contenant des données sensibles.

## Démarrage Compose sur un dépôt fraîchement extrait

Depuis la racine du projet, la commande attendue est :

```powershell
docker compose up
```

Au premier démarrage sans `APP_AUTH_PASSWORD`, l’entrée du conteneur crée un mot de passe aléatoire, l’imprime une seule fois dans la sortie Compose puis le conserve dans `data/.app_auth_password`. Cette valeur est locale, persistante et ne doit pas être copiée dans le dépôt ni dans les captures. Les démarrages suivants la réutilisent sans la réimprimer. Pour une configuration personnalisée, un `.env` local peut fournir un mot de passe d’au moins 16 caractères.

## Interface et adaptation mobile

L’interface possède des points de rupture mobile, un menu repliable avec attribut `aria-expanded`, des styles de focus clavier et une réduction des animations selon `prefers-reduced-motion`. La vérification à 390 px confirme l’absence de débordement horizontal sur la page Agents; l’ouverture du menu fonctionne et la navigation clavier affiche un contour de focus visible. Ce contrôle ciblé n’est pas une certification complète WCAG; vérifier aussi le parcours clavier de toutes les pages avant le rendu.

## Connexion IA couverte et limite du rendu

Les tests de configuration ci-dessus valident OpenRouter avec des données factices. Cette version ne propose qu’un fournisseur IA; la seconde intégration demandée par le barème est différée volontairement. Ne pas présenter les tests de configuration comme une preuve de deux fournisseurs fonctionnels.

## Refus d’une question contenant une information privée

Tests automatisés couvrant le refus HTTP 422 des secrets et données personnelles courantes (e-mail, téléphone, carte), l’absence d’écho des valeurs et l’absence de création d’une tâche agent :

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_tp_readonly.AgentSecurityTests.test_secret_question_is_rejected_without_echoing_secret tests.test_tp_readonly.AgentSecurityTests.test_personal_information_in_chat_is_rejected_without_echoing_it tests.test_tp_readonly.AgentSecurityTests.test_personal_information_in_history_is_rejected tests.test_tp_readonly.AgentSecurityTests.test_private_information_detection_covers_contact_and_payment_data -v
```

Les valeurs de test sont synthétiques; aucune requête n’est envoyée à un fournisseur IA. Le navigateur bloque et efface également un message détecté avant l’envoi. Le filtre ne peut pas garantir la détection de toutes les informations privées.

Contrôle manuel contre l’API locale :

```powershell
$body = @{ question = "Diagnostic: ANTHROPIC_API_KEY=synthetic-secret-value" } | ConvertTo-Json
try {
    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8001/api/agent/ask -ContentType "application/json" -Body $body
} catch {
    $_.Exception.Response.StatusCode
}
```

Résultat attendu : `UnprocessableEntity` (HTTP 422). Le détail de l’erreur ne contient pas la valeur détectée.

## Configuration des fournisseurs sans exposer les clés

Test automatisé avec une clé partagée factice :

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_tp_readonly.py -k test_provider_configuration_never_returns_api_keys -v
```

Ce test vérifie que les deux rôles utilisent la même clé OpenRouter, que leurs modèles restent séparés, que les indicateurs de configuration sont vrais et que la réponse ne contient aucune clé. Le stockage est signalé comme `memory_only`; la clé n’est pas écrite dans les fichiers ou la base.

Dans l’interface, saisir une clé OpenRouter unique dans **Connexion IA**, enregistrer, puis vérifier que le champ est vidé et que le statut ne révèle que la présence de la clé. Cette démonstration ne nécessite aucun appel au modèle.

## Vérification de l’interface locale

```powershell
Invoke-RestMethod http://127.0.0.1:8001/api/health
Invoke-RestMethod http://127.0.0.1:8001/api/agent/config
```

La santé doit distinguer l’inventaire/MCP en lecture seule du déploiement manuel et indiquer l’état du collecteur. La configuration publique ne renvoie que le fournisseur, le modèle, `key_configured` et `key_storage`, jamais les clés.

## Vérification du déploiement contrôlé

Les tests `test_container_deployment.py` couvrent la normalisation des noms Docker Hub, le rejet des autres registres, les ports hôte liés à `127.0.0.1`, les limites de mémoire/CPU et l’absence de volumes ou privilèges. Le test d’API vérifie aussi que le mode simulation refuse le déploiement.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_container_deployment.py -v
```

## Publication Docker Hub sans identifiants réels

Les tests de `test_docker_hub_publish.py` utilisent une archive synthétique, des identifiants factices et des commandes Docker simulées. Ils vérifient l’échappement des chemins ZIP, le renommage des images Compose, l’exigence de confirmation et l’absence du jeton dans la réponse. Aucun build ou push réel n’est lancé :

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_docker_hub_publish.py -v
```

Ces tests vérifient le parcours de publication, mais ne publient pas une image réelle. Après publication de DockWatch, compléter ici les informations suivantes et vérifier le pull depuis une machine ou un environnement sans image locale :

```text
Référentiel Docker Hub : À compléter après publication
Tag publié : À compléter
Commande vérifiée : docker pull <namespace>/<repository>:<tag>
```

Le nom du référentiel Docker Hub et les identifiants de publication doivent être fournis par le propriétaire. Ne mettez jamais un jeton dans le dépôt ou le ZIP Pulse.

## Préparation du ZIP Pulse

Le script suivant crée `dist/5GPT_Project.zip` et exclut le fichier `.env`, les bases locales, `data/`, les environnements virtuels, `node_modules` et les fichiers de clés courants :

```powershell
python scripts/package_pulse.py
```

Avant le dépôt, ouvrir l’archive et vérifier qu’elle contient les sources, `Dockerfile`, les fichiers Compose, les instructions, les décisions d’architecture, les preuves et les deux skills. Le ZIP ne publie pas l’image Docker Hub à votre place; renseigner l’identifiant réel de l’image dans ce document.

## Notifications Discord

Configurer un webhook de salon dans `DISCORD_WEBHOOK_URL` (par exemple dans `.env` pour Compose), puis recréer le service DockWatch. `GET /api/health` expose `discord.status` (`ready`, `disabled` ou `invalid_configuration`), l’état du dernier envoi et une erreur réseau/HTTP expurgée; l’URL n’est jamais renvoyée.

Une transition inattendue d’un conteneur `running` vers `exited` ou `dead` déclenche une notification. Le test unitaire ci-dessous utilise un faux URL et un transport HTTP simulé; aucun message Discord réel n’est envoyé :

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_discord_webhook.py -v
```

Le payload désactive les mentions Discord, n’inclut pas les journaux et n’envoie que le nom, l’état, le type d’incident et les informations de sortie/OOM disponibles. L’envoi échoué est signalé dans la santé et les journaux applicatifs sans révéler le jeton du webhook.

## Vérification MCP et tests

Les tests vérifient que MCP expose uniquement `list_containers`, `get_container_logs`, `get_container_stats` et `get_container_health`, et que les routes de démonstration en écriture ne sont pas enregistrées. `get_container_health` retourne le statut healthcheck et la politique de redémarrage sans exposer les variables d’environnement ni les sorties détaillées du healthcheck.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node --check agents/pi_agent.mjs
node --check agents/pi_readonly_hook.mjs
npm audit --omit=dev
docker compose config --quiet
```
