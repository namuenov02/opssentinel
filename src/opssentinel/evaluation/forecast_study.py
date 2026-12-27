"""Choix du modèle de prévision d'Oracle : 7 modèles comparés sur les séries réelles AWS de NAB.

Question : pour prévoir une ressource 2 heures à l'avance (l'horizon d'Oracle), quel modèle choisir ?

Modèles comparés :
- persistence     : « rien ne change » (la dernière valeur) — la référence la plus simple ;
- seasonal_naive  : « comme la veille à la même heure » — la référence exigée par le cahier ;
- linear_trend    : « la tendance continue » — l'idée de la v1 d'Oracle ;
- ridge           : régression linéaire régularisée ;
- svr             : régression à vecteurs de support (le SVM pour la régression) ;
- random_forest   : forêt aléatoire ;
- lightgbm        : arbres boostés par gradient (le modèle actuel d'Oracle).
Les 4 régresseurs utilisent EXACTEMENT le pipeline de production d'Oracle
(variations, retards 1, 2, 3, 12 pas et 1 jour, prévision récursive) : seule la famille change.

Protocole (« rolling origin », sans regarder le futur) :
- historique d'entraînement = les 3,5 derniers jours avant l'origine (fenêtre glissante) ;
- prévision des 24 pas suivants (2 h à 5 min d'intervalle), une origine toutes les 12 h ;
- erreur mesurée sur ces 24 pas que le modèle n'a jamais vus.

Mesures : MASE (erreur ramenée à celle du « rien ne change » sur l'historique : comparable
d'une série à l'autre, < 1 = meilleur que la persistance), MAE, RMSE, part des prévisions
meilleures que « comme la veille », temps de calcul. Puis, pour le modèle retenu, on vérifie
que sa fourchette à 80 % contient bien ~80 % des valeurs réelles (couverture).

    uv run python -m opssentinel.evaluation.forecast_study
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from opssentinel.evaluation import nab
from opssentinel.oracle.forecasting import (
    REGRESSORS,
    linear_trend,
    ml_forecast,
    point_forecast,
    seasonal_naive,
)

MODELS = ["persistence", "seasonal_naive", "linear_trend", "ridge", "svr", "random_forest", "lightgbm"]
HORIZON = 24  # 2 h à 5 min
SEASON = 288  # 1 jour à 5 min
TRAIN = 1008  # 3,5 jours : assez pour que le retard d'un jour serve au modèle
EVERY = 144  # une origine toutes les 12 h
LEVEL = 80
CALIBRATION = 15  # fenêtres de calibration de la fourchette (réglage de production)


def forecast(model: str, train: np.ndarray, h: int) -> np.ndarray:
    if model == "persistence":
        return np.full(h, train[-1])
    if model == "seasonal_naive":
        return seasonal_naive(train, SEASON, h)
    if model == "linear_trend":
        return linear_trend(train, h)
    return point_forecast(train, h, season=SEASON, regressor=model)


def mase_scale(train: np.ndarray) -> float:
    """Erreur moyenne de la persistance à 1 pas sur l'historique (dénominateur du MASE)."""
    return max(float(np.mean(np.abs(np.diff(train)))), 1e-9)


def run(dest: Path, models: list[str], keys: list[str] | None = None, coverage_model: str | None = "lightgbm",
        log=print, calibration: int = CALIBRATION) -> dict:
    keys = keys or nab.FORECAST_SERIES
    rows, coverage_rows = [], []
    for key in keys:
        y = nab.load_series(key, dest)["value"].to_numpy(float)
        origins = range(TRAIN, len(y) - HORIZON + 1, EVERY)
        for origin in origins:
            train, truth = y[origin - TRAIN: origin], y[origin: origin + HORIZON]
            scale = mase_scale(train)
            for m in models:
                t0 = time.perf_counter()
                pred = forecast(m, train, HORIZON)
                secs = time.perf_counter() - t0
                err = truth - pred
                rows.append({"series": key, "origin": origin, "model": m,
                             "mae": float(np.mean(np.abs(err))), "rmse": float(np.sqrt(np.mean(err ** 2))),
                             "mase": float(np.mean(np.abs(err)) / scale), "seconds": secs})
            if coverage_model:
                band = ml_forecast(train, HORIZON, level=LEVEL, season=SEASON, regressor=coverage_model,
                                   calibration_windows=calibration)
                inside = (truth >= band["lo"].to_numpy()) & (truth <= band["hi"].to_numpy())
                coverage_rows.append({"series": key, "origin": origin, "coverage": float(inside.mean()),
                                      "relative_width": float(np.mean(band["hi"] - band["lo"]) / scale)})
        log(f"  {key} ({len(y)} points, {len(origins)} origines)")
    frame = pd.DataFrame(rows, columns=["series", "origin", "model", "mae", "rmse", "mase", "seconds"])
    # Gagner contre « comme la veille » : par origine, MASE du modèle < MASE du naïf saisonnier
    naive = frame[frame["model"] == "seasonal_naive"].set_index(["series", "origin"])["mase"]
    frame["beats_seasonal_naive"] = [m < naive.get((s, o), np.inf)
                                     for s, o, m in zip(frame["series"], frame["origin"], frame["mase"], strict=True)]
    summary = {}
    for m in models:
        f = frame[frame["model"] == m]
        per_series = f.groupby("series")["mase"].mean()
        summary[m] = {"mase_mean": float(f["mase"].mean()), "mase_median": float(f["mase"].median()),
                      "mase_series_mean": float(per_series.mean()),
                      "beats_seasonal_naive": float(f["beats_seasonal_naive"].mean()),
                      "ms_per_forecast": 1000 * float(f["seconds"].mean()),
                      "forecasts": len(f)}
    result = {"nab_commit": nab.NAB_COMMIT, "series": len(keys), "horizon_steps": HORIZON,
              "train_points": TRAIN, "season": SEASON, "summary": summary,
              "bootstrap": bootstrap_mase(frame, models) if models else {}}
    if coverage_rows:
        cov = pd.DataFrame(coverage_rows)
        result["coverage"] = {"model": coverage_model, "level": LEVEL, "calibration_windows": calibration,
                              "mean": float(cov["coverage"].mean()),
                              "per_series_min": float(cov.groupby("series")["coverage"].mean().min()),
                              "relative_width_mean": float(cov["relative_width"].mean()), "forecasts": len(cov)}
    return result | {"_rows": frame}


def bootstrap_mase(frame: pd.DataFrame, models: list[str], n: int = 2000, seed: int = 0) -> dict:
    """IC à 95 % du MASE moyen (rééchantillonnage des séries) et part des tirages où chaque modèle bat les autres."""
    per = frame.groupby(["model", "series"])["mase"].mean().unstack("series")
    keys = list(per.columns)
    draws = np.random.default_rng(seed).integers(0, len(keys), size=(n, len(keys)))
    values = {m: per.loc[m, keys].to_numpy()[draws].mean(axis=1) for m in models}
    return {m: {"mase_ci95": [float(np.percentile(values[m], 2.5)), float(np.percentile(values[m], 97.5))],
                "beats": {o: float(np.mean(values[m] < values[o])) for o in models if o != m}} for m in models}


def choose(summary: dict, tolerance: float = 0.02) -> str:
    """Règle écrite AVANT les résultats : le plus petit MASE moyen par série ; parmi les modèles à moins
    de 2 % du meilleur, le plus rapide. Un modèle qui ne bat pas « comme la veille » est écarté."""
    eligible = {m: v for m, v in summary.items() if m in REGRESSORS or m == "linear_trend"}
    eligible = {m: v for m, v in eligible.items()
                if v["mase_series_mean"] < summary["seasonal_naive"]["mase_series_mean"]} or eligible
    best = min(v["mase_series_mean"] for v in eligible.values())
    close = [m for m, v in eligible.items() if v["mase_series_mean"] <= best * (1 + tolerance)]
    return min(close, key=lambda m: eligible[m]["ms_per_forecast"])


def format_table(summary: dict) -> str:
    rows = [{"modèle": m, "MASE moyen (par série)": f"{v['mase_series_mean']:.3f}",
             "MASE médian": f"{v['mase_median']:.3f}",
             "bat « comme la veille »": f"{v['beats_seasonal_naive']:.0%}",
             "ms/prévision": f"{v['ms_per_forecast']:.1f}"} for m, v in summary.items()]
    return pd.DataFrame(rows).to_string(index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare 7 modèles de prévision sur les séries AWS de NAB.")
    parser.add_argument("--data", type=Path, default=nab.DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=Path("docs/evaluation/results"))
    parser.add_argument("--models", nargs="+", default=MODELS, choices=MODELS)
    args = parser.parse_args()
    nab.download(args.data, "ops")
    print(f"NAB {nab.NAB_COMMIT[:7]}, séries AWS CloudWatch, horizon {HORIZON} pas (2 h)")
    result = run(args.data, args.models, coverage_model=None)
    result["chosen"] = choose(result["summary"])
    # Couverture de la fourchette du modèle retenu, avec le code de production (ml_forecast),
    # selon le nombre de fenêtres de calibration (3 = ancien réglage, 15 = réglage retenu)
    sensitivity = {w: run(args.data, [], coverage_model=result["chosen"], log=lambda _: None,
                          calibration=w)["coverage"] for w in (3, 8, CALIBRATION)}
    cov = sensitivity[CALIBRATION]
    result["coverage"] = cov
    result["coverage_by_calibration_windows"] = {str(w): c["mean"] for w, c in sensitivity.items()}
    rows = result.pop("_rows")
    args.out.mkdir(parents=True, exist_ok=True)
    rows.to_csv(args.out / "forecast_par_origine.csv", index=False, float_format="%.4g")
    (args.out / "forecast.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(f"\n{result['series']} séries, {result['summary'][args.models[0]]['forecasts']} prévisions par modèle\n")
    print(format_table(result["summary"]))
    print(f"\nModèle retenu : {result['chosen']}  —  couverture de sa fourchette à {cov['level']} % : "
          f"{cov['mean']:.0%} (pire série : {cov['per_series_min']:.0%})")


if __name__ == "__main__":
    main()
