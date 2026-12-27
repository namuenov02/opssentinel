"""Oracle v2 : prévision d'une ressource et temps restant avant saturation (BF-04, BF-05).

- seasonal_naive : baseline « comme la veille à la même heure » (exigée par le cahier) ;
- linear_trend   : baseline « la tendance continue » (l'idée de la v1 d'Aymane, oracle/forecast.py) ;
- ml_forecast    : un régresseur (LightGBM, Random Forest, SVR ou Ridge) appris sur les VARIATIONS,
                   prévision récursive et intervalle conforme (fourchette d'incertitude) ;
- lgbm_forecast  : ml_forecast avec LightGBM (nom historique, gardé pour compatibilité).

Le régresseur utilisé en production est choisi par l'étude comparative
(opssentinel.evaluation.forecast_study, sur les séries réelles AWS de NAB) et réglé
dans config/opssentinel.yaml (forecast.model). Tous les régresseurs passent par
EXACTEMENT le même pipeline : seule la famille de modèle change.

Pourquoi pas mlforecast comme dans le guide ? mlforecast exige pandas < 3, alors que
le dépôt de l'équipe est verrouillé sur pandas 3.1. On écrit donc la même méthode
directement avec LightGBM (déjà dans les dépendances) : retards (lags) sur la série
différenciée, prévision récursive, puis intervalle conforme calibré sur les
dernières fenêtres. Même idée, aucune dépendance ajoutée, et chaque ligne s'explique.

PIÈGE CLASSIQUE : un modèle à arbres ne sait pas extrapoler au-delà des valeurs
vues à l'entraînement. Une fuite mémoire atteint justement des valeurs jamais
vues. On lui fait donc prédire les VARIATIONS (y[t] - y[t-1]), pas le niveau.
"""

from __future__ import annotations

from collections.abc import Callable

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.compose import TransformedTargetRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR

MIN_TRAIN = 30  # points minimum pour entraîner

# Les régresseurs comparés. Ridge et SVR ont besoin de données centrées-réduites ; le SVR a aussi
# besoin d'une cible réduite (son epsilon et son C sont exprimés dans l'unité de la cible).
REGRESSORS: dict[str, Callable[[], object]] = {
    "lightgbm": lambda: lgb.LGBMRegressor(n_estimators=150, learning_rate=0.05, num_leaves=15,
                                          min_child_samples=10, verbose=-1, random_state=0, n_jobs=1),
    "random_forest": lambda: RandomForestRegressor(n_estimators=100, min_samples_leaf=5,
                                                   random_state=0, n_jobs=1),
    "svr": lambda: TransformedTargetRegressor(regressor=make_pipeline(StandardScaler(), SVR(C=1.0, epsilon=0.1)),
                                              transformer=StandardScaler()),
    "ridge": lambda: make_pipeline(StandardScaler(), Ridge(alpha=1.0)),
}


def seasonal_naive(y: np.ndarray, season: int, h: int) -> np.ndarray:
    if len(y) < season:
        raise ValueError(f"il faut au moins une saison complète ({season} points)")
    last_season = y[-season:]
    return np.array([last_season[i % season] for i in range(h)])


def linear_trend(y: np.ndarray, h: int, window: int = 60) -> np.ndarray:
    tail = y[-window:]
    slope, intercept = np.polyfit(np.arange(len(tail)), tail, 1)
    return intercept + slope * np.arange(len(tail), len(tail) + h)


def _usable(lags: list[int], n_diff: int) -> list[int]:
    """Garde les retards pour lesquels il reste au moins 20 lignes d'entraînement."""
    return [k for k in lags if k < n_diff - 20] or [1]


def _fit(d: np.ndarray, lags: list[int], regressor: str = "lightgbm"):
    """Apprend « variation suivante = f(variations passées) ».

    Ligne t de X = [d[t-1], d[t-2], ...] ; cible = d[t].
    """
    top = max(lags)
    x = np.column_stack([d[top - k: len(d) - k] for k in lags])
    model = REGRESSORS[regressor]()
    model.fit(x, d[top:])
    return model


def _path(model, y: np.ndarray, lags: list[int], h: int) -> np.ndarray:
    """Prévision récursive : chaque variation prédite devient un retard pour la suivante."""
    hist = list(np.diff(y))
    steps = []
    for _ in range(h):
        step = float(model.predict(np.array([[hist[-k] for k in lags]]))[0])
        hist.append(step)
        steps.append(step)
    return y[-1] + np.cumsum(steps)  # on revient au niveau : dernier point + variations cumulées


def ml_forecast(y: np.ndarray, h: int, level: int = 80, season: int | None = None,
                regressor: str = "lightgbm", calibration_windows: int = 3) -> pd.DataFrame:
    """Renvoie un DataFrame : colonnes mean, lo, hi (h lignes).

    Intervalle conforme : on « rejoue » la prévision sur les n_windows dernières fenêtres
    de h points (on connaît la vérité), on mesure l'erreur à chaque pas d'horizon, et la
    demi-largeur de la fourchette au pas i est le quantile `level` de ces erreurs.
    Il faut donc au moins n_windows × h points d'historique (de 1 à calibration_windows fenêtres).
    Plus de fenêtres = une fourchette mieux calibrée, mais plus de calculs (un modèle par fenêtre).
    """
    y = np.asarray(y, dtype=float)
    n_windows = min(calibration_windows, (len(y) - MIN_TRAIN) // h)
    if n_windows < 1:
        raise ValueError(f"historique trop court ({len(y)} points) pour un horizon de {h} pas")
    lags = [1, 2, 3, 12] + ([season] if season and len(y) > 3 * season else [])
    errors = []
    for w in range(n_windows, 0, -1):
        cut = len(y) - w * h
        train = y[:cut]
        used = _usable(lags, len(train) - 1)
        errors.append(np.abs(y[cut: cut + h] - _path(_fit(np.diff(train), used, regressor), train, used, h)))
    q = np.quantile(np.vstack(errors), level / 100, axis=0, method="higher")
    used = _usable(lags, len(y) - 1)
    mean = _path(_fit(np.diff(y), used, regressor), y, used, h)
    return pd.DataFrame({"mean": mean, "lo": mean - q, "hi": mean + q})


def point_forecast(y: np.ndarray, h: int, season: int | None = None, regressor: str = "lightgbm") -> np.ndarray:
    """Prévision ponctuelle seule (sans intervalle) : sert à l'étude comparative, plus rapide."""
    y = np.asarray(y, dtype=float)
    lags = [1, 2, 3, 12] + ([season] if season and len(y) > 3 * season else [])
    used = _usable(lags, len(y) - 1)
    return _path(_fit(np.diff(y), used, regressor), y, used, h)


def lgbm_forecast(y: np.ndarray, h: int, level: int = 80, season: int | None = None) -> pd.DataFrame:
    """Compatibilité : ml_forecast avec LightGBM."""
    return ml_forecast(y, h, level, season, regressor="lightgbm")


def minutes_to_threshold(path: np.ndarray, threshold: float, step_minutes: float) -> float | None:
    """Premier instant où la trajectoire atteint le seuil (en minutes), None si jamais dans l'horizon."""
    hits = np.nonzero(np.asarray(path) >= threshold)[0]
    return None if hits.size == 0 else float((hits[0] + 1) * step_minutes)


def should_alert(tte: float | None, tte_low: float | None, horizon_minutes: float,
                 min_lead_minutes: float) -> bool:
    """BF-05 : alerter seulement si l'alerte est utile — ni trop tôt, ni trop tard.

    - pas trop tôt : le scénario central sature DANS l'horizon (sinon c'est trop incertain) ;
    - pas trop tard : même le scénario pessimiste laisse au moins min_lead minutes pour agir
      (sinon c'est la boucle réactive, Sentinel, qui prend le relais).
    """
    return (tte is not None and tte <= horizon_minutes
            and tte_low is not None and tte_low >= min_lead_minutes)
