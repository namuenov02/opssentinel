# Disque bientôt plein

## Symptômes
- Le taux d'occupation du disque augmente régulièrement (prévision de saturation).
- Erreurs « no space left on device » dans les logs.

## Vérifications
1. Quelle croissance par minute, et dans combien de temps la saturation est prévue.
2. search_logs : écritures massives, fichiers temporaires, journaux non tournés.

## Actions possibles (liste blanche)
- `prune_unused_images` (cible `host`) : supprime les images Docker inutilisées et libère de l'espace disque.
- Nettoyer les fichiers temporaires d'un service n'est pas (encore) dans config/allowed_actions.yaml : le signaler à l'humain.
