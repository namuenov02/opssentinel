from pathlib import Path

import pytest
from authhelp import admin_client
from fastapi.testclient import TestClient

from opssentinel.api import create_app
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


@pytest.fixture
def client() -> TestClient:
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    return admin_client(create_app(guardrail=guardrail))


def payload(action: str = "restart_service", target: str = "api", **extra) -> dict:
    return {
        "source_type": "incident",
        "source_id": "inc-1",
        "action": action,
        "target": target,
        "params": {},
        "justification": "test",
        "evidence_ids": ["ev-1"],
        **extra,
    }


def submit(client: TestClient, **kwargs) -> dict:
    response = client.post("/proposals", json=payload(**kwargs))
    assert response.status_code == 201
    return response.json()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_allowed_proposal_is_pending_with_dry_run(client):
    record = submit(client)
    assert record["status"] == "pending"
    assert record["dry_run_command"] == ["docker", "restart", "--time", "10", "api"]


def test_unknown_action_is_blocked(client):
    record = submit(client, action="delete_everything")
    assert record["status"] == "blocked"
    assert record["guardrail_reasons"]


def test_approve_flow(client):
    record = submit(client)
    pid = record["proposal"]["id"]
    response = client.post(f"/proposals/{pid}/approve")
    assert response.status_code == 200
    assert response.json()["status"] == "approved"
    assert response.json()["decided_by"] == "amine"
    events = [e["event"] for e in client.get("/audit").json() if e["proposal_id"]]
    assert events == ["submitted", "approved"]


def test_approve_twice_conflicts(client):
    pid = submit(client)["proposal"]["id"]
    client.post(f"/proposals/{pid}/approve")
    response = client.post(f"/proposals/{pid}/approve")
    assert response.status_code == 409


def test_reject_flow(client):
    pid = submit(client)["proposal"]["id"]
    response = client.post(
        f"/proposals/{pid}/reject",
        json={"reason": "too risky"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["decision_reason"] == "too risky"


def test_cannot_approve_blocked_proposal(client):
    pid = submit(client, action="delete_everything")["proposal"]["id"]
    response = client.post(f"/proposals/{pid}/approve")
    assert response.status_code == 409


def test_unknown_proposal_returns_404(client):
    response = client.post("/proposals/nope/approve")
    assert response.status_code == 404


def test_approver_is_the_logged_in_user_not_a_typed_name(client):
    pid = submit(client)["proposal"]["id"]
    response = client.post(f"/proposals/{pid}/approve", json={"approved_by": "someone else"})
    assert response.status_code == 200
    assert response.json()["decided_by"] == "amine"  # le corps est ignoré : l'identité vient de la session


def test_reject_refuses_unknown_fields(client):
    pid = submit(client)["proposal"]["id"]
    response = client.post(f"/proposals/{pid}/reject", json={"rejected_by": "x", "reason": "y"})
    assert response.status_code == 422


def test_filter_by_status(client):
    submit(client)
    submit(client, action="delete_everything")
    pending = client.get("/proposals", params={"status": "pending"}).json()
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"