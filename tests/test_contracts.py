from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from opssentinel.contracts import (
    ActionProposal,
    ActionResult,
    Claim,
    Diagnosis,
    Evidence,
    Incident,
    ProbableCause,
    RecoveryCheck,
    RiskAlert,
)


def make_incident() -> Incident:
    return Incident(
        services_affected=["api", "postgres"],
        probable_causes=[
            ProbableCause(service="postgres", score=0.8, reason="connections saturated"),
        ],
        recent_changes=["api redeployed 10 min ago"],
    )


def test_incident_ok():
    inc = make_incident()
    assert inc.id.startswith("inc-")
    assert inc.services_affected == ["api", "postgres"]


def test_incident_max_three_causes():
    causes = [ProbableCause(service=f"s{i}", score=0.5, reason="x") for i in range(4)]
    with pytest.raises(ValidationError):
        Incident(services_affected=["api"], probable_causes=causes)


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        Incident(
            services_affected=["api"],
            probable_causes=[ProbableCause(service="api", score=0.5, reason="x")],
            unknown_field=1,
        )


def test_contracts_are_frozen():
    inc = make_incident()
    with pytest.raises(ValidationError):
        inc.alerts_count = 5


def test_risk_alert_ok():
    alert = RiskAlert(
        service="postgres",
        resource="disk",
        current_value=82.0,
        threshold=95.0,
        time_to_saturation_minutes=100.0,
    )
    assert alert.id.startswith("risk-")


def test_risk_alert_unknown_resource():
    with pytest.raises(ValidationError):
        RiskAlert(
            service="x",
            resource="gpu",
            current_value=1,
            threshold=2,
            time_to_saturation_minutes=5,
        )


def test_claim_needs_evidence():
    with pytest.raises(ValidationError):
        Claim(statement="DB is saturated", evidence_ids=[])


def test_diagnosis_roundtrip_json():
    ev = Evidence(tool="query_metrics", params={"service": "postgres"}, result={"conns": 198})
    diag = Diagnosis(
        incident_id="inc-1",
        root_cause_service="postgres",
        root_cause_summary="Connection pool exhausted",
        claims=[Claim(statement="198/200 connections used", evidence_ids=[ev.id])],
        confidence="high",
    )
    assert Diagnosis.model_validate_json(diag.model_dump_json()) == diag


def test_action_proposal_needs_evidence():
    with pytest.raises(ValidationError):
        ActionProposal(
            source_type="incident",
            source_id="inc-1",
            action="restart_service",
            target="api",
            justification="restart",
            evidence_ids=[],
        )


def test_action_result_ok():
    res = ActionResult(
        proposal_id="act-1",
        approved_by="oncall@example.com",
        approved_at=datetime.now(timezone.utc),
        success=True,
        recovery=RecoveryCheck(recovered=True, detail="p95 back to normal"),
    )
    assert res.success