from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from opssentinel.actuator import Actuator, DryRunRunner
from opssentinel.actuator.actuator import BLOCKED_PREFIX
from opssentinel.api import create_app
from opssentinel.api.db import Database
from opssentinel.api.observations import ObservationStore
from opssentinel.api.restore import restore_rate_limits
from opssentinel.api.store import ProposalRecord, ProposalStore
from opssentinel.contracts import ActionProposal, ActionResult
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"
NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)


def make_proposal(pid: str) -> ActionProposal:
    return ActionProposal(
        id=pid,
        source_type="incident",
        source_id="inc-1",
        action="restart_service",
        target="api",
        justification="test",
        evidence_ids=["ev-1"],
    )


def stored(
    store: ProposalStore,
    pid: str,
    status: str,
    executed_at: datetime | None = None,
    output: str = "ok",
    success: bool = True,
) -> None:
    result = None
    if executed_at is not None:
        result = ActionResult(
            proposal_id=pid,
            approved_by="amine",
            approved_at=executed_at,
            executed_at=executed_at,
            success=success,
            output=output,
        )
    store.add(
        ProposalRecord(proposal=make_proposal(pid), status=status, result=result)
    )


def new_guardrail() -> Guardrail:
    return Guardrail(load_allowed_actions(CONFIG))


def allowed_now(guardrail: Guardrail) -> bool:
    return guardrail.check(make_proposal("act-new"), now=NOW).allowed


def test_recent_executions_are_counted():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(store, "act-1", "executed", NOW - timedelta(minutes=10))
    stored(store, "act-2", "executed", NOW - timedelta(minutes=5))
    assert restore_rate_limits(guardrail, store, now=NOW) == 2
    assert not allowed_now(guardrail)  # restart_service allows 2 per hour


def test_old_executions_are_ignored():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(store, "act-1", "executed", NOW - timedelta(hours=2))
    stored(store, "act-2", "executed", NOW - timedelta(hours=3))
    assert restore_rate_limits(guardrail, store, now=NOW) == 0
    assert allowed_now(guardrail)


def test_failed_commands_are_counted():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(store, "act-1", "failed", NOW - timedelta(minutes=3), "boom", success=False)
    assert restore_rate_limits(guardrail, store, now=NOW) == 1


def test_guardrail_blocked_results_are_not_counted():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(
        store,
        "act-1",
        "failed",
        NOW - timedelta(minutes=3),
        BLOCKED_PREFIX + "limit reached",
        success=False,
    )
    assert restore_rate_limits(guardrail, store, now=NOW) == 0


def test_interrupted_execution_is_counted():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(store, "act-1", "executing")
    assert restore_rate_limits(guardrail, store, now=NOW) == 1


def test_proposals_that_never_ran_are_not_counted():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    for status in ("pending", "approved", "rejected", "blocked"):
        stored(store, f"act-{status}", status)
    assert restore_rate_limits(guardrail, store, now=NOW) == 0


def test_unordered_history_is_pruned_correctly():
    store, guardrail = ProposalStore(Database()), new_guardrail()
    stored(store, "act-1", "executed", NOW - timedelta(minutes=5))
    stored(store, "act-2", "executed", NOW - timedelta(minutes=50))
    restore_rate_limits(guardrail, store, now=NOW)
    # 55 minutes later only the most recent execution is still inside the hour.
    later = NOW + timedelta(minutes=55)
    assert guardrail.check(make_proposal("act-new"), now=later).allowed


def build(path: Path) -> tuple[TestClient, Database]:
    db = Database(path)
    guardrail = new_guardrail()
    app = create_app(
        guardrail=guardrail,
        store=ProposalStore(db),
        actuator=Actuator(guardrail, DryRunRunner()),
        observations=ObservationStore(db),
    )
    return TestClient(app), db


def run_once(client: TestClient) -> None:
    payload = {
        "source_type": "incident",
        "source_id": "inc-1",
        "action": "restart_service",
        "target": "api",
        "params": {},
        "justification": "test",
        "evidence_ids": ["ev-1"],
    }
    pid = client.post("/proposals", json=payload).json()["proposal"]["id"]
    client.post(f"/proposals/{pid}/approve", json={"approved_by": "amine"})
    assert client.post(f"/proposals/{pid}/execute").status_code == 200


def test_limit_survives_an_api_restart(tmp_path):
    path = tmp_path / "ops.db"
    client, db = build(path)
    run_once(client)
    run_once(client)
    db.close()

    restarted, _ = build(path)
    blocked = restarted.post(
        "/proposals",
        json={
            "source_type": "incident",
            "source_id": "inc-1",
            "action": "restart_service",
            "target": "api",
            "params": {},
            "justification": "after restart",
            "evidence_ids": ["ev-1"],
        },
    ).json()
    assert blocked["status"] == "blocked"
    assert "per hour" in blocked["guardrail_reasons"][0]