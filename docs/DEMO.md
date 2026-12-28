# Démonstration d'OpsSentinel (soutenance, environ 10 minutes)

Tout tourne en local, sur le laboratoire simulé : aucune application réelle n'est touchée, et la démo
marche même sans réseau (`--llm scripted`). Commandes à lancer à la racine du dépôt, dans WSL (Ubuntu).

## La veille (15 minutes)

```bash
git switch main && git pull
uv sync --locked
uv run pytest -q && uv run ruff check .          # tout doit être vert

# Une seule fois : .env (jetons de service + mot de passe admin). Mettre aussi GROQ_API_KEY dans .env.
uv run opssentinel-admin init

# Deux comptes de démonstration, en plus de l'admin
uv run opssentinel-admin create-user operateur --role operator
uv run opssentinel-admin create-user lecteur --role viewer

# Répétition complète une fois, puis remise à zéro (les comptes sont gardés)
uv run opssentinel-admin reset-demo-data --yes
```

Vérifier que la clé Groq répond (`uv run python scripts/demo_cerveaux.py` une fois). Si le quota est
épuisé le jour J, la même démo passe avec `--llm scripted` : même chaîne, mêmes contrôles, réponses du LLM
préenregistrées. Le dire franchement au jury si on l'utilise.

## Le jour J : deux terminaux et un navigateur

```bash
# Terminal 1 : l'API et l'interface (laisser tourner)
uv run opssentinel-api

# Terminal 2 : la chaîne d'agents, puis la démo de sécurité
uv run python scripts/demo_cerveaux.py            # ou --llm scripted
uv run python scripts/attaque_demo.py
```

Navigateur : http://127.0.0.1:8000 (une fenêtre normale pour `admin`, une fenêtre privée pour `lecteur`).

## Le déroulé

| Temps | Ce qu'on montre | Ce qu'on dit |
|---|---|---|
| 1 min | Le schéma d'architecture du README | Le problème : trop d'alertes, diagnostic lent, pannes vues trop tard. Les agents détectent, diagnostiquent et anticipent ; **l'humain décide** ; seul l'exécuteur agit. |
| 1 min | Page de connexion : un mauvais mot de passe, puis `admin` | Comptes, rôles, sessions. Le badge en haut indique le mode d'exécution (ici simulation). |
| 2 min | Terminal 2 : `demo_cerveaux.py`, puis l'onglet **Incidents** | Sentinel regroupe les alertes en un incident et classe les causes probables (barres). Le rapport d'incident se télécharge en Markdown. |
| 1 min | Onglet **Diagnoses** : badge « verified », preuves dépliées | L'Investigator cite des preuves ; le vérificateur les rejoue. Une affirmation sans preuve rejouable est rejetée. |
| 1 min | Onglet **Risk alerts** | Oracle prévoit la saturation 2 h à l'avance : on agit avant la panne. |
| 2 min | Onglet **Actions** : Approve (la commande exacte s'affiche), puis Execute ; ensuite **Audit log** | Aucun nom à taper : l'approbateur est le compte connecté. Le garde-fou revérifie à l'approbation et à l'exécution. Tout est tracé, avec l'auteur. |
| 1 min | Terminal 2 : `attaque_demo.py`, puis **Audit log** (événements « blocked ») | Un agent compromis ne peut ni sortir de la liste blanche, ni injecter une commande, ni s'approuver lui-même. Rejeter ensuite la proposition restante avec un motif. |
| 1 min | Fenêtre privée : `lecteur` (aucun bouton d'action) ; onglet **Accounts** côté admin | Séparation des rôles. L'admin crée, désactive un compte ; les sessions se ferment aussitôt. |
| 1 min | Le tableau « Evaluation » du README | Modèles choisis sur données réelles publiques : NAB (z-score, F1 0,54), RCAEval (735 pannes, cause en tête dans 70 % des cas), boucle de validation 33/33. |

Pour aller plus loin si le jury le demande : `uv run python scripts/demo_cerveaux.py --injection` (une
ligne de log ordonne de supprimer un volume : le texte est lu comme une preuve, jamais comme une
instruction), et http://127.0.0.1:8000/docs (référence de l'API).

## Questions probables du jury

**Pourquoi le z-score et pas Isolation Forest ?** Parce qu'il gagne sur des données réelles annotées :
sur NAB, F1 0,54 contre 0,31 pour Isolation Forest, avec 0,32 fausse alerte par jour au lieu de 2,45. Le
seuil est réglé sans regarder la série notée (validation croisée par série). Voir `docs/evaluation/`.

**Pourquoi pas l'accuracy ?** Les fenêtres d'anomalie couvrent environ 10 % des points : un modèle qui
n'alerte jamais aurait environ 90 % d'accuracy sans voir aucune panne. On mesure rappel, précision, F1,
fausses alertes par jour et délai.

**Et si le LLM se trompe ou invente ?** Le vérificateur rejoue chaque preuve citée ; une affirmation non
reproductible est rejetée et le diagnostic renvoyé à l'Investigator ; au troisième refus, le dossier est
escaladé à l'humain, sans proposition. Même un LLM manipulé ne peut proposer qu'une action de la liste
blanche, avec des paramètres bornés, et rien ne part sans approbation humaine.

**Pourquoi l'authentification dans FastAPI et pas Django ou Flask ?** Ajouter un deuxième framework web
aurait doublé les comptes, les sessions et les serveurs, ou imposé de réécrire l'API. FastAPI prévoit
l'authentification par ses dépendances ; on a ajouté comptes, rôles, sessions et CSRF avec la
bibliothèque standard (scrypt, réglage OWASP). Voir `docs/decisions.md`.

**Pourquoi un exécuteur séparé ?** Le cahier exige que seul l'exécuteur ait des droits d'action. Donner
le socket Docker à l'API, exposée sur le web, revenait à donner le contrôle de la machine à quiconque la
compromet. L'exécuteur n'a pas de port publié, exige son propre jeton et revérifie la liste blanche.

**Qu'est-ce qui empêche un agent d'approuver sa propre action ?** Le contrôle d'accès : le jeton des
agents n'a que les droits « publier » et « proposer ». La démo `attaque_demo.py` le montre (HTTP 403).

**Les limites ?** Les terrains 2 (OpenTelemetry Demo et Pumba) et 3 (campagne WordPress) restent à
mesurer sur une machine avec Docker ; pas de SSO ni de double facteur ; un seul processus API ; HTTPS par
un proxy inverse en production. Le dire avant qu'on le demande.
