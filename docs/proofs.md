# Preuves reproductibles

Toutes les valeurs ci-dessous sont synthétiques. Ne collez jamais de vraie clé API dans une question ou dans les commandes de démonstration.

## Refus d’une question contenant un secret

Test automatisé couvrant le refus HTTP 422, l’absence d’écho du jeton et l’absence de création d’une tâche agent :

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_tp_readonly.py -k test_secret_question_is_rejected_without_echoing_secret -v
```

Le jeton de test est fabriqué en mémoire par le test (`sk-ant-` suivi de caractères factices); aucune requête n’est envoyée à un fournisseur IA.

Contrôle manuel contre l’API locale :

```powershell
$body = @{ question = "Diagnostic ANTHROPIC_API_KEY" } | ConvertTo-Json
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
