"""L'exécuteur comme service séparé : le SEUL composant qui a le droit d'agir sur les conteneurs.

Architecture du cahier des charges (étape 8) : l'API reçoit la décision humaine, mais ne touche jamais à
Docker. Elle demande l'exécution à ce service, qui :
- n'accepte que les appels portant le jeton OPSSENTINEL_ACTUATOR_TOKEN ;
- revérifie lui-même la liste blanche, les paramètres et les limites horaires (défense en profondeur :
  même une API compromise ne ferait exécuter qu'une action autorisée et bornée) ;
- exécute la commande sans shell, puis contrôle le retour à la normale (Prometheus) ;
- ne lit jamais le contenu des logs et ne publie aucun port vers l'extérieur (voir docker-compose.yml).

    uv run opssentinel-actuator          # 127.0.0.1:8081, simulation (dry-run) sauf ACTUATOR_DRY_RUN=false
"""

from __future__ import annotations

import hmac
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from opssentinel.contracts import ActionProposal, ActionResult
from opssentinel.guardrail import Guardrail, load_allowed_actions

from .actuator import BLOCKED_PREFIX, Actuator, RecoveryChecker
from .recovery import build_recovery_check
from .runner import CommandRunner, build_runner, is_dry_run

DEFAULT_ACTIONS = Path(__file__).resolve().parents[3] / "config" / "allowed_actions.yaml"
MIN_TOKEN_LENGTH = 32


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal: ActionProposal
    approved_by: str
    approved_at: datetime


def _check_token(token: str) -> str:
    if len(token) < MIN_TOKEN_LENGTH:
        raise RuntimeError(f"OPSSENTINEL_ACTUATOR_TOKEN doit faire au moins {MIN_TOKEN_LENGTH} caractères "
                           "(générer : uv run opssentinel-admin token)")
    return token


def create_actuator_app(
    guardrail: Guardrail | None = None,
    runner: CommandRunner | None = None,
    recovery_check: RecoveryChecker | None = None,
    token: str | None = None,
) -> FastAPI:
    token = _check_token(token if token is not None else os.environ.get("OPSSENTINEL_ACTUATOR_TOKEN", ""))
    if guardrail is None:
        guardrail = Guardrail(load_allowed_actions(os.environ.get("ALLOWED_ACTIONS_PATH", str(DEFAULT_ACTIONS))))
    actuator = Actuator(guardrail, runner or build_runner(),
                        recovery_check=recovery_check if recovery_check is not None else build_recovery_check())
    lock = threading.Lock()  # une action à la fois : jamais deux redémarrages concurrents
    mode = "dry-run" if runner is None and is_dry_run() else "live"

    app = FastAPI(title="OpsSentinel actuator", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)

    def authorize(authorization: str | None) -> None:
        scheme, _, sent = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(sent.encode(), token.encode()):
            raise HTTPException(status_code=401, detail="invalid actuator token",
                                headers={"WWW-Authenticate": "Bearer"})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": mode}

    @app.post("/execute", response_model=ActionResult)
    def execute(body: ExecuteRequest, authorization: str | None = Header(default=None)) -> ActionResult:
        authorize(authorization)
        if not body.approved_by.strip():
            raise HTTPException(status_code=422, detail="approved_by is required")
        with lock:
            return actuator.execute(body.proposal, body.approved_by, body.approved_at)

    return app


class ActuatorUnavailable(RuntimeError):
    """L'exécuteur ne répond pas : rien n'a été exécuté, la proposition reste approuvée."""


class RemoteActuator:
    """Côté API : elle DEMANDE l'exécution, l'exécuteur revérifie, décide et agit."""

    remote = True

    def __init__(self, base_url: str, token: str, guardrail: Guardrail,
                 client: httpx.Client | None = None, timeout_seconds: float = 300.0) -> None:
        self._token = _check_token(token)
        self._guardrail = guardrail
        self._http = client or httpx.Client(base_url=base_url, timeout=timeout_seconds)
        # Sonde d'état courte ; un client fourni par l'appelant garde ses propres délais.
        self._probe = {"timeout": 2.0} if client is None else {}

    def mode(self) -> str:
        """Mode annoncé par l'exécuteur lui-même : "dry-run", "live", ou "unreachable"."""
        try:
            response = self._http.get("/health", **self._probe)
            return str(response.json().get("mode", "unreachable")) if response.status_code == 200 else "unreachable"
        except (httpx.HTTPError, ValueError):
            return "unreachable"

    def execute(self, proposal: ActionProposal, approved_by: str, approved_at: datetime) -> ActionResult:
        body = ExecuteRequest(proposal=proposal, approved_by=approved_by, approved_at=approved_at)
        try:
            response = self._http.post("/execute", json=body.model_dump(mode="json"),
                                       headers={"Authorization": f"Bearer {self._token}"})
        except httpx.ConnectError as exc:
            raise ActuatorUnavailable(f"actuator unreachable: {exc.__class__.__name__}") from exc
        except httpx.HTTPError as exc:  # délai dépassé, coupure : on ne sait pas si l'action a eu lieu
            return ActionResult(proposal_id=proposal.id, approved_by=approved_by, approved_at=approved_at,
                                executed_at=datetime.now(UTC), success=False,
                                output=f"actuator error ({exc.__class__.__name__}): check the target by hand")
        if response.status_code >= 500:  # erreur pendant l'exécution : issue inconnue, on ne relance pas
            return ActionResult(proposal_id=proposal.id, approved_by=approved_by, approved_at=approved_at,
                                executed_at=datetime.now(UTC), success=False,
                                output=f"actuator error (HTTP {response.status_code}): check the target by hand")
        if response.status_code != 200:  # appel refusé (jeton, validation) : rien n'a été exécuté
            raise ActuatorUnavailable(f"actuator refused the call: HTTP {response.status_code}")
        result = ActionResult.model_validate(response.json())
        if not result.output.startswith(BLOCKED_PREFIX):
            self._guardrail.record_execution(proposal)  # l'API compte aussi, pour ses contrôles d'approbation
        return result


def main() -> None:
    import uvicorn
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True), override=False)
    host = os.environ.get("OPSSENTINEL_ACTUATOR_HOST", "127.0.0.1")
    port = int(os.environ.get("OPSSENTINEL_ACTUATOR_PORT", "8081"))
    uvicorn.run(create_actuator_app(), host=host, port=port)


if __name__ == "__main__":
    main()
