# Revue de sécurité — DockWatch

## Contrôles en place

- L’API écoute par défaut sur `127.0.0.1`; Compose publie le service sur l’interface de loopback.
- L’inventaire périodique et MCP sont en lecture seule. L’API expose deux écritures explicites et distinctes : `POST /api/containers/deploy` démarre une image Docker Hub; `POST /api/docker/publish` construit et publie un projet après confirmation. Elle n’expose aucun arrêt/redémarrage/suppression. La santé distingue `docker.read_only: false`, `docker.inventory_read_only: true` et `mcp.read_only: true`.
- L’orchestrateur et le spécialiste Pi ne reçoivent aucun outil d’écriture ou shell. `agents/pi_readonly_hook.mjs` bloque les outils Docker hors allowlist.
- Le serveur MCP ne publie que `list_containers`, `get_container_logs`, `get_container_stats` et `get_container_health`. Les IDs sont validés, les logs sont bornés, les sorties sensibles sont expurgées par motifs et le healthcheck ne révèle ni environnement ni sortie détaillée.
- Le déploiement n’accepte que des références Docker Hub, utilise un nom généré, limite le conteneur à 512 Mo et 1 CPU et lie les ports publiés à des ports aléatoires de `127.0.0.1`. Il ne passe ni volumes, ni environnement, ni privilèges, ni politique de redémarrage.
- La publication d’images est désactivée en simulation et lorsque l’API n’est pas liée à loopback; les requêtes navigateur cross-origin sont refusées. Elle exige une confirmation, limite et valide l’archive ZIP (chemins, liens symboliques, nombre et taille des fichiers), n’accepte que des contextes Compose locaux dans l’archive et ne démarre aucun service Compose.
- Le jeton Docker Hub n’est ni renvoyé ni sauvegardé. Il est transmis à `docker login` sur l’entrée standard; les builds et pushes utilisent un `DOCKER_CONFIG` temporaire supprimé après la commande. Les commandes sont lancées sans shell et les variables d’environnement de l’application ne sont pas transmises au build.
- Le serveur refuse côté API les questions qui correspondent aux motifs courants de secrets, avant la création du processus Pi. Les messages d’erreur ne reprennent pas la valeur.
- L’unique clé OpenRouter fournie par le formulaire ne figure pas dans les réponses API ni dans SQLite. Les profils persistants la stockent une seule fois dans le trousseau du système via `keyring`; la base conserve seulement les noms, modèles et indicateurs de présence. Le mode temporaire en mémoire reste disponible.
- Le secret JSON de chaque profil est stocké via le trousseau du système sous un identifiant dérivé du nom; SQLite ne conserve que les paramètres non secrets et des indicateurs de présence. Les backends de trousseau absents ou en clair sont refusés.
- L’historique Pi de ces analyses utilise des sessions en mémoire.
- Les conteneurs Compose d’exemple sont jetables; `demo-crash` termine avec un code non nul à des fins d’observation.
- `cross-spawn` est verrouillé sur 8.0.0. Le script `scripts/patch_pi_mcp.mjs` vérifie la version exacte du paquet Pi et remplace les appels aux transports concernés par `node:child_process.spawn`, qui n’exécute pas de shim batch Windows. Vérifier ce correctif avant de mettre à jour Pi.

## Risques résiduels

- Le socket Docker donne au processus applicatif la capacité d’appeler le daemon avec les permissions de l’hôte. Le montage Compose en lecture seule n’est **pas** une barrière d’autorisation des opérations API Docker. Les routes de déploiement/publication non authentifiées rendent cette capacité utilisable par un opérateur local : garder l’application sur loopback, ne pas exposer son port et ne pas considérer les limites d’exécution comme une frontière de sécurité du daemon.
- Un Dockerfile exécute du code arbitraire pendant le build et peut accéder au réseau ou divulguer les fichiers présents dans son contexte. N’envoyer que des projets de confiance, retirer les secrets des archives et révoquer le jeton Docker Hub après usage si nécessaire. Un processus local du même compte peut aussi lire la mémoire ou les fichiers temporaires du serveur pendant l’opération.
- Une publication envoie les images vers Docker Hub et peut être difficile à annuler une fois tirées par d’autres. L’utilisateur doit confirmer l’action; les dépôts et leur visibilité sont gérés séparément dans Docker Hub.
- Une image Docker Hub est du code tiers exécutable. Les limites de mémoire/CPU, l’absence de montage et l’association des ports à loopback réduisent l’exposition, mais ne neutralisent pas une image malveillante ni ses connexions réseau sortantes. Déployer uniquement des images de confiance.
- Les champs de conteneur et les logs sont non fiables. Les secrets connus sont filtrés, mais aucune expression régulière ne garantit la détection de chaque format propriétaire. Ne pas saisir ou collecter de secrets.
- Les noms d’image/conteneur et l’inventaire sont visibles par l’API locale. L’application n’a pas d’authentification; ne pas exposer le port publiquement ni sur un réseau de confiance partagée.
- Les appels Pi transmettent les questions et les preuves Docker au fournisseur sélectionné. Vérifier la politique de données du fournisseur et obtenir les autorisations requises.
- Le trousseau du système protège les profils au niveau du compte utilisateur, mais tout processus exécuté sous ce même compte peut demander leur lecture. Les clés actives sont également présentes en mémoire dans le processus DockWatch. Supprimer un profil ou révoquer ses clés auprès du fournisseur lorsqu’elles ne sont plus nécessaires.
- Les deux rôles partagent la même clé OpenRouter, mais leurs modèles restent configurables séparément. Chaque réponse est limitée à 512 tokens; ce plafond réduit le budget demandé, sans garantir que le solde OpenRouter est suffisant.
- Le patch Pi désactive les comportements `cross-spawn` spécifiques à Windows dans les chemins internes concernés. Les outils internes ciblés n’exposent pas de shell et l’application utilise seulement des exécutables Python; réévaluer ce compromis avant d’ajouter des commandes MCP `.cmd`.

## Vérifications conseillées avant présentation

1. Exécuter `python -m unittest discover -s tests -v` et `npm audit --omit=dev`.
2. Vérifier `GET /api/health` : collecte et MCP en lecture seule, déploiement utilisateur activé en mode réel et remédiation automatique désactivée.
3. Vérifier `GET /api/agent/config` et `GET /api/agent/profiles` : aucune clé API ni valeur secrète n’est renvoyée.
4. Envoyer une fausse valeur de test au endpoint `/api/agent/ask` et vérifier la réponse 422 ainsi que l’absence de la valeur.
5. Inspecter le résultat MCP `list_tools` et confirmer les quatre outils en lecture; vérifier la validation Docker Hub, les limites du déploiement et les tests de l’archive/publication.
6. Vérifier le port local et l’absence d’exposition réseau en lançant Compose.
7. Ne jamais utiliser un secret réel pour une capture d’écran ou une preuve de test.

Les limites Docker Desktop, le contenu exact des données fournies au modèle et les quotas d’abonnement doivent être vérifiés dans l’environnement de démonstration.
