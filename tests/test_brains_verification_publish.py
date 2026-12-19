from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.agents.api_client import OpsApi
from opssentinel.api import create_app
from opssentinel.contracts import (
    Claim,
    Diagnosis,
    Evidence,
    Incident,
    ProbableCause,
    VerificationResult,
)
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


@pytest.fixture
def api() -> OpsApi:
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)))
    return OpsApi(client=TestClient(app))


def publish_diagnosis(api: OpsApi) -> str:
    incident = Incident(
        services_affected=["api"],
        probable_causes=[ProbableCause(service="api", score=0.5, reason="x")],
    )
    evidence = Evidence(tool="query_metrics", params={}, result={"value": 1})
    api.post_incident(incident)
    api.post_evidence(evidence)
    api.post_diagnosis(
        Diagnosis(
            incident_id=incident.id,
            root_cause_service="api",
            root_cause_summary="test",
            claims=[Claim(statement="value is 1", evidence_ids=[evidence.id])],
            confidence="high",
        )
    )
    return incident.id


def test_client_posts_the_verdict(api):
    incident_id = publish_diagnosis(api)
    stored = api.post_verification(
        incident_id, VerificationResult(diagnosis_incident_id=incident_id, verified=True)
    )
    assert stored["verified"] is True


def test_verdict_needs_a_published_diagnosis(api):
    result = VerificationResult(diagnosis_incident_id="inc-none", verified=True)
    with pytest.raises(RuntimeError, match="404"):
        api.post_verification("inc-none", result)


def test_verdict_is_recorded_only_once(api):
    incident_id = publish_diagnosis(api)
    result = VerificationResult(diagnosis_incident_id=incident_id, verified=True)
    api.post_verification(incident_id, result)
    with pytest.raises(RuntimeError, match="409"):
        api.post_verification(incident_id, result)