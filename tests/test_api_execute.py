from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.actuator import Actuator, CommandOutput, DryRunRunner
from opssentinel.api import create_app
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


class FailingRunner:
    def run(self, command: list[str], timeout_seconds: float) -> CommandOutput:
        return CommandOutput(returncode=1, stderr="boom")


def build_client(runner) -> TestClient:
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    actuator = Actuator(guardrail, runner)
    return TestClient(create_app(guardrail=guardrail, actuator=actuator))


@pytest.fixture
def runner() -> DryRunRunner:
    return DryRunRunner()


@pytest.fixture
def client(runner) -> TestClient:
    return build_client(runner)


def submit(client: TestClient) -> str:
    response = client.post(
        "/proposals",
        json={
            "source_type": "incident",
            "source_id": "inc-1",
            "action": "restart_service",
            "target": "api",
            "params": {},
            "justification": "test",
            "evidence_ids": ["ev-1"],
        },
    )
    assert response.status_code == 201
    return response.json()["proposal"]["id"]


def approve(client: TestClient, pid: str) -> None:
    response = client.post(f"/proposals/{pid}/approve", json={"approved_by": "amine"})
    assert response.status_code == 200


def test_execute_approved_proposal(client, runner):
    pid = submit(client)
    approve(client, pid)
    response = client.post(f"/proposals/{pid}/execute")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "executed"
    assert body["result"]["success"] is True
    assert body["result"]["approved_by"] == "amine"
    assert runner.commands == [["docker", "restart", "--time", "10", "api"]]


def test_cannot_execute_pending_proposal(client, runner):
    pid = submit(client)
    response = client.post(f"/proposals/{pid}/execute")
    assert response.status_code == 409
    assert runner.commands == []


def test_cannot_execute_rejected_proposal(client, runner):
    pid = submit(client)
    client.post(f"/proposals/{pid}/reject", json={"rejected_by": "amine"})
    response = client.post(f"/proposals/{pid}/execute")
    assert response.status_code == 409
    assert runner.commands == []


def test_cannot_execute_twice(client, runner):
    pid = submit(client)
    approve(client, pid)
    assert client.post(f"/proposals/{pid}/execute").status_code == 200
    assert client.post(f"/proposals/{pid}/execute").status_code == 409
    assert len(runner.commands) == 1


def test_execute_unknown_proposal_returns_404(client):
    assert client.post("/proposals/nope/execute").status_code == 404


def test_failed_command_sets_failed_status():
    client = build_client(FailingRunner())
    pid = submit(client)
    approve(client, pid)
    body = client.post(f"/proposals/{pid}/execute").json()
    assert body["status"] == "failed"
    assert body["result"]["success"] is False
    assert body["result"]["output"] == "boom"


def test_audit_trail_covers_full_flow(client):
    pid = submit(client)
    approve(client, pid)
    client.post(f"/proposals/{pid}/execute")
    events = [e["event"] for e in client.get("/audit").json()]
    assert events == ["submitted", "approved", "executed"]