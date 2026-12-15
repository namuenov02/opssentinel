"""Oracle v2 : LightGBM sur les variations + intervalle conforme, règle BF-05, scan sur le labo."""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from opssentinel.config import load_settings
from opssentinel.demo.lab import PROJECT, Lab
from opssentinel.oracle.forecasting import (
    lgbm_forecast,
    linear_trend,
    minutes_to_threshold,
    seasonal_naive,
    should_alert,
)
from opssentinel.oracle.scan import Oracle

ROOT = Path(__file__).parent.parent
T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def leak(n: int, seed: int = 0) -> np.ndarray:
    t = np.arange(n)
    return 200 + 0.5 * t + 3 * np.sin(2 * np.pi * t / 60) + np.random.default_rng(seed).normal(0, 1, n)


def test_lgbm_beats_both_baselines_on_a_seasonal_leak():
    y = leak(481)
    history, truth = y[:361], y[361:]
    lgbm = lgbm_forecast(history, 120, season=60)["mean"].to_numpy()
    mae = {name: float(np.mean(np.abs(pred - truth))) for name, pred in {
        "lgbm": lgbm, "linear": linear_trend(history, 120), "seasonal_naive": seasonal_naive(history, 60, 120)}.items()}
    assert mae["lgbm"] < mae["linear"] and mae["lgbm"] < mae["seasonal_naive"], mae


def test_interval_surrounds_the_forecast_and_most_of_the_truth():
    y = leak(481, seed=3)
    pred = lgbm_forecast(y[:361], 120, season=60)
    assert (pred["lo"] <= pred["mean"]).all() and (pred["mean"] <= pred["hi"]).all()
    inside = np.mean((y[361:] >= pred["lo"]) & (y[361:] <= pred["hi"]))
    assert inside > 0.5


def test_too_short_history_is_refused():
    with pytest.raises(ValueError):
        lgbm_forecast(np.arange(100.0), 120)


def test_minutes_to_threshold():
    assert minutes_to_threshold(np.array([1, 2, 3, 4]), 3, step_minutes=1) == 3.0
    assert minutes_to_threshold(np.array([1, 2]), 5, step_minutes=1) is None


@pytest.mark.parametrize(("tte", "tte_low", "expected"), [
    (60, 45, True),  # utile : saturation dans l'horizon, temps d'agir
    (60, 5, False),  # trop tard pour anticiper : la boucle réactive s'en charge
    (None, 90, False),  # le scénario central ne sature pas dans l'horizon : trop tôt
    (130, 100, False),  # au-delà de l'horizon de 120 min
])
def test_bf05_alert_only_when_useful(tte, tte_low, expected):
    assert should_alert(tte, tte_low, horizon_minutes=120, min_lead_minutes=10) is expected


def test_oracle_on_the_lab_warns_only_about_the_leak():
    s = load_settings(ROOT / "config" / "opssentinel.yaml")
    s.target.compose_project = PROJECT
    alerts = Oracle(s, Lab(T0).prometheus()).scan(T0)
    assert [(a.service, a.resource) for a in alerts] == [("worker", "memory")]
    a = alerts[0]
    assert a.current_value < a.threshold
    assert 10 <= a.time_to_saturation_low <= a.time_to_saturation_minutes <= 120
    assert a.time_to_saturation_high is None or a.time_to_saturation_high >= a.time_to_saturation_minutes
    assert len(a.forecast) == 24
    assert all(p.lower <= p.value <= p.upper for p in a.forecast)
    assert [p.timestamp for p in a.forecast] == sorted(p.timestamp for p in a.forecast)
