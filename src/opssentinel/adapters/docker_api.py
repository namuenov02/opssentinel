"""Lecture de l'API Docker : événements récents et topologie des services.

Aucune modification n'est faite ici : uniquement des requêtes GET.
On parle directement à l'API HTTP du moteur Docker avec httpx (déjà dans les
dépendances de l'équipe) au lieu d'ajouter le SDK `docker` : une dépendance de
moins, et on voit exactement quelles requêtes partent.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import httpx
import networkx as nx

PROJECT = "com.docker.compose.project"
SERVICE = "com.docker.compose.service"
DEPENDS_ON = "com.docker.compose.depends_on"
DISRUPTIVE = {"die", "oom", "kill", "restart", "stop", "pause", "update", "destroy"}
_TOKEN = re.compile(r"[^A-Za-z0-9_.-]+")


def client(docker_host: str, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """unix:///var/run/docker.sock (socket local) ou tcp://hôte:port (proxy en lecture seule)."""
    base = "http://docker"
    if docker_host.startswith(("tcp://", "http://")):
        base = docker_host.replace("tcp://", "http://", 1)
    elif transport is None:
        transport = httpx.HTTPTransport(uds=docker_host.removeprefix("unix://"))
    return httpx.Client(base_url=base, transport=transport, timeout=10)


def _get(api: httpx.Client, path: str, params: dict | None = None) -> httpx.Response:
    response = api.get(path, params=params)
    response.raise_for_status()
    return response


def containers_info(api: httpx.Client, project: str) -> list[dict]:
    """Services du projet Compose surveillé : nom, variables d'env, dépendances déclarées."""
    filters = json.dumps({"label": [f"{PROJECT}={project}"]})
    infos = []
    for c in _get(api, "/containers/json", {"all": "true", "filters": filters}).json():
        labels = c.get("Labels") or {}
        detail = _get(api, f"/containers/{c['Id']}/json").json()
        infos.append(
            {
                "service": labels.get(SERVICE, (c.get("Names") or ["/?"])[0].lstrip("/")),
                "env": (detail.get("Config") or {}).get("Env") or [],
                "depends_on": labels.get(DEPENDS_ON, ""),
                "status": c.get("State", ""),
            }
        )
    return infos


def build_topology(infos: list[dict]) -> nx.DiGraph:
    """Graphe « appelant -> appelé », déduit SANS toucher au code de l'application :
    1) le label depends_on posé par Docker Compose ;
    2) les variables d'environnement qui contiennent le nom d'un autre service
       (ex. DB_HOST=db:5432 => l'appelant dépend de « db »).
    Seuls les noms d'hôtes sont extraits : les valeurs des variables ne sortent jamais d'ici.
    """
    graph = nx.DiGraph()
    names = {i["service"] for i in infos}
    graph.add_nodes_from(names)
    for info in infos:
        src = info["service"]
        for item in filter(None, info["depends_on"].split(",")):
            dst = item.split(":")[0]
            if dst in names and dst != src:
                graph.add_edge(src, dst, via="depends_on")
        for var in info["env"]:
            value = var.split("=", 1)[1] if "=" in var else ""
            for token in _TOKEN.split(value):
                if token in names and token != src:
                    graph.add_edge(src, token, via="env")
    return graph


def recent_events(
    api: httpx.Client, project: str, service: str | None, since: datetime, until: datetime
) -> list[dict]:
    """Événements Docker des conteneurs du projet entre since et until (redémarrages, OOM, arrêts...).

    PIÈGE : si `until` est dans le futur, Docker garde la connexion ouverte jusqu'à cette date.
    On le borne donc à « maintenant ».
    """
    until = min(until, datetime.now(UTC))
    labels = [f"{PROJECT}={project}"] + ([f"{SERVICE}={service}"] if service else [])
    params = {
        "since": int(since.timestamp()),
        "until": int(until.timestamp()),
        "filters": json.dumps({"type": ["container"], "label": labels}),
    }
    events = []
    for raw in _get(api, "/events", params).text.splitlines():  # un objet JSON par ligne
        if not raw.strip():
            continue
        ev = json.loads(raw)
        action = ev.get("Action", "")
        if action.startswith(("exec_", "top", "attach", "resize")):
            continue  # bruit : commandes de diagnostic, pas des changements
        attrs = ev.get("Actor", {}).get("Attributes", {})
        events.append(
            {
                "at": datetime.fromtimestamp(ev["time"], tz=UTC).isoformat(timespec="seconds"),
                "service": attrs.get(SERVICE, attrs.get("name", "?")),
                "action": action,
                "exit_code": attrs.get("exitCode"),
                "image": attrs.get("image"),
            }
        )
    return events
