"""Boucle de surveillance RÉELLE : Prometheus/Loki/Docker -> Sentinel + Oracle -> agents -> API.

    uv run python -m opssentinel.supervisor.watch            # un scan toutes les 30 s
    uv run python -m opssentinel.supervisor.watch --once     # un seul scan (pratique pour tester)

Anti-répétition : un même service n'ouvre pas deux dossiers en moins de
`detection.cooldown_minutes` (sinon chaque scan rouvrirait le même incident).
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv

from opssentinel.adapters import docker_api
from opssentinel.adapters.loki import LokiClient
from opssentinel.adapters.prometheus import PrometheusClient
from opssentinel.agents.api_client import OpsApi
from opssentinel.agents.llm import make_llm
from opssentinel.config import Settings, load_settings
from opssentinel.mcp_server.server import build_server
from opssentinel.oracle.scan import Oracle
from opssentinel.sentinel.scan import Sentinel
from opssentinel.supervisor.graph import Deps, build_graph, handle

log = logging.getLogger("opssentinel.watch")


class Watcher:
    def __init__(self, settings: Settings, sentinel: Sentinel, oracle: Oracle, deps: Deps):
        self.s, self.sentinel, self.oracle, self.deps = settings, sentinel, oracle, deps
        self.graph = build_graph(deps)
        self.last_seen: dict[str, datetime] = {}  # clé "incident:<service>" ou "risk:<service>/<ressource>"

    def _fresh(self, key: str, now: datetime) -> bool:
        cooldown = timedelta(minutes=self.s.detection.cooldown_minutes)
        if key in self.last_seen and now - self.last_seen[key] < cooldown:
            return False
        self.last_seen[key] = now
        return True

    def run_once(self, now: datetime | None = None) -> list[dict]:
        now = now or datetime.now(UTC)
        results = []
        for inc in self.sentinel.scan(now):
            if self._fresh(f"incident:{inc.probable_causes[0].service}", now):
                state = handle(self.deps, self.graph, "incident", inc)
                log.info("incident %s -> %s", inc.id, state["status"])
                results.append(state)
        for alert in self.oracle.scan(now):
            if self._fresh(f"risk:{alert.service}/{alert.resource}", now):
                state = handle(self.deps, self.graph, "risk", alert)
                log.info("alerte %s -> %s", alert.id, state["status"])
                results.append(state)
        return results


def main() -> None:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in ("httpx", "drain3", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--every", type=int, default=30, help="secondes entre deux scans")
    args = parser.parse_args()

    s = load_settings()
    prom = PrometheusClient(s.sources.prometheus_url)
    loki = LokiClient(s.sources.loki_url) if s.sources.loki_url else None
    docker = docker_api.client(s.sources.docker_host)

    def topology():
        return docker_api.build_topology(docker_api.containers_info(docker, s.target.compose_project))

    deps = Deps(settings=s, llm=make_llm(s.agent), mcp_server=build_server(s, prom, loki, docker),
                api=OpsApi(s.sources.api_url))
    watcher = Watcher(s, Sentinel(s, prom, loki, docker, topology), Oracle(s, prom), deps)
    while True:
        try:
            watcher.run_once()
        except Exception:  # une source injoignable ne doit pas arrêter la surveillance
            log.exception("scan en échec")
        if args.once:
            break
        time.sleep(args.every)


if __name__ == "__main__":
    main()
