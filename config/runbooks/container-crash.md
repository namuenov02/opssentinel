# Conteneur arrêté ou qui redémarre en boucle

## Symptômes
- Événements Docker `die`, `kill`, `stop` ; le service disparaît des métriques.
- Chute brutale du trafic réseau reçu (net_rx) du service.
- Erreurs « connection refused » chez les appelants.

## Vérifications
1. recent_changes : séquence des événements et code de sortie (137 = tué, souvent OOM ; 1 = erreur applicative).
2. search_logs : dernières lignes avant l'arrêt.
3. get_dependencies : quels services sont impactés en cascade.

## Actions possibles (liste blanche)
- `restart_service` si le conteneur est arrêté ou bloqué et que la cause n'est pas une mauvaise configuration.
