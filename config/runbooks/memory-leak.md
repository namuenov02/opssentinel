# Fuite mémoire / mémoire proche de la limite (OOM)

## Symptômes
- La mémoire du conteneur augmente régulièrement (tendance positive), sans redescendre.
- Événements Docker `oom` ou `die` avec le code 137 ; redémarrages répétés.
- Les appelants voient des erreurs de connexion pendant les redémarrages.

## Vérifications
1. query_metrics sur le service : `memory.trend_per_min` positif et `z` élevé.
2. recent_changes : présence d'événements `oom` / `die`.
3. search_logs : messages « out of memory », « heap », « cache ».

## Actions possibles (liste blanche)
- `restart_service` : libère la mémoire immédiatement (solution de court terme).
- Augmenter la limite mémoire n'est PAS dans config/allowed_actions.yaml : à proposer à l'humain dans la justification, jamais comme action.
La vraie correction (bug de cache, fuite) relève de l'équipe de développement.
