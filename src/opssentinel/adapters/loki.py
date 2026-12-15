"""Client minimal de l'API HTTP de Loki (lecture seule)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pandas as pd


def _ns(t: datetime) -> int:
    return int(t.timestamp() * 1e9)  # Loki compte en nanosecondes


class LokiClient:
    def __init__(self, base_url: str, timeout: float = 15.0, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def _get(self, params: dict) -> dict:
        response = self.http.get("/loki/api/v1/query_range", params=params)
        response.raise_for_status()
        return response.json()["data"]

    def lines(self, logql: str, start: datetime, end: datetime, limit: int = 300) -> list[tuple[datetime, str]]:
        """Lignes de logs (les plus récentes d'abord) -> [(date, texte)]."""
        data = self._get(
            {"query": logql, "start": _ns(start), "end": _ns(end), "limit": limit, "direction": "backward"}
        )
        out = []
        for stream in data["result"]:
            for ts, line in stream["values"]:
                out.append((datetime.fromtimestamp(int(ts) / 1e9, tz=UTC), line))
        return sorted(out, key=lambda x: x[0], reverse=True)

    def counts(self, logql_metric: str, label: str, start: datetime, end: datetime, step_seconds: int) -> pd.DataFrame:
        """Requête métrique LogQL (ex. count_over_time) -> DataFrame, une colonne par valeur du label."""
        data = self._get({"query": logql_metric, "start": _ns(start), "end": _ns(end), "step": step_seconds})
        columns = {}
        for serie in data["result"]:
            times = pd.to_datetime([float(t) for t, _ in serie["values"]], unit="s", utc=True)
            columns[serie["metric"].get(label, "")] = pd.Series([float(v) for _, v in serie["values"]], index=times)
        return pd.DataFrame(columns).sort_index()
