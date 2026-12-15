# Taux d'erreurs élevé dans les logs

## Symptômes
- Hausse soudaine des lignes d'erreur (error, exception, timeout, refused) d'un service.
- Les services qui l'appellent signalent aussi des erreurs : remonter la chaîne des dépendances.

## Vérifications
1. search_logs sur le service : `errors_now` très supérieur à `errors_before`, gabarits nouveaux.
2. get_dependencies : si le service appelle une dépendance elle-même en erreur, la cause est plus bas.
3. recent_changes : un redémarrage ou une nouvelle image juste avant le début des erreurs est un suspect majeur.

## Actions possibles (liste blanche)
- `restart_service` si le processus est bloqué (erreurs continues, CPU anormal).
- Aucune action si les erreurs viennent d'une dépendance externe : escalader à un humain.
