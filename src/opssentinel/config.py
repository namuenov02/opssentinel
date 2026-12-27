"""Configuration des cerveaux (Sentinel, Oracle, ops-mcp, agents LLM).

Règle de généricité : AUCUN nom de service ni requête propre à une application
dans le code. Tout ce qui dépend de l'application surveillée vit dans
config/opssentinel.yaml. Changer d'application = changer de fichier.

Les actions autorisées restent dans config/allowed_actions.yaml (garde-fou de
l'équipe) : ce module ne fait que pointer vers ce fichier.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

Resource = Literal["disk", "memory", "db_connections", "traffic", "cpu"]

_ENV = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")  # ${NOM} ou ${NOM:-défaut}


def expand_env(text: str) -> str:
    """Remplace ${NOM} et ${NOM:-défaut} par la valeur de la variable d'environnement."""

    def repl(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        value = os.environ.get(name, default)
        if value is None:
            raise KeyError(f"Variable d'environnement manquante : {name}")
        return value

    return _ENV.sub(repl, text)


class Sources(BaseModel):
    prometheus_url: str
    loki_url: str | None = None  # vide = pas de Loki : Sentinel travaille sans les logs
    docker_host: str = "unix:///var/run/docker.sock"
    mcp_url: str = "http://127.0.0.1:8765/mcp"
    api_url: str = "http://127.0.0.1:8000"  # l'API de l'équipe (incidents, preuves, propositions)


class Target(BaseModel):
    compose_project: str  # projet Docker Compose de l'application surveillée
    metric_service_label: str = "container_label_com_docker_compose_service"
    log_service_label: str = "service_name"
    log_project_label: str = "compose_project"


class Detection(BaseModel):
    window_minutes: int = 30  # historique utilisé comme référence « normale »
    recent_minutes: int = 3  # fenêtre jugée (les dernières minutes)
    step_seconds: int = 15
    method: Literal["zscore", "robust_z"] = "zscore"  # choisi par l'étude NAB (detection_study)
    z_threshold: float = 7.4  # seuil des métriques, réglé par validation croisée sur NAB
    log_z_threshold: float = 4.0  # seuil du taux d'erreurs dans les logs (z robuste, hors étude NAB)
    error_regex: str = "(?i)(error|exception|fatal|panic|timeout|refused)"
    group_hops: int = 2  # deux services anormaux à ≤ 2 sauts = même incident
    cooldown_minutes: int = 15


class MetricSpec(BaseModel):
    query: str  # PromQL : une série par service ($SVC, $PROJECT remplacés au chargement)
    min_scale: float = 0.0  # plancher d'échelle : évite les faux positifs sur une série presque plate
    direction: Literal["up", "both"] = "up"  # "both" : une chute est aussi anormale (ex. trafic)


class ResourceSpec(BaseModel):
    name: Resource
    query: str  # PromQL : une série par service
    limit_query: str | None = None  # PromQL : la limite par service (ex. limite mémoire)
    threshold: float | None = None  # ou une limite fixe
    threshold_ratio: float = 0.95  # on alerte avant 100 %


class Forecast(BaseModel):
    horizon_minutes: int = 120
    min_lead_minutes: int = 10  # en dessous, trop tard pour anticiper : c'est le réactif qui gère
    history_minutes: int = 360
    step_seconds: int = 60
    season_steps: int = 60  # nombre de pas dans un cycle de trafic (labo : 60 ; production : 1440)
    model: Literal["ridge", "lightgbm", "random_forest", "svr"] = "ridge"  # choisi par l'étude (forecast_study)
    calibration_windows: int = 15  # fenêtres de calibration de la fourchette conforme
    resources: list[ResourceSpec] = Field(default_factory=list)


class Agent(BaseModel):
    # Mêmes variables que le .env.example de l'équipe : LLM_PROVIDER, LLM_MODEL
    provider: Literal["groq", "ollama"] = "groq"
    model: str = "openai/gpt-oss-20b"
    temperature: float = 0.0
    max_tool_calls: int = 12
    max_verifier_returns: int = 2
    max_tokens: int = 1500


class Paths(BaseModel):
    allowed_actions: Path = Path("config/allowed_actions.yaml")  # fichier de l'équipe (garde-fou)
    runbooks_dir: Path = Path("config/runbooks")


class Settings(BaseModel):
    mode: Literal["observe", "propose"] = "propose"
    sources: Sources
    target: Target
    metrics: dict[str, MetricSpec]
    detection: Detection = Detection()
    forecast: Forecast = Forecast()
    agent: Agent = Agent()
    paths: Paths = Paths()

    def promql(self, template: str) -> str:
        """Remplace $SVC et $PROJECT dans une requête du fichier de config."""
        return template.replace("$SVC", self.target.metric_service_label).replace(
            "$PROJECT", self.target.compose_project
        )


def load_settings(path: str | Path | None = None) -> Settings:
    path = Path(path or os.environ.get("OPSSENTINEL_CONFIG", "config/opssentinel.yaml"))
    data = yaml.safe_load(expand_env(path.read_text(encoding="utf-8")))
    settings = Settings.model_validate(data)
    # Chemins relatifs = relatifs à la racine du dépôt (config/.. ), d'où qu'on lance la commande
    root = path.resolve().parent.parent
    for name in ("allowed_actions", "runbooks_dir"):
        value = getattr(settings.paths, name)
        if not value.is_absolute():
            setattr(settings.paths, name, root / value)
    return settings
