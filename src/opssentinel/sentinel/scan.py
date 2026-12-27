"""Sentinel v2 : métriques + logs + événements -> signaux -> incidents (BF-02, BF-03).

Une passe de scan :
1. pour chaque métrique configurée, z-score robuste des dernières minutes de chaque service ;
2. taux de lignes d'erreur par service (Loki, si configuré), même z-score ;
3. événements Docker perturbateurs (die, oom, restart...) ;
4. regroupement des services anormaux proches dans le graphe -> un incident par groupe ;
5. classement des causes probables (PageRank) + changements récents.

Sortie : le contrat `Incident` de l'équipe (opssentinel.contracts), inchangé.
La v1 d'Aymane (sentinel/detector.py, z-score simple) reste la méthode de référence.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from opssentinel.adapters import docker_api
from opssentinel.config import Settings
from opssentinel.contracts import Incident, ProbableCause
from opssentinel.sentinel.detectors import metric_score, robust_z
from opssentinel.sentinel.rca import group_services, rank_causes

EVENT_SCORE = {"oom": 10.0, "die": 8.0, "kill": 6.0, "restart": 6.0, "pause": 6.0, "stop": 5.0,
               "update": 4.0, "destroy": 4.0}


@dataclass(frozen=True)
class Signal:
    """Une anomalie élémentaire (interne à Sentinel, ce n'est pas un contrat d'équipe)."""

    service: str
    source: str  # "metric", "log" ou "event"
    name: str  # ex. "cpu", "memory", "errors", "oom"
    score: float  # force de l'anomalie (z-score robuste, ou score fixe pour un événement)

    def short(self) -> str:
        return f"{self.name}({self.score:.1f})"


class Sentinel:
    def __init__(self, settings: Settings, prom, loki, docker_client, topology):
        self.s = settings
        self.prom, self.loki, self.docker = prom, loki, docker_client  # loki peut être None
        self.topology = topology  # fonction sans argument -> nx.DiGraph (rafraîchi à chaque scan)

    def metric_signals(self, start: datetime, end: datetime) -> list[Signal]:
        d, label = self.s.detection, self.s.target.metric_service_label
        recent_points = max(1, d.recent_minutes * 60 // d.step_seconds)
        signals = []
        for name, spec in self.s.metrics.items():
            frame = self.prom.query_range(self.s.promql(spec.query), label, start, end, d.step_seconds)
            for service in frame.columns:
                series = frame[service].dropna()
                if len(series) <= recent_points + 5:
                    continue
                z = metric_score(d.method, series.iloc[:-recent_points], series.iloc[-recent_points:],
                                 spec.min_scale)
                score = abs(z) if spec.direction == "both" else z
                if score >= d.z_threshold:
                    signals.append(Signal(service, "metric", name, round(score, 2)))
        return signals

    def log_signals(self, start: datetime, end: datetime) -> list[Signal]:
        if self.loki is None:
            return []  # pas de Loki déployé : on travaille avec les métriques et les événements
        d, t = self.s.detection, self.s.target
        recent_points = max(1, d.recent_minutes * 60 // d.step_seconds)
        query = (
            f"sum by ({t.log_service_label}) (count_over_time("
            f'{{{t.log_project_label}="{t.compose_project}"}} |~ `{d.error_regex}` [1m]))'
        )
        frame = self.loki.counts(query, t.log_service_label, start, end, d.step_seconds).fillna(0)
        signals = []
        for service in frame.columns:
            series = frame[service]
            recent = series.iloc[-recent_points:]
            z = robust_z(series.iloc[:-recent_points], recent, min_scale=1.0)  # ≥ 1 erreur/min d'écart
            if z >= d.log_z_threshold and recent.mean() >= 1:
                signals.append(Signal(service, "log", "errors", round(z, 2)))
        return signals

    def event_signals(self, since: datetime, end: datetime) -> tuple[list[Signal], list[dict]]:
        events = docker_api.recent_events(self.docker, self.s.target.compose_project, None, since, end)
        signals = [Signal(e["service"], "event", e["action"], EVENT_SCORE[e["action"]])
                   for e in events if e["action"] in EVENT_SCORE]
        return signals, events

    def scan(self, end: datetime) -> list[Incident]:
        d = self.s.detection
        start = end - timedelta(minutes=d.window_minutes)
        signals = self.metric_signals(start, end) + self.log_signals(start, end)
        event_sigs, events = self.event_signals(end - timedelta(minutes=d.recent_minutes * 2), end)
        signals += event_sigs
        if not signals:
            return []
        graph = self.topology()
        best: dict[str, float] = {}
        for sig in signals:
            best[sig.service] = max(best.get(sig.service, 0.0), sig.score)
        changes = Counter(e["service"] for e in events if e["action"] in docker_api.DISRUPTIVE)
        incidents = []
        for group in group_services(set(best), graph, d.group_hops):
            group_signals = [s for s in signals if s.service in group]
            ranked = rank_causes({s: best[s] for s in group}, graph, {s: changes[s] for s in group})[:3]
            total = sum(v for _, v, _ in ranked) or 1.0  # le contrat exige un score entre 0 et 1
            causes = []
            for service, value, why in ranked:
                seen = ", ".join(s.short() for s in group_signals if s.service == service)
                reason = (f"signaux : {seen} ; " if seen else "") + why
                causes.append(ProbableCause(service=service, score=round(value / total, 3), reason=reason))
            incidents.append(
                Incident(
                    detected_at=end,
                    services_affected=sorted(group),
                    probable_causes=causes,
                    recent_changes=[
                        f"{e['at']} {e['service']} {e['action']}"
                        + (f" (code {e['exit_code']})" if e.get("exit_code") else "")
                        for e in events
                        if e["service"] in group
                    ][:10],
                    alerts_count=len(group_signals),
                )
            )
        return incidents
