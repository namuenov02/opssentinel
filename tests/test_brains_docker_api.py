"""Lecture de Docker par HTTP : topologie déduite sans toucher à l'application, événements filtrés."""

from datetime import UTC, datetime, timedelta

import httpx

from opssentinel.adapters import docker_api
from opssentinel.demo.lab import PROJECT, Lab

T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def test_topology_comes_from_compose_labels_and_env_host_names():
    docker = Lab(T0).docker()
    graph = docker_api.build_topology(docker_api.containers_info(docker, PROJECT))
    assert sorted(graph.edges) == [("frontend", "orders"), ("orders", "db"), ("worker", "db")]
    assert all("secret" not in str(data) for _, _, data in graph.edges(data=True))  # aucune valeur ne fuit


def test_events_are_filtered_by_service():
    docker = Lab(T0).docker()
    since, until = T0 - timedelta(minutes=10), T0
    assert [e["action"] for e in docker_api.recent_events(docker, PROJECT, None, since, until)] == ["oom", "die", "start"]
    assert docker_api.recent_events(docker, PROJECT, "orders", since, until) == []
    die = docker_api.recent_events(docker, PROJECT, "db", since, until)[1]
    assert die["exit_code"] == "137"


def test_until_is_never_in_the_future():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["until"] = int(request.url.params["until"])
        return httpx.Response(200, text="")

    docker = docker_api.client("unix:///x", transport=httpx.MockTransport(handler))
    now = datetime.now(UTC)
    docker_api.recent_events(docker, PROJECT, None, now - timedelta(minutes=5), now + timedelta(hours=1))
    assert seen["until"] <= int(datetime.now(UTC).timestamp())
