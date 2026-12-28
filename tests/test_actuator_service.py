"""L'exécuteur séparé : seul à agir, protégé par son jeton, il revérifie le garde-fou ; l'API ne fait que demander."""

from pathlib import Path

import httpx
import pytest
from authhelp import admin_client, agent_client
from fastapi.testclient import TestClient

from opssentinel.actuator import DryRunRunner
from opssentinel.actuator.actuator import BLOCKED_PREFIX
from opssentinel.actuator.service import RemoteActuator, create_actuator_app
from opssentinel.api import create_app
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"
TOKEN = "actuator-token-for-tests-0123456789abcdef"
PROPOSAL = {"source_type": "incident", "source_id": "inc-1", "action": "restart_service", "target": "api",
            "params": {}, "justification": "test", "evidence_ids": ["ev-1"]}
APPROVAL = {"approved_by": "amine", "approved_at": "2026-12-27T10:00:00Z"}


def guardrail() -> Guardrail:
    return Guardrail(load_allowed_actions(CONFIG))


@pytest.fixture
def runner() -> DryRunRunner:
    return DryRunRunner()


@pytest.fixture
def actuator(runner) -> TestClient:
    return TestClient(create_actuator_app(guardrail=guardrail(), runner=runner, recovery_check=None, token=TOKEN))


def test_actuator_refuses_calls_without_its_token(actuator, runner):
    body = {"proposal": PROPOSAL, **APPROVAL}
    assert actuator.post("/execute", json=body).status_code == 401
    assert actuator.post("/execute", json=body, headers={"Authorization": "Bearer " + "x" * 40}).status_code == 401
    assert runner.commands == []


def test_actuator_executes_an_allowed_action(actuator, runner):
    response = actuator.post("/execute", json={"proposal": PROPOSAL, **APPROVAL},
                             headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert response.json()["success"] and response.json()["approved_by"] == "amine"
    assert runner.commands == [["docker", "restart", "--time", "10", "api"]]


def test_actuator_rechecks_the_whitelist_even_if_the_api_is_compromised(actuator, runner):
    forbidden = PROPOSAL | {"action": "delete_volume", "target": "db"}
    response = actuator.post("/execute", json={"proposal": forbidden, **APPROVAL},
                             headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.json()["success"] is False and response.json()["output"].startswith(BLOCKED_PREFIX)
    assert runner.commands == []


def test_actuator_has_no_public_documentation(actuator):
    assert actuator.get("/docs").status_code == 404 and actuator.get("/openapi.json").status_code == 404


def test_actuator_token_must_be_long_enough():
    with pytest.raises(RuntimeError):
        create_actuator_app(guardrail=guardrail(), runner=DryRunRunner(), token="short")


def test_api_delegates_execution_to_the_actuator_service(actuator, runner):
    shared = guardrail()
    remote = RemoteActuator("http://actuator", TOKEN, shared, client=actuator)
    app = create_app(guardrail=shared, actuator=remote)
    pid = agent_client(app).post("/proposals", json=PROPOSAL).json()["proposal"]["id"]
    human = admin_client(app)
    human.post(f"/proposals/{pid}/approve")
    record = human.post(f"/proposals/{pid}/execute").json()
    assert record["status"] == "executed" and record["result"]["approved_by"] == "amine"
    assert runner.commands == [["docker", "restart", "--time", "10", "api"]]
    info = human.get("/info").json()
    assert info["execution"] == "actuator" and info["actuator"] == "live"  # mode annoncé par l'exécuteur


def test_unreachable_actuator_leaves_the_proposal_approved(runner):
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    down = httpx.Client(base_url="http://actuator", transport=httpx.MockTransport(refuse))
    shared = guardrail()
    app = create_app(guardrail=shared, actuator=RemoteActuator("http://actuator", TOKEN, shared, client=down))
    pid = agent_client(app).post("/proposals", json=PROPOSAL).json()["proposal"]["id"]
    human = admin_client(app)
    human.post(f"/proposals/{pid}/approve")
    response = human.post(f"/proposals/{pid}/execute")
    assert response.status_code == 503
    assert human.get(f"/proposals/{pid}").json()["status"] == "approved"  # rien n'a tourné : on pourra réessayer
    assert human.get("/info").json()["actuator"] == "unreachable"  # l'interface l'affiche


def test_api_never_runs_real_commands_itself(monkeypatch):
    monkeypatch.setenv("ACTUATOR_DRY_RUN", "false")
    with pytest.raises(RuntimeError, match="OPSSENTINEL_ACTUATOR_URL"):
        create_app(guardrail=guardrail())


def test_without_actuator_service_the_api_only_simulates():
    app = create_app(guardrail=guardrail())
    assert admin_client(app).get("/info").json()["execution"] == "simulation"
