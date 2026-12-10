from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.api import create_app
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


@pytest.fixture
def client() -> TestClient:
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    return TestClient(create_app(guardrail=guardrail))


def incident_payload(**extra) -> dict:
    return {
        "services_affected": ["api"],
        "probable_causes": [{"service": "postgres", "score": 0.8, "reason": "x"}],
        **extra,
    }


def add_incident(client: TestClient) -> str:
    response = client.post("/incidents", json=incident_payload())
    assert response.status_code == 201
    return response.json()["id"]


def add_evidence(client: TestClient) -> str:
    response = client.post(
        "/evidence",
        json={"tool": "query_metrics", "params": {}, "result": {"connections": 198}},
    )
    assert response.status_code == 201
    return response.json()["id"]


def diagnosis_payload(incident_id: str, evidence_id: str) -> dict:
    return {
        "incident_id": incident_id,
        "root_cause_service": "postgres",
        "root_cause_summary": "Connection pool exhausted",
        "claims": [{"statement": "198 connections", "evidence_ids": [evidence_id]}],
        "confidence": "high",
    }


def test_incident_is_listed(client):
    incident_id = add_incident(client)
    listed = client.get("/incidents").json()
    assert [i["id"] for i in listed] == [incident_id]


def test_duplicate_incident_conflicts(client):
    payload = incident_payload(id="inc-fixed")
    assert client.post("/incidents", json=payload).status_code == 201
    assert client.post("/incidents", json=payload).status_code == 409


def test_alert_is_listed(client):
    payload = {
        "service": "postgres",
        "resource": "disk",
        "current_value": 82.0,
        "threshold": 95.0,
        "time_to_saturation_minutes": 100,
    }
    assert client.post("/alerts", json=payload).status_code == 201
    assert len(client.get("/alerts").json()) == 1


def test_evidence_lookup_and_404(client):
    evidence_id = add_evidence(client)
    assert client.get(f"/evidence/{evidence_id}").json()["tool"] == "query_metrics"
    assert client.get("/evidence/nope").status_code == 404


def test_diagnosis_ok(client):
    body = diagnosis_payload(add_incident(client), add_evidence(client))
    assert client.post("/diagnoses", json=body).status_code == 201
    assert len(client.get("/diagnoses").json()) == 1


def test_diagnosis_unknown_incident(client):
    body = diagnosis_payload("inc-missing", add_evidence(client))
    assert client.post("/diagnoses", json=body).status_code == 404


def test_diagnosis_unknown_evidence(client):
    body = diagnosis_payload(add_incident(client), "ev-missing")
    assert client.post("/diagnoses", json=body).status_code == 422


def test_incident_diagnosed_only_once(client):
    body = diagnosis_payload(add_incident(client), add_evidence(client))
    assert client.post("/diagnoses", json=body).status_code == 201
    assert client.post("/diagnoses", json=body).status_code == 409


def test_ui_is_served_with_csp(client):
    response = client.get("/ui")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "default-src 'self'" in response.headers["content-security-policy"]


def test_static_assets_are_served(client):
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_root_redirects_to_ui(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui"