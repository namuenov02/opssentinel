from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from opssentinel.contracts import ActionProposal, ActionResult

from .db import Database, ModelMap

Status = Literal[
    "pending", "approved", "rejected", "blocked", "executing", "executed", "failed"
]


class ProposalRecord(BaseModel):
    proposal: ActionProposal
    status: Status
    dry_run_command: list[str] | None = None
    guardrail_reasons: list[str] = Field(default_factory=list)
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    result: ActionResult | None = None


class AuditEvent(BaseModel):
    at: datetime
    event: str
    proposal_id: str
    actor: str | None = None
    detail: str = ""


class ProposalStore:
    """SQLite-backed store.

    `get` returns a copy: after changing a record, call `save(record)`.
    """

    def __init__(self, db: Database | None = None) -> None:
        self._db = db or Database()
        self._records = ModelMap(self._db, "proposal", ProposalRecord)

    def save(self, record: ProposalRecord) -> None:
        self._records[record.proposal.id] = record

    def add(self, record: ProposalRecord) -> None:
        self.save(record)

    def get(self, proposal_id: str) -> ProposalRecord | None:
        return self._records.get(proposal_id)

    def list_records(self, status: Status | None = None) -> list[ProposalRecord]:
        records = list(self._records.values())
        if status is not None:
            records = [r for r in records if r.status == status]
        return records

    def log(
        self,
        event: str,
        proposal_id: str,
        actor: str | None = None,
        detail: str = "",
    ) -> None:
        entry = AuditEvent(
            at=datetime.now(UTC),
            event=event,
            proposal_id=proposal_id,
            actor=actor,
            detail=detail,
        )
        self._db.execute(
            "INSERT INTO audit (data) VALUES (?)", (entry.model_dump_json(),)
        )

    def audit(self) -> list[AuditEvent]:
        rows = self._db.query_all("SELECT data FROM audit ORDER BY seq")
        return [AuditEvent.model_validate_json(row[0]) for row in rows]