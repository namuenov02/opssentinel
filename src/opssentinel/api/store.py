from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from opssentinel.contracts import ActionProposal, ActionResult

Status = Literal["pending", "approved", "rejected", "blocked", "executed", "failed"]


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
    """In-memory store. A database can replace it later without API changes."""

    def __init__(self) -> None:
        self._records: dict[str, ProposalRecord] = {}
        self._audit: list[AuditEvent] = []

    def add(self, record: ProposalRecord) -> None:
        self._records[record.proposal.id] = record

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
        self._audit.append(
            AuditEvent(
                at=datetime.now(UTC),
                event=event,
                proposal_id=proposal_id,
                actor=actor,
                detail=detail,
            )
        )

    def audit(self) -> list[AuditEvent]:
        return list(self._audit)