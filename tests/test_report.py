from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.actuator import Actuator, DryRunRunner
from opssentinel.api import create_app
from opssentinel.api.report import build_incident_report
from opssentinel.api.store import AuditEvent, ProposalRecord
from opssentinel.contracts import (
    ActionProposal,
    ActionResult,
    Claim,
    Diagnosis,
    Evidence,
    Incident,
    ProbableCause,
    RecoveryCheck,
)
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"
T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
NOW = T0 + timedelta(hours=1)


def minutes(n: int) -> datetime:
    return T0 + timedelta(minutes=n)


def make_incident() -> Incident:
    return Incident(
        id="inc-1",
        detected_at=T0,
        services_affected=["api", "postgres"],
        probable_causes=[
            ProbableCause(service="postgres", score=0.8, reason="connections saturated")
        ],
        recent_changes=["api redeployed"],
        alerts_count=14,
    )


def make_evidence(result: dict | None = None) -> Evidence:
    return Evidence(
        id="ev-1",
        tool="query_metrics",
        params={"service": "postgres"},
        result=result or {"connections_used": 198},
        collected_at=minutes(2),
    )


def make_diagnosis(
    statement: str = "198 of 200 connections used", evidence_id: str = "ev-1"
) -> Diagnosis:
    return Diagnosis(
        incident_id="inc-1",
        root_cause_service="postgres",
        root_cause_summary="Connection pool exhausted",
        claims=[Claim(statement=statement, evidence_ids=[evidence_id])],
        confidence="high",
    )


def make_record() -> ProposalRecord:
    return ProposalRecord(
        proposal=ActionProposal(
            id="act-1",
            source_type="incident",
            source_id="inc-1",
            action="restart_service",
            target="api",
            justification="Release the stuck connections",
            evidence_ids=["ev-1"],
        ),
        status="executed",
        dry_run_command=["docker", "restart", "--time", "10", "api"],
        decided_by="amine",
        decided_at=minutes(5),
        result=ActionResult(
            proposal_id="act-1",
            approved_by="amine",
            approved_at=minutes(5),
            executed_at=minutes(6),
            success=True,
            output="[dry-run] docker restart --time 10 api",
            recovery=RecoveryCheck(recovered=True, detail="healthy"),
        ),
    )


def make_audit() -> list[AuditEvent]:
    return [
        AuditEvent(at=minutes(3), event="submitted", proposal_id="act-1"),
        AuditEvent(at=minutes(5), event="approved", proposal_id="act-1", actor="amine"),
        AuditEvent(at=minutes(6), event="executed", proposal_id="act-1", actor="amine"),
    ]


def full_report() -> str:
    return build_incident_report(
        make_incident(),
        make_diagnosis(),
        {"ev-1": make_evidence()},
        [make_record()],
        make_audit(),
        now=NOW,
    )


def test_report_has_all_sections_and_data():
    text = full_report()
    for heading in (
        "## Summary",
        "## Timeline",
        "## Diagnosis",
        "## Evidence",
        "## Actions",
        "## Data limits",
    ):
        assert heading in text
    assert "198 of 200 connections used" in text
    assert "restart_service" in text
    assert "connections_used" in text
    assert "amine" in text


def test_timeline_is_chronological_and_not_duplicated():
    text = full_report()
    assert (
        text.index("Incident detected")
        < text.index("collected with")
        < text.index("submitted")
        < text.index("approved by")
        < text.index("executed, succeeded")
    )
    assert text.count("executed, succeeded") == 1


def test_report_without_diagnosis_or_actions():
    text = build_incident_report(make_incident(), None, {}, [], [], now=NOW)
    assert "No diagnosis recorded." in text
    assert "No action was proposed for this incident." in text


def test_missing_evidence_is_flagged():
    text = build_incident_report(
        make_incident(), make_diagnosis(evidence_id="ev-9"), {}, [], [], now=NOW
    )
    assert "(not recorded)" in text
    assert "Not found in the evidence store." in text


def test_untrusted_text_cannot_break_the_layout():
    evidence = make_evidence(result={"log": "```\n# Injected"})
    diagnosis = make_diagnosis(statement="# Hello <b>x</b>\nsecond line")
    text = build_incident_report(
        make_incident(), diagnosis, {"ev-1": evidence}, [], [], now=NOW
    )
    assert "````json" in text
    assert "\\# Hello" in text
    assert "<b>" not in text
    assert "\n# Hello" not in text


def test_naive_datetimes_are_treated_as_utc():
    incident = Incident(
        id="inc-2",
        detected_at=datetime(2026, 12, 10, 10, 0, 0),
        services_affected=["api"],
        probable_causes=[ProbableCause(service="api", score=0.5, reason="x")],
    )
    text = build_incident_report(incident, None, {}, [], [], now=NOW)
    assert "2026-12-10 10:00:00 UTC" in text


def test_other_incidents_actions_are_excluded():
    record = make_record()
    other = record.model_copy(
        update={
            "proposal": record.proposal.model_copy(update={"source_id": "inc-2"}),
        }
    )
    text = build_incident_report(
        make_incident(), None, {}, [other], make_audit(), now=NOW
    )
    assert "No action was proposed for this incident." in text


@pytest.fixture
def client() -> TestClient:
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    actuator = Actuator(guardrail, DryRunRunner())
    return TestClient(create_app(guardrail=guardrail, actuator=actuator))


def test_endpoint_report_after_full_flow(client):
    incident = client.post(
        "/incidents",
        json={
            "services_affected": ["api"],
            "probable_causes": [{"service": "postgres", "score": 0.8, "reason": "x"}],
        },
    ).json()
    evidence = client.post(
        "/evidence",
        json={"tool": "query_metrics", "params": {}, "result": {"connections": 198}},
    ).json()
    client.post(
        "/diagnoses",
        json={
            "incident_id": incident["id"],
            "root_cause_service": "postgres",
            "root_cause_summary": "Pool exhausted",
            "claims": [{"statement": "198 connections", "evidence_ids": [evidence["id"]]}],
            "confidence": "high",
        },
    )
    proposal = client.post(
        "/proposals",
        json={
            "source_type": "incident",
            "source_id": incident["id"],
            "action": "restart_service",
            "target": "api",
            "params": {},
            "justification": "test",
            "evidence_ids": [evidence["id"]],
        },
    ).json()
    pid = proposal["proposal"]["id"]
    client.post(f"/proposals/{pid}/approve", json={"approved_by": "amine"})
    client.post(f"/proposals/{pid}/execute")

    response = client.get(f"/incidents/{incident['id']}/report")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["x-content-type-options"] == "nosniff"
    text = response.text
    assert incident["id"] in text
    assert "restart_service" in text
    assert "approved by amine" in text
    assert "executed, succeeded" in text


def test_endpoint_unknown_incident_returns_404(client):
    assert client.get("/incidents/nope/report").status_code == 404