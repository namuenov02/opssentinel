"""Détection d'anomalies sur des séries temporelles (Sentinel, étape 3).

- fixed_threshold : la méthode de référence (« baseline ») à battre ;
- zscore          : écart à la normale mesuré avec moyenne et écart-type ;
- robust_z        : écart à la normale mesuré avec médiane et MAD (résiste aux pics passés) ;
- IsolationForestScorer : détection multivariée (plusieurs métriques à la fois).

Quel score pour les MÉTRIQUES ? Décidé par l'étude comparative sur des données réelles
annotées (opssentinel.evaluation.detection_study, NAB, 20 séries de serveurs) : le z-score
classique a le meilleur F1 (0,54 contre 0,22 pour le z-score robuste) avec 0,3 fausse
alerte par jour contre 8,9. Raison : sur des métriques en rafales (CPU, réseau, disque),
les rafales FONT PARTIE du normal ; la MAD les ignore et sous-estime donc la variabilité
normale, alors que l'écart-type la prend en compte. Le choix se règle dans
config/opssentinel.yaml (detection.method).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

MAD_TO_STD = 1.4826  # pour une loi normale, écart-type ≈ 1.4826 × MAD


def fixed_threshold(recent: pd.Series, limit: float) -> bool:
    """Baseline : alerte si la moyenne récente dépasse une limite fixe."""
    return bool(recent.mean() > limit)


def zscore(baseline: pd.Series, recent: pd.Series, min_scale: float = 0.0) -> float:
    """Nombre d'écarts-types entre la moyenne récente et la moyenne de référence (signé)."""
    baseline, recent = baseline.dropna(), recent.dropna()
    if len(baseline) < 5 or recent.empty:
        return 0.0
    # Plancher min_scale (dans l'unité de la métrique) : une série plate ne fait pas exploser le score
    scale = max(float(baseline.std()), min_scale, 1e-9)
    return (float(recent.mean()) - float(baseline.mean())) / scale


def robust_z(baseline: pd.Series, recent: pd.Series, min_scale: float = 0.0) -> float:
    """Nombre d'« écarts robustes » entre la moyenne récente et la médiane de référence.

    On utilise médiane et MAD (médiane des écarts absolus) au lieu de moyenne et
    écart-type : un pic passé ne déforme pas la référence.
    """
    baseline, recent = baseline.dropna(), recent.dropna()
    if len(baseline) < 5 or recent.empty:
        return 0.0
    med = float(baseline.median())
    scale = MAD_TO_STD * float((baseline - med).abs().median())
    # Série plate (MAD = 0) : sans plancher, une division par ~0 ferait exploser le score.
    # Plancher = 1 % du niveau, ou min_scale (dans l'unité de la métrique) s'il est plus grand.
    scale = max(scale, 0.01 * abs(med), min_scale, 1e-9)
    return (float(recent.mean()) - med) / scale


METRIC_SCORES = {"zscore": zscore, "robust_z": robust_z}


def metric_score(method: str, baseline: pd.Series, recent: pd.Series, min_scale: float = 0.0) -> float:
    """Score d'une métrique avec la méthode choisie dans la configuration."""
    return METRIC_SCORES[method](baseline, recent, min_scale)


def split_window(frame: pd.DataFrame, recent_points: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    return frame.iloc[:-recent_points], frame.iloc[-recent_points:]


class IsolationForestScorer:
    """Un modèle par service, entraîné sur la période normale, qui juge les points récents."""

    def __init__(self, n_estimators: int = 100, random_state: int = 42):
        self.n_estimators = n_estimators
        self.random_state = random_state

    def score(self, baseline: pd.DataFrame, recent: pd.DataFrame) -> float:
        """Renvoie un z-score robuste du score d'anomalie récent (comparable à robust_z)."""
        baseline, recent = baseline.dropna(), recent.dropna()
        if len(baseline) < 20 or recent.empty:
            return 0.0
        # Normalisation par la référence : chaque métrique devient « combien de MAD loin de la normale »
        med = baseline.median()
        scale = (MAD_TO_STD * (baseline - med).abs().median()).clip(lower=1e-9)
        scale = np.maximum(scale, 0.01 * med.abs())
        base_x, recent_x = (baseline - med) / scale, (recent - med) / scale
        model = IsolationForest(n_estimators=self.n_estimators, random_state=self.random_state)
        model.fit(base_x.to_numpy())
        base_scores = -model.score_samples(base_x.to_numpy())  # plus grand = plus anormal
        recent_scores = -model.score_samples(recent_x.to_numpy())
        return robust_z(pd.Series(base_scores), pd.Series(recent_scores))
