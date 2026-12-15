"""Sentinel v2 : détecteurs, logs (Drain3), causes probables (PageRank), scan complet sur le labo."""

from datetime import UTC, datetime
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
import pytest

from opssentinel.adapters import docker_api
from opssentinel.config import load_settings
from opssentinel.demo.lab import PROJECT, Lab
from opssentinel.sentinel.detectors import (
    IsolationForestScorer,
    fixed_threshold,
    robust_z,
)
from opssentinel.sentinel.logs import new_patterns, summarize
from opssentinel.sentinel.rca import group_services, rank_causes
from opssentinel.sentinel.scan import Sentinel

ROOT = Path(__file__).parent.parent
T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


@pytest.fixture
def settings():
    s = load_settings(ROOT / "config" / "opssentinel.yaml")
    s.target.compose_project = PROJECT
    return s


def lab_sentinel(settings, with_loki=True):
    lab = Lab(T0)
    docker = lab.docker()

    def topology():
        return docker_api.build_topology(docker_api.containers_info(docker, PROJECT))

    return Sentinel(settings, lab.prometheus(), lab.loki() if with_loki else None, docker, topology)


def test_robust_z_ignores_a_past_spike():
    rng = np.random.default_rng(0)
    baseline = pd.Series(100 + rng.normal(0, 1, 100))
    baseline.iloc[10] = 10_000  # un pic passé ne doit pas déformer la référence
    assert abs(robust_z(baseline, pd.Series([100.5, 99.8]))) < 2
    assert robust_z(baseline, pd.Series([130.0, 131.0])) > 10


def test_robust_z_has_a_floor_on_flat_series():
    flat = pd.Series([50.0] * 60)
    assert robust_z(flat, pd.Series([50.2])) < 1  # +0,4 % sur une série plate : pas une anomalie
    assert fixed_threshold(pd.Series([90.0, 95.0]), limit=80)


def test_isolation_forest_scores_a_multivariate_shift():
    rng = np.random.default_rng(1)
    base = pd.DataFrame({"cpu": rng.normal(0.2, 0.01, 200), "mem": rng.normal(100, 1, 200)})
    normal = pd.DataFrame({"cpu": rng.normal(0.2, 0.01, 10), "mem": rng.normal(100, 1, 10)})
    shifted = pd.DataFrame({"cpu": rng.normal(0.5, 0.01, 10), "mem": rng.normal(140, 1, 10)})
    scorer = IsolationForestScorer()
    assert scorer.score(base, shifted) > scorer.score(base, normal) + 3


def test_drain_turns_lines_into_templates():
    lines = [f"timeout after {d}ms on 10.0.0.{i}" for i, d in enumerate([1203, 98, 450, 77])]
    top = summarize(lines + ["GET /health 200"], top=3)
    assert top[0]["count"] == 4 and "<DUR>" in top[0]["template"] and "<IP>" in top[0]["template"]
    assert new_patterns(["GET /health 200"] * 5, ["GET /health 200", "FATAL out of memory"]) == 1


def test_pagerank_prefers_the_dependency_at_the_bottom_of_the_chain():
    graph = nx.DiGraph([("frontend", "orders"), ("orders", "db")])
    ranked = rank_causes({"frontend": 20.0, "orders": 8.0, "db": 10.0}, graph, {"db": 1})
    assert ranked[0][0] == "db"


def test_far_apart_anomalies_make_two_incidents():
    graph = nx.DiGraph([("a", "b"), ("b", "c"), ("c", "d"), ("d", "e")])
    assert sorted(map(sorted, group_services({"a", "e"}, graph, max_hops=2))) == [["a"], ["e"]]


def test_scan_on_the_lab_finds_db_as_root_cause(settings):
    incidents = lab_sentinel(settings).scan(T0)
    assert len(incidents) == 1
    inc = incidents[0]
    assert inc.probable_causes[0].service == "db"
    assert set(inc.services_affected) == {"db", "orders", "frontend"}  # worker est sain
    assert all(0 <= c.score <= 1 for c in inc.probable_causes)
    assert abs(sum(c.score for c in inc.probable_causes) - 1) < 0.01
    assert any("oom" in change for change in inc.recent_changes)
    assert inc.alerts_count >= 4


def test_scan_works_without_loki(settings):
    inc = lab_sentinel(settings, with_loki=False).scan(T0)[0]
    assert inc.probable_causes[0].service == "db"
    assert "orders" not in inc.services_affected  # ses erreurs ne se voient que dans les logs


def test_quiet_period_gives_no_incident(settings):
    s = lab_sentinel(settings)
    assert s.scan(datetime(2026, 12, 15, 9, 0, tzinfo=UTC)) == []  # une heure avant la panne
