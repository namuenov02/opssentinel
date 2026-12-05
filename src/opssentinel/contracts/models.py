"""Data contracts exchanged between OpsSentinel agents.

Rules:
- extra fields are forbidden (typos fail loudly)
- objects are immutable (frozen)
- any change to this file must be agreed by the whole team
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------- Sentinel -> Incident ----------

class ProbableCause(Contract):
    service: str
    score: float = Field(ge=0.0, le=1.0)
    reason: str


class Incident(Contract):
    id: str = Field(default_factory=lambda: new_id("inc"))
    detected_at: datetime = Field(default_factory=utcnow)
    services_affected: list[str] = Field(min_length=1)
    probable_causes: list[ProbableCause] = Field(min_length=1, max_length=3)
    recent_changes: list[str] = Field(default_factory=list)
    alerts_count: int = Field(default=1, ge=1)


# ---------- Oracle -> RiskAlert ----------

class ForecastPoint(Contract):
    timestamp: datetime
    value: float
    lower: float
    upper: float


class RiskAlert(Contract):
    id: str = Field(default_factory=lambda: new_id("risk"))
    created_at: datetime = Field(default_factory=utcnow)
    service: str
    resource: Literal["disk", "memory", "db_connections", "traffic", "cpu"]
    current_value: float
    threshold: float
    forecast: list[ForecastPoint] = Field(default_factory=list)
    time_to_saturation_minutes: float = Field(ge=0.0)
    time_to_saturation_low: float | None = Field(default=None, ge=0.0)
    time_to_saturation_high: float | None = Field(default=None, ge=0.0)


# ---------- ops-mcp -> Evidence ----------

class Evidence(Contract):
    id: str = Field(default_factory=lambda: new_id("ev"))
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any]
    collected_at: datetime = Field(default_factory=utcnow)


# ---------- Investigator -> Diagnosis ----------

class Claim(Contract):
    statement: str
    evidence_ids: list[str] = Field(min_length=1)


class Diagnosis(Contract):
    incident_id: str
    root_cause_service: str
    root_cause_summary: str
    claims: list[Claim] = Field(min_length=1)
    confidence: Literal["low", "medium", "high"]


# ---------- Verifier -> VerificationResult ----------

class VerificationResult(Contract):
    diagnosis_incident_id: str
    verified: bool
    rejected_claims: list[str] = Field(default_factory=list)
    details: str = ""


# ---------- Investigator / Planner -> ActionProposal ----------

class ActionProposal(Contract):
    id: str = Field(default_factory=lambda: new_id("act"))
    source_type: Literal["incident", "risk_alert"]
    source_id: str
    action: str  # must exist in allowed_actions.yaml
    target: str
    params: dict[str, Any] = Field(default_factory=dict)
    justification: str
    evidence_ids: list[str] = Field(min_length=1)


# ---------- Actuator -> ActionResult ----------

class RecoveryCheck(Contract):
    recovered: bool
    detail: str = ""


class ActionResult(Contract):
    proposal_id: str
    approved_by: str
    approved_at: datetime
    executed_at: datetime = Field(default_factory=utcnow)
    success: bool
    output: str = ""
    recovery: RecoveryCheck | None = None