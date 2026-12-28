"""API et interface web d'OpsSentinel : incidents, alertes, diagnostics, propositions, décisions humaines.

Sécurité (cahier des charges, section 7.2) :
- chaque route exige une identité (session humaine ou jeton d'agent) et une permission (voir auth.py) ;
- l'auteur d'une décision est l'utilisateur connecté, jamais un nom saisi à la main ;
- l'API ne touche jamais à Docker : l'exécution est demandée au service séparé de l'exécuteur
  (OPSSENTINEL_ACTUATOR_URL). Sans exécuteur configuré, elle ne fait que simuler (dry-run).
"""

import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from opssentinel.actuator import Actuator, DryRunRunner, is_dry_run
from opssentinel.actuator.service import ActuatorUnavailable, RemoteActuator
from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail, load_allowed_actions

from .auth import Auth, AuthConfig, Principal, create_auth_router
from .db import Database
from .observations import ObservationStore, create_observations_router
from .report import build_incident_report
from .restore import restore_rate_limits
from .store import AuditEvent, ProposalRecord, ProposalStore, Status

VERSION = "1.0.0"
DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "config" / "allowed_actions.yaml"
STATIC_DIR = Path(__file__).resolve().parent / "static"
log = logging.getLogger("opssentinel.api")
UI_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
          "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=500)


class SystemInfo(BaseModel):
    version: str
    execution: str  # "simulation" (dry-run dans l'API) ou "actuator" (service séparé)
    actuator: str | None = None  # mode annoncé par l'exécuteur : "dry-run", "live" ou "unreachable"
    allowed_actions: list[str]


def build_executor(guardrail: Guardrail) -> Actuator | RemoteActuator:
    """Exécuteur distant si OPSSENTINEL_ACTUATOR_URL est défini, sinon simulation locale.

    L'API ne lance jamais de vraie commande elle-même : demander l'exécution réelle sans exécuteur séparé
    est une erreur de configuration, signalée au démarrage plutôt que découverte pendant un incident.
    """
    url = os.environ.get("OPSSENTINEL_ACTUATOR_URL", "").strip()
    if url:
        return RemoteActuator(url, os.environ.get("OPSSENTINEL_ACTUATOR_TOKEN", ""), guardrail)
    if not is_dry_run():
        raise RuntimeError("ACTUATOR_DRY_RUN=false : l'exécution réelle passe uniquement par le service "
                           "séparé de l'exécuteur. Définir OPSSENTINEL_ACTUATOR_URL (voir le README).")
    return Actuator(guardrail, DryRunRunner())


def create_app(
    guardrail: Guardrail | None = None,
    store: ProposalStore | None = None,
    actuator: Actuator | RemoteActuator | None = None,
    observations: ObservationStore | None = None,
    auth_config: AuthConfig | None = None,
    db: Database | None = None,
) -> FastAPI:
    if guardrail is None:
        guardrail = Guardrail(load_allowed_actions(os.environ.get("ALLOWED_ACTIONS_PATH", str(DEFAULT_CONFIG))))

    # OPSSENTINEL_DB est un fichier SQLite ; absent = en mémoire (perdu au redémarrage).
    if db is None:
        db = Database(os.environ.get("OPSSENTINEL_DB", ":memory:"))
    store = store or ProposalStore(db)
    observations = observations or ObservationStore(db)
    restore_rate_limits(guardrail, store)
    # L'exécuteur local partage le garde-fou : les limites horaires sont comptées une seule fois.
    actuator = actuator or build_executor(guardrail)
    execution = "actuator" if getattr(actuator, "remote", False) else "simulation"

    auth = Auth(db, auth_config or AuthConfig.from_env(),
                audit=lambda event, actor=None, detail="": store.log(event, "", actor=actor, detail=detail))
    auth.bootstrap_admin()
    if not auth.users.count("admin"):
        log.warning("No administrator account yet. Run `uv run opssentinel-admin init` (then restart) "
                    "or `uv run opssentinel-admin create-user <name> --role admin`.")
    can = auth.require
    # Qui a le droit d'appeler chaque route (voir auth.PERMISSIONS)
    Reader = Annotated[Principal, Depends(can("read"))]
    Submitter = Annotated[Principal, Depends(can("proposal:submit"))]
    Decider = Annotated[Principal, Depends(can("proposal:decide"))]
    Executor = Annotated[Principal, Depends(can("proposal:execute"))]
    Auditor = Annotated[Principal, Depends(can("audit"))]

    decision_lock = threading.Lock()
    execute_lock = threading.Lock()

    app = FastAPI(title="OpsSentinel API", version=VERSION,
                  description="Detection, diagnosis and anticipation of incidents, with human approval.")
    app.state.auth = auth
    app.state.store = store

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith(("/auth", "/users", "/proposals", "/audit")):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def get_or_404(proposal_id: str) -> ProposalRecord:
        record = store.get(proposal_id)
        if record is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        return record

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/info", response_model=SystemInfo, tags=["system"])
    def info(principal: Reader) -> SystemInfo:
        mode = actuator.mode() if isinstance(actuator, RemoteActuator) else None
        return SystemInfo(version=VERSION, execution=execution, actuator=mode,
                          allowed_actions=guardrail.action_names())

    @app.post("/proposals", response_model=ProposalRecord, status_code=201, tags=["proposals"])
    def submit_proposal(proposal: ActionProposal,
                        principal: Submitter) -> ProposalRecord:
        with decision_lock:
            if store.get(proposal.id) is not None:
                raise HTTPException(status_code=409, detail="proposal already exists")
            decision = guardrail.check(proposal)
            if decision.allowed:
                record = ProposalRecord(proposal=proposal, status="pending", dry_run_command=decision.dry_run_command)
                store.add(record)
                store.log("submitted", proposal.id, actor=principal.name)
            else:
                record = ProposalRecord(proposal=proposal, status="blocked", guardrail_reasons=decision.reasons)
                store.add(record)
                store.log("blocked", proposal.id, actor=principal.name, detail="; ".join(decision.reasons))
        return record

    @app.get("/proposals", response_model=list[ProposalRecord], tags=["proposals"])
    def list_proposals(principal: Reader, status: Status | None = None) -> list[ProposalRecord]:
        return store.list_records(status)

    @app.get("/proposals/{proposal_id}", response_model=ProposalRecord, tags=["proposals"])
    def get_proposal(proposal_id: str, principal: Reader) -> ProposalRecord:
        return get_or_404(proposal_id)

    @app.post("/proposals/{proposal_id}/approve", response_model=ProposalRecord, tags=["proposals"])
    def approve(proposal_id: str, principal: Decider) -> ProposalRecord:
        with decision_lock:
            record = get_or_404(proposal_id)
            if record.status != "pending":
                raise HTTPException(status_code=409, detail=f"proposal is '{record.status}', not pending")
            # Revérifié à l'approbation : les règles ou les limites ont pu changer depuis la soumission.
            decision = guardrail.check(record.proposal)
            if not decision.allowed:
                record.status = "blocked"
                record.guardrail_reasons = decision.reasons
                store.save(record)
                store.log("blocked_at_approval", proposal_id, actor=principal.name, detail="; ".join(decision.reasons))
                raise HTTPException(status_code=409, detail=decision.reasons)
            record.status = "approved"
            record.dry_run_command = decision.dry_run_command
            record.decided_by = principal.name
            record.decided_at = datetime.now(UTC)
            store.save(record)
            store.log("approved", proposal_id, actor=principal.name)
        return record

    @app.post("/proposals/{proposal_id}/reject", response_model=ProposalRecord, tags=["proposals"])
    def reject(proposal_id: str, principal: Decider, body: RejectRequest | None = None) -> ProposalRecord:
        reason = (body.reason if body else "").strip()
        with decision_lock:
            record = get_or_404(proposal_id)
            if record.status != "pending":
                raise HTTPException(status_code=409, detail=f"proposal is '{record.status}', not pending")
            record.status = "rejected"
            record.decided_by = principal.name
            record.decided_at = datetime.now(UTC)
            record.decision_reason = reason
            store.save(record)
            store.log("rejected", proposal_id, actor=principal.name, detail=reason)
        return record

    @app.post("/proposals/{proposal_id}/execute", response_model=ProposalRecord, tags=["proposals"])
    def execute(proposal_id: str, principal: Executor) -> ProposalRecord:
        # Le verrou empêche un double clic de lancer deux fois la même action.
        with execute_lock:
            record = get_or_404(proposal_id)
            if record.status != "approved":
                raise HTTPException(status_code=409, detail=f"proposal is '{record.status}', not approved")
            if record.decided_by is None or record.decided_at is None:
                raise HTTPException(status_code=409, detail="approval data is missing")
            # Enregistré AVANT d'agir : après une panne, la proposition reste « executing » et ne peut
            # jamais être relancée par erreur.
            record.status = "executing"
            store.save(record)
            try:
                result = actuator.execute(record.proposal, record.decided_by, record.decided_at)
            except ActuatorUnavailable as exc:
                record.status = "approved"  # rien n'a été exécuté : on pourra réessayer
                store.save(record)
                store.log("execution_unavailable", proposal_id, actor=principal.name, detail=str(exc))
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            record.result = result
            record.status = "executed" if result.success else "failed"
            store.save(record)
        store.log(record.status, proposal_id, actor=principal.name,
                  detail=f"approved by {record.decided_by}: {result.output[:200]}")
        return record

    @app.get("/audit", response_model=list[AuditEvent], tags=["audit"])
    def audit(principal: Auditor) -> list[AuditEvent]:
        return store.audit()

    @app.get("/incidents/{incident_id}/report", response_class=PlainTextResponse, tags=["observations"])
    def incident_report(incident_id: str, principal: Reader) -> PlainTextResponse:
        incident = observations.incidents.get(incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        text = build_incident_report(incident, observations.diagnoses.get(incident_id), observations.evidence,
                                     store.list_records(), store.audit(),
                                     verification=observations.verifications.get(incident_id))
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8",
                                 headers={"X-Content-Type-Options": "nosniff"})

    app.include_router(create_auth_router(auth))
    app.include_router(create_observations_router(observations, read=can("read"), write=can("observe:write")))
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def page(name: str) -> FileResponse:
        return FileResponse(STATIC_DIR / name, headers={"Content-Security-Policy": UI_CSP, "Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ui")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> RedirectResponse:
        return RedirectResponse("/static/favicon.svg")

    @app.get("/login", include_in_schema=False)
    def login_page(request: Request) -> Response:
        if auth.session_principal(request) is not None:
            return RedirectResponse("/ui")
        return page("login.html")

    @app.get("/ui", include_in_schema=False)
    def ui(request: Request) -> Response:
        if auth.session_principal(request) is None:
            return RedirectResponse("/login")
        return page("index.html")

    return app


class _App:
    """`uvicorn opssentinel.api.app:app` : l'application n'est construite qu'au démarrage du serveur.

    Importer ce module (les tests le font) ne lit donc ni le fichier .env ni la base de données.
    """

    def __init__(self) -> None:
        self._app: FastAPI | None = None
        self._lock = threading.Lock()

    def _build(self) -> FastAPI:
        with self._lock:
            if self._app is None:
                from dotenv import find_dotenv, load_dotenv

                load_dotenv(find_dotenv(usecwd=True), override=False)
                self._app = create_app()
        return self._app

    async def __call__(self, scope, receive, send) -> None:
        await self._build()(scope, receive, send)


app = _App()


def main() -> None:
    """`uv run opssentinel-api` : lit .env puis sert l'API (127.0.0.1:8000 par défaut)."""
    import uvicorn
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True), override=False)
    host = os.environ.get("OPSSENTINEL_API_HOST", "127.0.0.1")
    port = int(os.environ.get("OPSSENTINEL_API_PORT", "8000"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
