"""Oracle v2 : pour chaque ressource configurée et chaque service, prévoir et décider d'alerter.

Sortie : le contrat `RiskAlert` de l'équipe, avec la trajectoire (ForecastPoint :
valeur, borne basse, borne haute) et trois temps avant saturation :
- time_to_saturation_minutes : scénario central ;
- time_to_saturation_low     : scénario pessimiste (la borne HAUTE touche le seuil en premier) ;
- time_to_saturation_high    : scénario optimiste (borne basse), None si hors horizon.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from opssentinel.config import Settings
from opssentinel.contracts import ForecastPoint, RiskAlert
from opssentinel.oracle.forecasting import (
    linear_trend,
    minutes_to_threshold,
    ml_forecast,
    should_alert,
)


class Oracle:
    def __init__(self, settings: Settings, prom):
        self.s = settings
        self.prom = prom

    def scan(self, end: datetime) -> list[RiskAlert]:
        f, label = self.s.forecast, self.s.target.metric_service_label
        start = end - timedelta(minutes=f.history_minutes)
        h = max(1, f.horizon_minutes * 60 // f.step_seconds)
        step_min = f.step_seconds / 60
        alerts = []
        for spec in f.resources:
            frame = self.prom.query_range(self.s.promql(spec.query), label, start, end, f.step_seconds)
            limits = self.prom.query(self.s.promql(spec.limit_query), label, end) if spec.limit_query else {}
            for service in frame.columns:
                y = frame[service].dropna().to_numpy()
                limit = limits.get(service, spec.threshold)
                if limit is None or len(y) < 30:
                    continue  # pas de limite connue ou historique trop court : rien à prévoir
                threshold = limit * spec.threshold_ratio
                if y[-1] >= threshold:
                    continue  # déjà saturé : ce n'est plus de l'anticipation, Sentinel s'en charge
                if len(y) >= h + 30:  # assez d'historique pour le modèle + intervalle conforme
                    pred = ml_forecast(y, h, season=f.season_steps, regressor=f.model,
                                       calibration_windows=f.calibration_windows)
                    mean, lo, hi = (pred[c].to_numpy() for c in ("mean", "lo", "hi"))
                else:  # repli : tendance linéaire + bande qui s'élargit avec l'horizon
                    mean = linear_trend(y, h)
                    band = 2 * float(np.std(np.diff(y[-30:]))) * np.sqrt(np.arange(1, h + 1))
                    lo, hi = mean - band, mean + band
                tte = minutes_to_threshold(mean, threshold, step_min)
                tte_low = minutes_to_threshold(hi, threshold, step_min)
                if not should_alert(tte, tte_low, f.horizon_minutes, f.min_lead_minutes):
                    continue
                every = max(1, h // 24)  # ~24 points suffisent pour tracer la courbe
                alerts.append(
                    RiskAlert(
                        created_at=end,
                        service=service,
                        resource=spec.name,
                        current_value=float(y[-1]),
                        threshold=float(threshold),
                        forecast=[
                            ForecastPoint(timestamp=end + timedelta(seconds=(i + 1) * f.step_seconds),
                                          value=round(float(mean[i]), 3), lower=round(float(lo[i]), 3),
                                          upper=round(float(hi[i]), 3))
                            for i in range(every - 1, h, every)
                        ],
                        time_to_saturation_minutes=tte,
                        time_to_saturation_low=tte_low,
                        time_to_saturation_high=minutes_to_threshold(lo, threshold, step_min),
                    )
                )
        return alerts
