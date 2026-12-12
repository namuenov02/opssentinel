from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opssentinel.actuator import Actuator, DryRunRunner
from opssentinel.api import create_app
from opssentinel.api.db import Database, ModelMap
from opssentinel.api.observations import ObservationStore
from opssentinel.api.store import ProposalRecord, ProposalStore
from opssentinel.contracts import ActionProposal, Incident, ProbableCause
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"

INCIDENT = {
    "services_affected": ["api"],
    "probable_causes": [{"service": "postgres", "score": 0.8, "reason": "x"}],
}


def build(path):
    db = Database(path)
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    store = ProposalStore(db)
    app = create_app(
        guardrail=guardrail,
        store=store,
        actuator=Actuator(guardrail, DryRunRunner()),
        observations=ObservationStore(db),
    )
    return TestClient(app), store, db


def proposal_payload(source_id: str = "inc-1") -> dict:
    return {
        "source_type": "incident",
        "source_id": source_id,
        "action": "restart_service",
        "target": "api",
        "params": {},
        "justification": "test",
        "evidence_ids": ["ev-1"],
    }


def make_record() -> ProposalRecord:
    return ProposalRecord(
        proposal=ActionProposal(**proposal_payload()), status="pending"
    )


def make_incident(incident_id: str) -> Incident:
    return Incident(
        id=incident_id,
        services_affected=["api"],
        probable_causes=[ProbableCause(service="api", score=0.5, reason="x")],
    )


def test_data_survives_a_restart(tmp_path):
    path = tmp_path / "ops.db"
    client, _, db = build(path)
    incident = client.post("/incidents", json=INCIDENT).json()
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
            "claims": [{"statement": "198", "evidence_ids": [evidence["id"]]}],
            "confidence": "high",
        },
    )
    body = {**proposal_payload(incident["id"]), "evidence_ids": [evidence["id"]]}
    pid = client.post("/proposals", json=body).json()["proposal"]["id"]
    client.post(f"/proposals/{pid}/approve", json={"approved_by": "amine"})
    assert client.post(f"/proposals/{pid}/execute").status_code == 200
    db.close()

    client2, _, _ = build(path)
    records = client2.get("/proposals").json()
    assert [r["status"] for r in records] == ["executed"]
    assert records[0]["result"]["success"] is True
    events = [e["event"] for e in client2.get("/audit").json()]
    assert events == ["submitted", "approved", "executed"]
    assert len(client2.get("/incidents").json()) == 1
    assert len(client2.get("/diagnoses").json()) == 1
    assert client2.get(f"/evidence/{evidence['id']}").status_code == 200
    # An action that already ran can never run again after a restart.
    assert client2.post(f"/proposals/{pid}/execute").status_code == 409


def test_database_path_comes_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPSSENTINEL_DB", str(tmp_path / "env.db"))
    first = TestClient(create_app(guardrail=Guardrail(load_allowed_actions(CONFIG))))
    assert first.post("/incidents", json=INCIDENT).status_code == 201
    second = TestClient(create_app(guardrail=Guardrail(load_allowed_actions(CONFIG))))
    assert len(second.get("/incidents").json()) == 1


def test_executing_proposal_cannot_be_run_again():
    client, store, _ = build(":memory:")
    pid = client.post("/proposals", json=proposal_payload()).json()["proposal"]["id"]
    client.post(f"/proposals/{pid}/approve", json={"approved_by": "amine"})
    # Simulate a crash after the status was saved and before the result.
    record = store.get(pid)
    record.status = "executing"
    store.save(record)
    assert client.post(f"/proposals/{pid}/execute").status_code == 409


def test_store_get_returns_a_copy():
    store = ProposalStore(Database())
    record = make_record()
    store.add(record)
    copy = store.get(record.proposal.id)
    copy.status = "approved"
    assert store.get(record.proposal.id).status == "pending"
    store.save(copy)
    assert store.get(record.proposal.id).status == "approved"


def test_audit_keeps_insertion_order():
    store = ProposalStore(Database())
    for event in ("submitted", "approved", "executed"):
        store.log(event, "act-1")
    assert [e.event for e in store.audit()] == ["submitted", "approved", "executed"]


def test_model_map_behaves_like_a_dict():
    items = ModelMap(Database(), "incident", Incident)
    first, second = make_incident("inc-a"), make_incident("inc-b")
    items["inc-a"] = first
    items["inc-b"] = second
    assert list(items) == ["inc-a", "inc-b"]
    assert items["inc-a"] == first
    assert "inc-a" in items
    assert "nope" not in items
    assert len(items) == 2
    del items["inc-a"]
    with pytest.raises(KeyError):
        items["inc-a"]
    with pytest.raises(KeyError):
        del items["inc-a"]


def test_model_map_kinds_do_not_clash():
    db = Database()
    incidents = ModelMap(db, "incident", Incident)
    others = ModelMap(db, "other", Incident)
    incidents["same-id"] = make_incident("same-id")
    assert "same-id" not in others