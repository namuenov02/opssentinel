# Décisions de conception

Chaque décision indique le problème, les options étudiées, le choix et ses limites. Les tests cités
sont dans `tests/` et tournent dans la CI.

## D1. Authentification : dans FastAPI, sans Django ni Flask

**Problème.** Avant cette version, n'importe qui pouvant ouvrir l'interface approuvait et exécutait une
action en tapant le nom de son choix. Aucune responsabilité, aucun contrôle : c'est contraire à l'esprit
du cahier (validation humaine traçable). Il faut des comptes, un administrateur, des rôles, et que
l'identité de l'approbateur vienne de la connexion, jamais d'un champ libre.

| Option | Ce qu'elle apporte | Ce qu'elle coûte ici |
|---|---|---|
| Django (`django.contrib.auth`, admin) | comptes, admin, sessions et CSRF intégrés | un deuxième framework web à côté de FastAPI : soit réécrire l'API, les contrats et l'interface (plus de 200 tests à reprendre), soit deux serveurs avec deux bases de comptes et deux sessions à garder cohérentes. Son panneau d'admin ne connaît ni les propositions ni le garde-fou. |
| Flask (Flask-Login, Flask-WTF) | gestion de session et formulaires | même problème de deuxième framework ; Flask-Login ne gère que la session : hachage, rôles, limitation des tentatives restent à assembler. |
| Fournisseur d'identité (Keycloak, OIDC) | SSO, double facteur, standard en entreprise | un service de plus à déployer et à sécuriser, disproportionné pour un outil d'équipe en local. L'architecture permet de le brancher plus tard (une seule fonction : `Auth.principal`). |
| Jetons JWT sans état | pas de stockage côté serveur | révocation impossible sans liste noire : un compte désactivé resterait valide jusqu'à l'expiration du jeton. |
| **FastAPI + bibliothèque standard (retenu)** | FastAPI prévoit l'authentification par son système de dépendances ; aucune nouvelle dépendance, une seule base, un seul processus | le code de sécurité est à nous : il est donc testé (22 tests dans `tests/test_auth.py`) et suit les recommandations OWASP ci-dessous. |

**Ce qui est en place.**

| Point | Choix | Pourquoi |
|---|---|---|
| Mots de passe | scrypt, N=2^17, r=8, p=1, sel aléatoire, paramètres stockés avec le hachage ; 12 caractères minimum | réglage recommandé par OWASP quand Argon2id n'est pas disponible ; scrypt est dans `hashlib` |
| Sessions | jeton aléatoire de 256 bits ; seule son empreinte SHA-256 est en base ; 8 heures | une fuite de la base ne donne pas de session valide ; révocation immédiate |
| Cookie | `HttpOnly`, `SameSite=Strict`, `Secure` derrière HTTPS | inaccessible au JavaScript, jamais envoyé par un autre site |
| CSRF | jeton de synchronisation lié à la session, exigé dans l'en-tête `X-CSRF-Token` pour toute modification | défense recommandée par OWASP, en plus de `SameSite` |
| Force brute | 5 échecs en 15 minutes pour un compte depuis une adresse : blocage 15 minutes (HTTP 429) | ralentit le test de mots de passe |
| Comptes inconnus | même calcul de hachage qu'un compte existant | le temps de réponse ne révèle pas quels comptes existent |
| Révocation | déconnexion, changement de mot de passe ou de rôle, désactivation : sessions fermées aussitôt | un accès retiré l'est vraiment |
| Rôles | `admin`, `operator`, `viewer`, et le rôle de service `agent` (jeton) | moindre privilège ; un viewer ne voit aucun bouton d'action et l'API le refuse aussi |
| Séparation des tâches | le jeton des agents publie et propose, mais ne lit ni ne décide | un agent compromis ou un LLM manipulé ne peut pas s'approuver lui-même |
| Garde-fous d'administration | un admin ne peut pas se retirer ses droits ni désactiver le dernier admin actif | pas de verrouillage accidentel |
| Interface | politique CSP stricte (`script-src 'self'`), aucun `innerHTML` | un texte venant des logs ou du LLM ne peut pas devenir du code dans la page |
| Traçabilité | connexions, échecs, blocages, déconnexions et changements de compte dans le journal d'audit | qui a fait quoi, et quand |

**Limites.** Pas de double facteur ni de SSO. Pas de réinitialisation par e-mail : l'admin réinitialise.
En production : HTTPS via un proxy inverse avec `OPSSENTINEL_COOKIE_SECURE=true`, et transmission de
l'adresse réelle du client (`uvicorn --proxy-headers`) pour que la limitation des tentatives ne voie pas
tous les clients derrière la même adresse. Chaque connexion calcule un scrypt d'environ 128 Mio de
mémoire : acceptable pour un outil d'équipe, à surveiller avec beaucoup d'utilisateurs simultanés.

## D2. L'exécuteur est un service séparé

**Problème.** Le cahier exige que seul l'exécuteur dispose de droits d'action. Dans la version
précédente, le mode réel montait le socket Docker dans le conteneur de l'API. Or l'accès au socket Docker
équivaut à un accès administrateur à la machine : quiconque compromettait l'API, exposée au navigateur,
prenait le contrôle de l'hôte.

**Choix.** L'exécuteur (`src/opssentinel/actuator/service.py`) est un service FastAPI à part :

- il est le seul conteneur à recevoir le socket Docker (`docker-compose.real.yml`) ;
- il ne publie aucun port, n'expose pas de documentation, et exige son propre jeton
  (`OPSSENTINEL_ACTUATOR_TOKEN`, comparé en temps constant) ;
- il revérifie lui-même la liste blanche, les paramètres et les limites horaires : même une API
  compromise ne ferait exécuter qu'une action autorisée et bornée ;
- il exécute la commande sans shell (liste d'arguments), une action à la fois, puis contrôle le retour à
  la normale dans Prometheus ;
- l'API refuse de démarrer si l'exécution réelle est demandée sans exécuteur séparé : l'erreur de
  configuration se voit au démarrage, pas pendant un incident.

**En cas de panne de l'exécuteur.** Connexion refusée : rien n'a tourné, la proposition reste approuvée
et peut être relancée (HTTP 503). Délai dépassé ou erreur pendant l'exécution : l'issue est inconnue, le
résultat est marqué en échec avec « vérifier la cible à la main », et rien n'est relancé
automatiquement. Une proposition passe à `executing` avant l'action : après un arrêt brutal, elle ne peut
pas être exécutée deux fois. Tests : `tests/test_actuator_service.py`.

**Limites.** Le socket Docker donne encore un pouvoir large à l'exécuteur. En production : un proxy du
socket qui n'autorise que le redémarrage de conteneurs (par exemple `tecnativa/docker-socket-proxy`), ou
Docker sans privilèges root. La boucle de surveillance (`opssentinel-watch`) lit aussi les métadonnées
Docker : même recommandation, en lecture seule.

## D3. SQLite et un seul processus API

**Pourquoi.** Un seul fichier, des transactions, aucune administration : suffisant pour un outil
d'équipe, et le journal d'audit est dans la même base que les décisions. Au redémarrage, les compteurs
horaires du garde-fou sont reconstruits depuis les exécutions enregistrées.

**Limites.** Un seul processus uvicorn : les compteurs horaires et la limitation des connexions sont en
mémoire. Pour plusieurs instances : PostgreSQL et un magasin partagé (Redis) pour ces compteurs.

## D4. Interface sans framework JavaScript

**Pourquoi.** HTML, CSS et JavaScript simples : pas d'étape de compilation, pas de Node.js dans la CI,
une politique de sécurité stricte (aucun script en ligne), et `textContent` partout. Sept écrans
(vue d'ensemble, actions, incidents, alertes, diagnostics, audit, comptes) ne justifient pas un
framework.

**Limites.** Moins de composants réutilisables ; si l'interface grandit beaucoup, un framework typé
deviendrait rentable.

## D5. Modèles choisis sur des données réelles publiques

Les détecteurs et les modèles de prévision ont été comparés sur NAB, et le classement des causes sur
RCAEval, avec des protocoles qui ne regardent jamais les données notées. Détails, intervalles de
confiance et limites : [`docs/evaluation/`](evaluation/README.md).

## Sources

- OWASP, *Password Storage Cheat Sheet* :
  https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
- OWASP, *Session Management Cheat Sheet* :
  https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
- OWASP, *Cross-Site Request Forgery Prevention Cheat Sheet* :
  https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html
- FastAPI, *Security* : https://fastapi.tiangolo.com/tutorial/security/
- Docker, *Docker Engine security* (surface d'attaque du démon) : https://docs.docker.com/engine/security/
