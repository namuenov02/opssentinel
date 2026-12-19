import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from opssentinel.actuator import Actuator, build_recovery_check, build_runner
from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail, load_allowed_actions

from .db import Database
from .observations import ObservationStore, create_observations_router
from .report import build_incident_report
from .restore import restore_rate_limits
from .store import AuditEvent, ProposalRecord, ProposalStore, Status

DEFAULT_CONFIG = (
    Path(__file__).resolve().parents[3] / "config" / "allowed_actions.yaml"
)
STATIC_DIR = Path(__file__).resolve().parent / "static"
UI_CSP = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'"


class ApproveRequest(BaseModel):
    approved_by: str = Field(min_length=1)


class RejectRequest(BaseModel):
    rejected_by: str = Field(min_length=1)
    reason: str = ""


def create_app(
    guardrail: Guardrail | None = None,
    store: ProposalStore | None = None,
    actuator: Actuator | None = None,
    observations: ObservationStore | None = None,
) -> FastAPI:
    if guardrail is None:
        path = os.environ.get("ALLOWED_ACTIONS_PATH", str(DEFAULT_CONFIG))
        guardrail = Guardrail(load_allowed_actions(path))

    # OPSSENTINEL_DB is a SQLite file path; unset means in memory (lost on restart).
    db: Database | None = None
    if store is None or observations is None:
        db = Database(os.environ.get("OPSSENTINEL_DB", ":memory:"))
    store = store or ProposalStore(db)
    observations = observations or ObservationStore(db)
    restore_rate_limits(guardrail, store)
    # The actuator shares the guardrail so the hourly limits are counted once.
    # build_runner() is dry-run unless ACTUATOR_DRY_RUN=false.
    actuator = actuator or Actuator(
        guardrail, build_runner(), recovery_check=build_recovery_check()
    )
    decision_lock = threading.Lock()
    execute_lock = threading.Lock()

    app = FastAPI(title="OpsSentinel API", version="0.3.0")

    def get_or_404(proposal_id: str) -> ProposalRecord:
        record = store.get(proposal_id)
        if record is None:
            raise HTTPException(status_code=404, detail="proposal not found")
        return record

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/proposals", response_model=ProposalRecord, status_code=201)
    def submit_proposal(proposal: ActionProposal) -> ProposalRecord:
        with decision_lock:
            if store.get(proposal.id) is not None:
                raise HTTPException(status_code=409, detail="proposal already exists")
            decision = guardrail.check(proposal)
            if decision.allowed:
                record = ProposalRecord(
                    proposal=proposal,
                    status="pending",
                    dry_run_command=decision.dry_run_command,
                )
                store.add(record)
                store.log("submitted", proposal.id)
            else:
                record = ProposalRecord(
                    proposal=proposal,
                    status="blocked",
                    guardrail_reasons=decision.reasons,
                )
                store.add(record)
                store.log("blocked", proposal.id, detail="; ".join(decision.reasons))
        return record

    @app.get("/proposals", response_model=list[ProposalRecord])
    def list_proposals(status: Status | None = None) -> list[ProposalRecord]:
        return store.list_records(status)

    @app.get("/proposals/{proposal_id}", response_model=ProposalRecord)
    def get_proposal(proposal_id: str) -> ProposalRecord:
        return get_or_404(proposal_id)

    @app.post("/proposals/{proposal_id}/approve", response_model=ProposalRecord)
    def approve(proposal_id: str, body: ApproveRequest) -> ProposalRecord:
        with decision_lock:
            record = get_or_404(proposal_id)
            if record.status != "pending":
                raise HTTPException(
                    status_code=409,
                    detail=f"proposal is '{record.status}', not pending",
                )
            # Re-check at approval time: the rules may have changed since submission.
            decision = guardrail.check(record.proposal)
            if not decision.allowed:
                record.status = "blocked"
                record.guardrail_reasons = decision.reasons
                store.save(record)
                store.log(
                    "blocked_at_approval",
                    proposal_id,
                    actor=body.approved_by,
                    detail="; ".join(decision.reasons),
                )
                raise HTTPException(status_code=409, detail=decision.reasons)
            record.status = "approved"
            record.dry_run_command = decision.dry_run_command
            record.decided_by = body.approved_by
            record.decided_at = datetime.now(UTC)
            store.save(record)
            store.log("approved", proposal_id, actor=body.approved_by)
        return record

    @app.post("/proposals/{proposal_id}/reject", response_model=ProposalRecord)
    def reject(proposal_id: str, body: RejectRequest) -> ProposalRecord:
        with decision_lock:
            record = get_or_404(proposal_id)
            if record.status != "pending":
                raise HTTPException(
                    status_code=409,
                    detail=f"proposal is '{record.status}', not pending",
                )
            record.status = "rejected"
            record.decided_by = body.rejected_by
            record.decided_at = datetime.now(UTC)
            record.decision_reason = body.reason
            store.save(record)
            store.log(
                "rejected", proposal_id, actor=body.rejected_by, detail=body.reason
            )
        return record

    @app.post("/proposals/{proposal_id}/execute", response_model=ProposalRecord)
    def execute(proposal_id: str) -> ProposalRecord:
        # The lock stops a double click from running the same action twice.
        # The record is read inside the lock, because get() returns a copy.
        with execute_lock:
            record = get_or_404(proposal_id)
            if record.status != "approved":
                raise HTTPException(
                    status_code=409,
                    detail=f"proposal is '{record.status}', not approved",
                )
            if record.decided_by is None or record.decided_at is None:
                raise HTTPException(status_code=409, detail="approval data is missing")
            # Saved before running: after a crash the proposal stays "executing"
            # and can never be run a second time by mistake.
            record.status = "executing"
            store.save(record)
            result = actuator.execute(
                record.proposal, record.decided_by, record.decided_at
            )
            record.result = result
            record.status = "executed" if result.success else "failed"
            store.save(record)
        store.log(
            record.status,
            proposal_id,
            actor=record.decided_by,
            detail=result.output[:200],
        )
        return record

    @app.get("/audit", response_model=list[AuditEvent])
    def audit() -> list[AuditEvent]:
        return store.audit()

    @app.get("/incidents/{incident_id}/report", response_class=PlainTextResponse)
    def incident_report(incident_id: str) -> PlainTextResponse:
        incident = observations.incidents.get(incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        text = build_incident_report(
            incident,
            observations.diagnoses.get(incident_id),
            observations.evidence,
            store.list_records(),
            store.audit(),
            verification=observations.verifications.get(incident_id),
        )
        return PlainTextResponse(
            text,
            media_type="text/markdown; charset=utf-8",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    app.include_router(create_observations_router(observations))
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/ui")

    @app.get("/ui", include_in_schema=False)
    def ui() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={"Content-Security-Policy": UI_CSP},
        )

    return app


app = create_app()