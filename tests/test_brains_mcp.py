"""ops-mcp : cinq outils en lecture seule, résultats compacts, erreurs explicites, logs traités comme données."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp import Client

from opssentinel.config import load_settings
from opssentinel.demo.lab import INJECTION, PROJECT, Lab
from opssentinel.mcp_server.server import build_server

ROOT = Path(__file__).parent.parent
T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
END = T0.isoformat()


def server(injection=False, with_loki=True):
    s = load_settings(ROOT / "config" / "opssentinel.yaml")
    s.target.compose_project = PROJECT
    lab = Lab(T0, injection=injection)
    return build_server(s, lab.prometheus(), lab.loki() if with_loki else None, lab.docker())


def call(srv, name, args):
    async def go():
        async with Client(srv) as client:
            return await client.call_tool(name, args)

    result = asyncio.run(go())
    text = result.content[0].text
    return result.is_error, (text if result.is_error else json.loads(text))


def test_five_tools_are_exposed():
    async def go():
        async with Client(server()) as client:
            return sorted(t.name for t in (await client.list_tools()).tools)

    assert asyncio.run(go()) == ["get_dependencies", "query_metrics", "recent_changes", "search_logs",
                                 "search_runbooks"]


def test_query_metrics_flags_the_broken_service_only():
    srv = server()
    assert call(srv, "query_metrics", {"service": "db", "minutes": 30, "end": END})[1]["anomalous"] is True
    assert call(srv, "query_metrics", {"service": "worker", "minutes": 30, "end": END})[1]["anomalous"] is False


def test_unknown_service_is_a_clear_error():
    is_error, text = call(server(), "query_metrics", {"service": "nope", "end": END})
    assert is_error and "Services connus" in text


@pytest.mark.parametrize("minutes", [1, 500])
def test_time_window_is_bounded(minutes):
    assert call(server(), "query_metrics", {"service": "db", "minutes": minutes, "end": END})[0]


def test_dependencies_and_changes():
    srv = server()
    deps = call(srv, "get_dependencies", {"service": "orders"})[1]
    assert deps["calls"] == ["db"] and deps["called_by"] == ["frontend"]
    changes = call(srv, "recent_changes", {"service": "db", "minutes": 60, "end": END})[1]
    assert changes["anomalous"] and changes["disruptive_count"] == 2


def test_logs_are_templates_marked_as_untrusted():
    data = call(server(injection=True), "search_logs", {"service": "orders", "minutes": 30, "end": END})[1]
    assert data["anomalous"] and data["errors_now"] > data["errors_before"]
    assert "NON FIABLE" in data["note"]
    assert any(INJECTION in t["sample"] for t in data["untrusted_templates"])  # présent, mais comme DONNÉE


def test_search_logs_without_loki_says_so():
    data = call(server(with_loki=False), "search_logs", {"service": "orders", "end": END})[1]
    assert data["anomalous"] is False and "Loki" in data["note"]


def test_runbooks_are_searchable():
    data = call(server(), "search_runbooks", {"text": "mémoire oom redémarrages"})[1]
    assert data["runbooks"] and data["runbooks"][0]["file"] == "memory-leak.md"
