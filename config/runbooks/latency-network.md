# Latence élevée / problème réseau

## Symptômes
- Les appelants d'un service accumulent des « timeout » et des erreurs « deadline exceeded ».
- Le CPU du service n'est pas forcément anormal : le problème peut être réseau (délai, pertes de paquets).

## Vérifications
1. search_logs chez les appelants : gabarits contenant timeout / deadline.
2. get_dependencies : identifier la dépendance commune à tous les appelants en erreur.
3. query_metrics : variation anormale de net_rx sur la dépendance.

## Actions possibles (liste blanche)
- `restart_service` n'aide pas toujours pour un problème réseau : si aucun processus n'est bloqué, escalader.
