# Évaluation : choix des modèles de Sentinel et d'Oracle

> Page générée par `uv run python -m opssentinel.evaluation.report` à partir des résultats bruts du dossier
> [`results/`](results/). Données : NAB, commit [`ea702d7`](https://github.com/numenta/NAB/tree/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140).

## 1. Pourquoi cette étude

Un modèle se choisit **sur des données réelles, publiques et annotées**, en comparant plusieurs candidats
entre eux et à des méthodes de référence simples (cahier des charges, section 10). Le protocole ne regarde
jamais les données sur lesquelles un modèle est noté.

L'ancien fichier `data/donnees_reelles.csv` (146 lignes, soit 73 instants par service, enregistrés pendant
une seule course de 18 minutes sur la pile du test de généricité) ne le permettait pas : une seule panne, aucune séparation
entre apprentissage et test, aucun modèle comparé. Les scripts qui l'ont produit restent utiles : ils
deviennent la campagne du **test de généricité** (dossier `labs/`), et non un jeu d'entraînement.

## 2. Les données : NAB (Numenta Anomaly Benchmark)

- **Quoi :** des séries temporelles réelles, annotées par Numenta selon une procédure publiée (Lavin et
  Ahmad, 2015), sous licence MIT.
- **Corpus « ops » (principal) :** les 20 séries proches de notre cas d'usage. Ce sont 17 métriques AWS
  CloudWatch (CPU, réseau et disque d'instances EC2, requêtes ELB, CPU RDS) et 3 pannes système à cause
  connue (latence EC2, mauvaise configuration d'un groupe d'autoscaling, surchauffe d'une machine). Elles
  totalisent 37 fenêtres d'anomalie annotées et 95 653 points notés.
- **Corpus « all » (contrôle) :** les 58 séries de NAB. Elles servent à vérifier que la conclusion ne
  dépend pas du choix des 20 séries.
- **Reproductibilité :** les données ne sont pas dans Git. Elles sont téléchargées depuis un commit figé
  et chaque fichier est vérifié par son empreinte SHA-256 (`src/opssentinel/evaluation/nab_manifest.json`).

## 3. Étude 1 : quel détecteur pour Sentinel ?

**Modèles comparés.** Ils sont tous non supervisés : en production, on n'a pas d'étiquettes d'incidents.

| Modèle | Idée |
|---|---|
| z-score classique | écart à la moyenne, en écarts-types (méthode de référence, v1) |
| z-score robuste | écart à la médiane, en MAD (ancienne méthode de Sentinel) |
| Isolation Forest | des arbres aléatoires isolent plus vite les points rares (Liu et al., 2008) |
| One-Class SVM | le SVM des anomalies : une frontière autour du normal (Schölkopf et al., 2001) |
| LOF | un point est anormal si son voisinage est moins dense (Breunig et al., 2000) |

**Protocole.** Il est identique pour tous : seul le modèle change.

1. Les 15 % premiers points de chaque série servent d'apprentissage et ne sont jamais notés.
2. Ensuite, le flux est causal : la référence est l'historique des 2 derniers jours, et le modèle est
   réentraîné toutes les 12 h.
3. Une alerte n'est pas répétée pendant 1 h.
4. **Le seuil de chaque modèle est réglé sans voir la série notée** : validation croisée
   « leave-one-series-out ».

**Mesures.** Ce sont celles du cahier : taux de détection (rappel), précision des alertes, F1, fausses
alertes par jour, délai de détection et coût de calcul. **Pas d'accuracy** : les anomalies sont rares. Un
modèle qui n'alerte jamais aurait environ 90 % d'accuracy (les fenêtres d'anomalie ne couvrent que 10 % des
points), et 99,96 % si l'on ne comptait que les instants annotés, tout en ne voyant aucune panne.

### Résultats (corpus « ops », 20 séries)

| Modèle | Rappel | Précision | F1 [IC 95 %] | Fausses alertes / jour | Délai médian | Coût (µs/point) |
|---|---|---|---|---|---|---|
| z-score classique | 65 % | 46 % | **0,54** [0,42 ; 0,65] | 0,32 | 0 min | 0 |
| One-Class SVM | 86 % | 23 % | **0,36** [0,29 ; 0,47] | 2,34 | -62 min | 23 |
| Isolation Forest | 70 % | 20 % | **0,31** [0,25 ; 0,43] | 2,45 | -8 min | 727 |
| LOF | 73 % | 15 % | **0,24** [0,17 ; 0,35] | 4,55 | -310 min | 56 |
| z-score robuste | 92 % | 12 % | **0,21** [0,15 ; 0,32] | 8,91 | -335 min | 0 |

L'intervalle à 95 % est obtenu par rééchantillonnage des séries (2 000 tirages appariés). Un délai
négatif signifie que l'alerte est arrivée avant l'instant annoté, à l'intérieur de la fenêtre d'anomalie.

![F1 des détecteurs](figures/detection_f1.svg)

![Compromis F1 / fausses alertes](figures/detection_compromis.svg)

![Exemple sur une vraie série](figures/exemple_serie.svg)

### Décision : **z-score classique**, seuil 7,4

- **Meilleur F1** (0,54) avec **0,32 fausse alerte par jour**.
  Sur 2 000 tirages rééchantillonnés, sa part de victoires face à chaque autre modèle est : z-score robuste 100 %, Isolation Forest 100 %, One-Class SVM 100 %, LOF 100 %.
- **Le z-score robuste, que nous utilisions, est le moins bon.** Il trouve beaucoup de pannes
  (92 %), mais il produit **8,9 fausses alertes par jour**
  (précision 12 %), contre 0,32 pour le z-score classique.
  Sur des métriques en rafales (CPU, réseau, disque), les rafales **font partie du normal**. La MAD les
  ignore par construction et sous-estime donc la variabilité normale. L'écart-type, lui, en tient compte.
- **Isolation Forest, One-Class SVM et LOF** n'apportent rien sur ces séries univariées, et coûtent
  25 à 1 000 fois plus de calcul par point.
- **Sensibilité.** On a refait l'étude avec un autre historique de référence (1 et 7 jours, au lieu de 2)
  et sur les 58 séries de NAB :

| Variante | Premier | F1 | Classement |
|---|---|---|---|
| Historique 1 jour (4 modèles) | z-score classique | 0,36 | z-score classique > One-Class SVM > LOF > z-score robuste |
| Historique 2 jours (référence) | z-score classique | 0,54 | z-score classique > One-Class SVM > Isolation Forest > LOF > z-score robuste |
| Historique 7 jours (4 modèles) | One-Class SVM | 0,46 | One-Class SVM > z-score classique > LOF > z-score robuste |
| Les 58 séries de NAB | z-score classique | 0,41 | z-score classique > Isolation Forest > One-Class SVM > LOF > z-score robuste |

Avec un historique de 7 jours, **One-Class SVM** passe devant le z-score classique (F1 0,46 contre 0,43) : un modèle appris profite de plus de données. La **meilleure configuration mesurée** reste le z-score classique avec 2 jours d'historique (F1 0,54), pour un coût de calcul quasi nul : c'est le réglage retenu. Le One-Class SVM est donc la piste à réévaluer quand on disposera de longs historiques (production), en gardant la même règle de décision.

Sur les 58 séries de NAB, le premier est **z-score classique** (F1 0,41).

**Dans le code :** `detection.method: zscore` et `detection.z_threshold: 7.4` dans `config/opssentinel.yaml`.
Sentinel et l'outil MCP `query_metrics` utilisent la même méthode et le même seuil. Le z-score robuste reste
utilisé pour le taux d'erreurs des logs (des comptes, hors du périmètre de cette étude).

## 4. Étude 2 : quel modèle de prévision pour Oracle ?

**Modèles comparés :**

- trois méthodes de référence : persistance (« rien ne change »), « comme la veille à la même heure »
  (exigée par le cahier) et tendance linéaire (v1) ;
- quatre régresseurs : Ridge, SVR, Random Forest et LightGBM. Ils passent par **exactement le pipeline de
  production d'Oracle** (variations, retards 1, 2, 3 et 12 pas plus 1 jour, prévision récursive) : seule
  la famille de modèle change.

**Protocole.** On utilise des origines glissantes sur les 17 séries AWS. Le modèle apprend sur les 3,5
jours précédents, puis prévoit les 24 pas suivants (2 h, l'horizon d'Oracle), avec une origine toutes les
12 h. Cela donne 352 prévisions par modèle. **MASE** (Hyndman et Koehler, 2006) :
l'erreur est ramenée à celle de la persistance à 1 pas sur l'historique, ce qui la rend comparable d'une
série à l'autre.

### Résultats

| Modèle | MASE moyen [IC 95 %] | MASE médian | Bat « comme la veille » | Coût (ms/prévision) |
|---|---|---|---|---|
| Ridge | **1,20** [0,90 ; 1,52] | 0,70 | 58 % | 7,3 |
| Persistance | **1,36** [1,07 ; 1,66] | 0,77 | 53 % | 0,0 |
| Tendance linéaire | **1,38** [1,03 ; 1,77] | 0,75 | 58 % | 0,2 |
| Comme la veille | **2,08** [1,55 ; 2,62] | 0,86 | — | 0,0 |
| SVR | **3,98** [1,45 ; 7,44] | 1,18 | 40 % | 25,2 |
| Random Forest | **4,56** [2,58 ; 6,86] | 2,19 | 22 % | 294,8 |
| LightGBM | **5,50** [3,10 ; 8,31] | 2,36 | 20 % | 41,5 |

![MASE des modèles de prévision](figures/forecast_mase.svg)

### Décision : **Ridge**

- **Meilleure erreur** (MASE 1,20). Sur 2 000 tirages rééchantillonnés,
  sa part de victoires face à chaque autre modèle est : Persistance 100 %, Comme la veille 100 %, Tendance linéaire 96 %, SVR 100 %, Random Forest 100 %, LightGBM 100 %. C'est aussi le plus rapide des régresseurs
  (7 ms par prévision).
- **LightGBM, notre premier choix, est le dernier** (MASE 5,50).
  Il avait gagné sur un scénario synthétique propre. Sur des séries réelles bruitées, un modèle à arbres
  qui prédit des variations apprend le bruit, et la prévision récursive cumule ces erreurs à chaque pas.
  La Random Forest a le même défaut. Ridge, linéaire et régularisé, reste prudent, et il extrapole
  naturellement une tendance, ce dont Oracle a besoin pour une fuite mémoire.
- **La fourchette d'incertitude est vérifiée.** La fourchette à 80 % de Ridge contient
  **81 %** des valeurs réelles avec 15 fenêtres de
  calibration, contre 74 % avec 3 fenêtres (ancien réglage).
- **À retenir pour la soutenance :** prévoir des métriques bruitées 2 h à l'avance est difficile (MASE
  moyen supérieur à 1). C'est pour cela qu'Oracle n'alerte que si le scénario central atteint le seuil
  dans l'horizon, avec une marge d'au moins 10 minutes (BF-05).

**Dans le code :** `forecast.model: ridge` et `forecast.calibration_windows: 15`. Au passage, LightGBM
est limité à un seul fil d'exécution (`n_jobs=1`) : sur une machine à 2 cœurs, c'est 20 fois plus rapide
pour la même prévision.

## 5. Limites (honnêtes)

- **Peu d'événements.** 37 fenêtres d'anomalie, d'où des intervalles de confiance larges. C'est
  pour cela qu'on les publie, et que le contrôle sur les 58 séries existe.
- **Fenêtres larges.** Les fenêtres de NAB sont larges : une alerte précoce dans la fenêtre compte comme
  une détection. Wu et Keogh (2023) critiquent ces benchmarks pour cette raison. NAB reste le plus proche
  de nos métriques de serveurs, et on le complète par les terrains du cahier.
- **Hyperparamètres.** Ils sont fixés a priori et identiques pour tous les modèles (pas de réglage fin),
  pour ne pas avantager un modèle par le réglage.
- **Saturation.** NAB contient peu de saturations progressives. Le cas de la fuite mémoire est couvert par
  le laboratoire simulé et les tests.

## 6. Reproduire

```bash
uv run python -m opssentinel.evaluation.nab --corpus all
uv run python -m opssentinel.evaluation.detection_study --corpus ops
uv run python -m opssentinel.evaluation.detection_study --corpus all
uv run python -m opssentinel.evaluation.detection_study --history-days 1 --detectors zscore robust_z ocsvm lof
uv run python -m opssentinel.evaluation.detection_study --history-days 7 --detectors zscore robust_z ocsvm lof
uv run python -m opssentinel.evaluation.forecast_study
uv run python -m opssentinel.evaluation.report
```

## 7. Suite : les trois terrains du cahier

1. **RCAEval** (cause racine, AC@1 et AC@3, comparaison à BARO) : données sur Hugging Face ou Zenodo.
2. **Laboratoire OpenTelemetry Demo et pannes Pumba :** taux de détection, fausses alertes, délai, coût
   par incident.
3. **Test de généricité** (dossier `labs/`, pile jamais utilisée pendant le développement) : mêmes mesures, sans réglage spécifique.

## Références

- Lavin, A. et Ahmad, S. (2015). *Evaluating Real-time Anomaly Detection Algorithms – the Numenta Anomaly
  Benchmark*. IEEE ICMLA.
- Ahmad, S., Lavin, A., Purdy, S. et Agha, Z. (2017). *Unsupervised real-time anomaly detection for
  streaming data*. Neurocomputing, 262.
- Liu, F. T., Ting, K. M. et Zhou, Z.-H. (2008). *Isolation Forest*. IEEE ICDM.
- Schölkopf, B. et al. (2001). *Estimating the support of a high-dimensional distribution*. Neural
  Computation, 13(7).
- Breunig, M. M., Kriegel, H.-P., Ng, R. T. et Sander, J. (2000). *LOF: Identifying density-based local
  outliers*. ACM SIGMOD.
- Hyndman, R. J. et Koehler, A. B. (2006). *Another look at measures of forecast accuracy*. International
  Journal of Forecasting, 22(4).
- Angelopoulos, A. N. et Bates, S. (2023). *Conformal Prediction: A Gentle Introduction*. Foundations and
  Trends in Machine Learning, 16(4).
- Wu, R. et Keogh, E. (2023). *Current Time Series Anomaly Detection Benchmarks are Flawed and are
  Creating the Illusion of Progress*. IEEE TKDE, 35(3).
- Pham, L. et al. (2025). *RCAEval: A Benchmark for Root Cause Analysis of Microservice Systems with
  Telemetry Data*. ACM Web Conference (Companion).
