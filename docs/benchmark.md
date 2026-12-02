# Comparaison des variantes V1 et V2

La V1 est la configuration `docker-compose.yml`. La V2 est une surcharge de cette même application : collecte Docker toutes les 15 secondes au lieu de 5, plafond de 1 CPU et 768 Mo pour DockWatch. La V2 peut réduire la fréquence des appels au moteur et borne les ressources; elle peut aussi retarder jusqu’à 10 secondes la détection d’un incident. Il faut mesurer les deux variantes sur la même machine avant de revendiquer une réduction observée.

## Protocole reproductible

1. Utiliser une machine au repos comparable, la même version du dépôt, la même charge de démonstration et la même durée pour chaque variante.
2. Démarrer la V1 avec `docker compose up -d`.
3. Pendant la fenêtre de mesure, lancer le même diagnostic d’un conteneur dans l’interface et ne faire aucune autre opération lourde.
4. Depuis la racine du dépôt, échantillonner le conteneur :

   ```powershell
   python scripts/benchmark_resources.py --variant v1 --samples 12 --interval 5
   ```

5. Arrêter la V1 avec `docker compose down`, sans supprimer `data/`.
6. Démarrer la V2, refaire exactement le même scénario et échantillonner :

   ```powershell
   docker compose -f docker-compose.yml -f docker-compose.v2.yml up -d
   python scripts/benchmark_resources.py --variant v2 --samples 12 --interval 5
   ```

Les scripts écrivent leurs CSV dans `data/`, ignoré par Git et exclu du ZIP Pulse. Ils affichent le CPU moyen, la mémoire moyenne et la mémoire maximale. Les limites fixées par Compose sont des plafonds, pas des mesures de consommation.

## Résultats à relever avant le rendu

| Variante | CPU moyen | RAM moyenne | RAM maximale | Délai de collecte | Machine / date |
|---|---:|---:|---:|---:|---|
| V1 | 5,02 % | 45,9 MiB | 46,5 MiB | 5 s | Windows / Docker Engine 29.9.3 / 2026-12-02 |
| V2 | 3,19 % | 45,7 MiB | 46,2 MiB | 15 s | Windows / Docker Engine 29.9.3 / 2026-12-02 |

Mesure exploratoire réalisée avec 12 échantillons espacés de 5 secondes par variante, sur les mêmes services de démonstration et dans des projets Compose isolés. Aucun diagnostic IA ni autre charge n’a été exécuté pendant la mesure. L’échantillon CPU inclut le pic de démarrage; les résultats sont donc indicatifs et ne prouvent pas à eux seuls un gain en usage normal. Refaire le protocole avec une charge identique avant de présenter une réduction de consommation comme acquise.
