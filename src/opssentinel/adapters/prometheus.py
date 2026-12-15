"""Client minimal de l'API HTTP de Prometheus (lecture seule)."""

from __future__ import annotations

from datetime import datetime

import httpx
import pandas as pd


class PrometheusClient:
    def __init__(self, base_url: str, timeout: float = 10.0, transport: httpx.BaseTransport | None = None):
        # transport= sert aux tests : on peut simuler Prometheus sans réseau
        self.http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def _get(self, path: str, params: dict) -> dict:
        response = self.http.get(path, params=params)
        response.raise_for_status()  # 4xx/5xx -> exception explicite
        body = response.json()
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus: {body.get('error', body)}")
        return body["data"]

    def query(self, promql: str, label: str, at: datetime | None = None) -> dict[str, float]:
        """Requête instantanée -> {valeur du label: valeur}."""
        params = {"query": promql}
        if at is not None:
            params["time"] = at.timestamp()
        data = self._get("/api/v1/query", params)
        return {s["metric"].get(label, ""): float(s["value"][1]) for s in data["result"]}

    def query_range(
        self, promql: str, label: str, start: datetime, end: datetime, step_seconds: int
    ) -> pd.DataFrame:
        """Requête sur une période -> DataFrame (index = temps UTC, une colonne par valeur du label)."""
        data = self._get(
            "/api/v1/query_range",
            {"query": promql, "start": start.timestamp(), "end": end.timestamp(), "step": step_seconds},
        )
        columns = {}
        for serie in data["result"]:
            key = serie["metric"].get(label, "")
            times = pd.to_datetime([float(t) for t, _ in serie["values"]], unit="s", utc=True)
            columns[key] = pd.Series([float(v) for _, v in serie["values"]], index=times)
        return pd.DataFrame(columns).sort_index()
