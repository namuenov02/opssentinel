from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.api import create_app
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(guardrail=Guardrail(load_allowed_actions(CONFIG))))


def seed_diagnosis(client: TestClient) -> str:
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
    response = client.post(
        "/diagnoses",
        json={
            "incident_id": incident["id"],
            "root_cause_service": "postgres",
            "root_cause_summary": "Pool exhausted",
            "claims": [
                {"statement": "198 connections", "evidence_ids": [evidence["id"]]}
            ],
            "confidence": "high",
        },
    )
    assert response.status_code == 201
    return incident["id"]


def verdict(
    incident_id: str, verified: bool = True, rejected: list[str] | None = None
) -> dict:
    return {
        "diagnosis_incident_id": incident_id,
        "verified": verified,
        "rejected_claims": rejected or [],
        "details": "replayed 1 evidence",
    }


def post_verdict(client: TestClient, incident_id: str, body: dict):
    return client.post(f"/diagnoses/{incident_id}/verification", json=body)


def test_verification_is_stored_and_returned(client):
    incident_id = seed_diagnosis(client)
    assert post_verdict(client, incident_id, verdict(incident_id)).status_code == 201
    fetched = client.get(f"/diagnoses/{incident_id}/verification")
    assert fetched.status_code == 200
    assert fetched.json()["verified"] is True


def test_verification_needs_an_existing_diagnosis(client):
    response = post_verdict(client, "inc-missing", verdict("inc-missing"))
    assert response.status_code == 404


def test_verification_must_match_the_incident_in_the_url(client):
    incident_id = seed_diagnosis(client)
    response = post_verdict(client, incident_id, verdict("inc-other"))
    assert response.status_code == 422


def test_verification_is_recorded_only_once(client):
    incident_id = seed_diagnosis(client)
    assert post_verdict(client, incident_id, verdict(incident_id)).status_code == 201
    assert post_verdict(client, incident_id, verdict(incident_id)).status_code == 409


def test_missing_verification_returns_404(client):
    incident_id = seed_diagnosis(client)
    assert client.get(f"/diagnoses/{incident_id}/verification").status_code == 404


def test_report_shows_a_passed_verification(client):
    incident_id = seed_diagnosis(client)
    post_verdict(client, incident_id, verdict(incident_id))
    text = client.get(f"/incidents/{incident_id}/report").text
    assert "Verification: passed" in text


def test_report_shows_rejected_claims(client):
    incident_id = seed_diagnosis(client)
    body = verdict(incident_id, verified=False, rejected=["disk is full"])
    post_verdict(client, incident_id, body)
    text = client.get(f"/incidents/{incident_id}/report").text
    assert "Verification: failed" in text
    assert "disk is full" in text


def test_report_without_verification_says_so(client):
    incident_id = seed_diagnosis(client)
    text = client.get(f"/incidents/{incident_id}/report").text
    assert "Verification: not recorded" in text