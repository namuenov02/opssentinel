"""Études de choix des modèles (NAB) : téléchargement vérifié, mesures par événements, règles de décision.

Données synthétiques et minuscules : ces tests tournent en quelques secondes, sans réseau.
"""

import hashlib
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import pytest

from opssentinel.evaluation import detection_study as det
from opssentinel.evaluation import forecast_study as fc
from opssentinel.evaluation import nab
from opssentinel.oracle.forecasting import REGRESSORS, ml_forecast, point_forecast
from opssentinel.sentinel.detectors import metric_score, robust_z, zscore


def times(n: int) -> np.ndarray:
    return pd.date_range("2026-01-01", periods=n, freq="5min").to_numpy("datetime64[ns]")


# ---- données : version figée et vérifiée ----------------------------------------------------------
def test_ops_corpus_is_pinned_and_fully_checksummed():
    assert len(nab.OPS_SERIES) == 20 and set(nab.FORECAST_SERIES) <= set(nab.OPS_SERIES)
    assert all(f"data/{k}" in nab.MANIFEST for k in nab.ALL_SERIES) and len(nab.ALL_SERIES) == 58
    assert len(nab.NAB_COMMIT) == 40  # un commit précis, jamais une branche qui bouge


def test_download_refuses_altered_files_and_skips_good_ones(tmp_path, monkeypatch):
    good = b"timestamp,value\n2026-01-01 00:00:00,1\n"
    monkeypatch.setattr(nab, "series_keys", lambda corpus: ["x/a.csv"])
    monkeypatch.setattr(nab, "LABEL_FILES", [])
    monkeypatch.setattr(nab, "MANIFEST", {"data/x/a.csv": hashlib.sha256(good).hexdigest()})
    served = {"body": b"altered"}
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=served["body"])))
    with pytest.raises(ValueError, match="empreinte"):
        nab.download(tmp_path, "ops", client)
    served["body"] = good
    assert nab.download(tmp_path, "ops", client) == [tmp_path / "data/x/a.csv"]
    assert nab.download(tmp_path, "ops", client) == []  # déjà là et intact : rien à retélécharger


# ---- les scores de l'étude sont ceux du code de production --------------------------------------
def test_study_scores_match_production_functions():
    rng = np.random.default_rng(0)
    y = 50 + rng.normal(0, 2, 2000)
    y[1500] = 90
    ts = times(len(y))
    for detector, fn in (("zscore", zscore), ("robust_z", robust_z)):
        scores, start, _ = det.score_series(y, ts, detector)
        i = 1500 - start
        block_start = start + (i // 144) * 144  # référence = 2 jours avant le dernier rafraîchissement
        ref = pd.Series(y[max(0, block_start - 576): block_start])
        assert scores[i] == pytest.approx(abs(fn(ref, pd.Series([y[1500]]))), rel=1e-9)


@pytest.mark.parametrize("detector", det.DETECTORS)
def test_every_detector_sees_an_injected_anomaly(detector):
    rng = np.random.default_rng(1)
    n = 2500
    y = 50 + 5 * np.sin(np.arange(n) * 2 * np.pi / 288) + rng.normal(0, 1, n)
    y[2000:2006] += 25
    scores, start, _ = det.score_series(y, times(n), detector)
    assert scores[2000 - start: 2006 - start].max() > np.percentile(scores, 99.5)


def test_metric_score_dispatches_and_keeps_the_sign():
    base, recent = pd.Series(np.arange(100.0)), pd.Series([10.0])
    assert metric_score("zscore", base, recent) == pytest.approx(zscore(base, recent))
    assert metric_score("robust_z", base, recent) < 0 and zscore(base, recent) < 0
    assert zscore(pd.Series([5.0] * 50), pd.Series([5.2]), min_scale=1.0) == pytest.approx(0.2)


# ---- mesures par événements ----------------------------------------------------------------------
def test_event_counting_detection_delay_false_alerts_and_cooldown():
    ts = times(300)
    scores = np.zeros(300)
    scores[100:104] = 10  # 4 points d'alarme consécutifs = UNE alerte (pause de 1 h)
    scores[250] = 10  # hors fenêtre = fausse alerte
    window = [(pd.Timestamp(ts[90]), pd.Timestamp(ts[120]))]
    label = [pd.Timestamp(ts[105])]
    c = det.count_events(ts, scores, 5.0, window, label)
    assert (c.windows, c.detected, c.true_alerts, c.false_alerts) == (1, 1, 1, 1)
    assert c.delays == (-25.0,)  # alerte 5 points (25 min) AVANT l'instant annoté
    m = c.metrics()
    assert m["recall"] == 1 and m["precision"] == 0.5 and m["f1"] == pytest.approx(2 / 3)


def test_decision_rule_prefers_fewer_false_alerts_when_f1_is_close():
    summary = {"a": {"f1": 0.60, "false_alerts_per_day": 3.0, "us_per_point": 1},
               "b": {"f1": 0.59, "false_alerts_per_day": 0.5, "us_per_point": 50},
               "c": {"f1": 0.40, "false_alerts_per_day": 0.1, "us_per_point": 1}}
    assert det.choose(summary) == "b"


def test_bootstrap_is_paired_and_bounded():
    rows = []
    for k in range(6):
        rows.append({"detector": "good", "series": f"s{k}", "windows": 2, "detected": 2, "true_alerts": 2,
                     "false_alerts": 0})
        rows.append({"detector": "bad", "series": f"s{k}", "windows": 2, "detected": 1, "true_alerts": 1,
                     "false_alerts": 5})
    boot = det.bootstrap_f1(rows, n=200)
    assert boot["good"]["f1_ci95"] == [1.0, 1.0] and boot["good"]["wins_against"]["bad"] == 1.0


# ---- prévision -----------------------------------------------------------------------------------
def seasonal_leak(n: int, seed: int = 0) -> np.ndarray:
    t = np.arange(n)
    return 100 + 0.05 * t + 10 * np.sin(2 * np.pi * t / 288) + np.random.default_rng(seed).normal(0, 1, n)


@pytest.mark.parametrize("regressor", list(REGRESSORS))
def test_every_regressor_runs_the_same_production_pipeline(regressor):
    y = seasonal_leak(1100)
    pred = point_forecast(y, 24, season=288, regressor=regressor)
    assert pred.shape == (24,) and np.isfinite(pred).all()
    band = ml_forecast(y[:400], 24, regressor=regressor)
    assert (band["lo"] <= band["mean"]).all() and (band["mean"] <= band["hi"]).all()


def test_forecast_study_measures_and_chooses(monkeypatch, tmp_path):
    t = np.arange(1300)
    rng = np.random.default_rng(3)
    series = {k: 100 + 0.5 * t + rng.normal(0, 0.3, len(t)) for k in ("a", "b")}  # croissance nette (fuite)
    monkeypatch.setattr(nab, "load_series", lambda key, dest: pd.DataFrame({"value": series[key]}))
    result = fc.run(Path(tmp_path), ["persistence", "seasonal_naive", "ridge"], keys=["a", "b"],
                    coverage_model="ridge", log=lambda _: None)
    s = result["summary"]
    assert s["ridge"]["mase_series_mean"] < s["persistence"]["mase_series_mean"]
    assert fc.choose(s) == "ridge"  # les références (persistance, veille) ne peuvent pas être « choisies »
    assert 0 <= result["coverage"]["mean"] <= 1
