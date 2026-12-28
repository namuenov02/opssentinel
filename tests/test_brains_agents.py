"""Agents LLM + vérificateur + superviseur LangGraph, branchés sur l'API de l'équipe (sans réseau).

Le LLM est remplacé par des faux : on teste le CODE autour du LLM (budget, preuves,
vérification, garde-fou, escalade), qui doit rester sûr quoi que le modèle réponde.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from authhelp import admin_client
from fastapi.testclient import TestClient

from opssentinel.adapters import docker_api
from opssentinel.agents.api_client import OpsApi
from opssentinel.agents.rules import describe_actions
from opssentinel.api.app import create_app
from opssentinel.config import load_settings
from opssentinel.demo.lab import PROJECT, Lab
from opssentinel.demo.scripted_llm import ScriptedLLM
from opssentinel.guardrail import load_allowed_actions
from opssentinel.mcp_server.server import build_server
from opssentinel.oracle.scan import Oracle
from opssentinel.sentinel.scan import Sentinel
from opssentinel.supervisor.graph import Deps, build_graph, handle
from opssentinel.supervisor.watch import Watcher

ROOT = Path(__file__).parent.parent
T0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


def reply(content="", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)],
                           usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5))


def tool(name, args, n=1):
    return SimpleNamespace(id=f"c{n}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))


class FakeLLM:
    """Rejoue une liste de réponses ; une réponse peut être une fonction(messages) -> réponse."""

    def __init__(self, script):
        self.script = list(script)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        return step(kwargs["messages"]) if callable(step) else step


def evidence_ids(messages):
    return [json.loads(m["content"])["evidence_id"] for m in messages
            if m["role"] == "tool" and "evidence_id" in m["content"]]


@pytest.fixture
def world():
    s = load_settings(ROOT / "config" / "opssentinel.yaml")
    s.target.compose_project = PROJECT
    lab = Lab(T0)
    prom, loki, docker = lab.prometheus(), lab.loki(), lab.docker()

    def topology():
        return docker_api.build_topology(docker_api.containers_info(docker, PROJECT))

    incident = Sentinel(s, prom, loki, docker, topology).scan(T0)[0]
    alert = Oracle(s, prom).scan(T0)[0]
    app = create_app()
    api = OpsApi(client=TestClient(app))  # les agents publient avec leur jeton (OPSSENTINEL_AGENT_TOKEN)
    return SimpleNamespace(s=s, prom=prom, loki=loki, docker=docker, topology=topology, incident=incident,
                           alert=alert, api=api, human=admin_client(app),  # un humain relit ce qui a été publié
                           server=build_server(s, prom, loki, docker))


def run(world, llm, kind="incident", api=True):
    deps = Deps(settings=world.s, llm=llm, mcp_server=world.server, api=world.api if api else None)
    source = world.incident if kind == "incident" else world.alert
    return deps, handle(deps, build_graph(deps), kind, source)


def test_incident_ends_as_a_pending_proposal_in_the_team_api(world):
    _, state = run(world, ScriptedLLM())
    assert state["status"] == "awaiting_approval"
    assert state["verification"]["verified"] and not state["verification"]["rejected_claims"]
    http = world.human
    [diagnosis] = http.get("/diagnoses").json()
    assert diagnosis["root_cause_service"] == "db" and len(diagnosis["claims"]) == 3
    for eid in {e for c in diagnosis["claims"] for e in c["evidence_ids"]}:
        assert http.get(f"/evidence/{eid}").status_code == 200  # chaque preuve citée est enregistrée
    [record] = http.get("/proposals").json()
    assert record["status"] == "pending" and record["proposal"]["source_type"] == "incident"
    assert record["dry_run_command"] == ["docker", "restart", "--time", "10", "db"]


def test_risk_alert_goes_to_the_planner(world):
    _, state = run(world, ScriptedLLM(), kind="risk")
    assert state["status"] == "awaiting_approval"
    assert state["proposal"]["source_type"] == "risk_alert" and state["proposal"]["target"] == "worker"
    assert "verification" not in state  # pas de diagnostic à vérifier pour une alerte de risque


def final(claims, proposal=None, root="db"):
    return json.dumps({"diagnosis": {"root_cause_service": root, "root_cause_summary": "db est en panne.",
                                     "claims": claims, "confidence": "medium"}, "proposal": proposal})


def test_invented_evidence_is_rejected_then_escalated(world):
    llm = FakeLLM([reply(final([{"statement": "db est anormal", "evidence_ids": ["ev-deadbeef"]}]))])
    _, state = run(world, llm)
    assert state["status"] == "escalated" and state["returns"] == world.s.agent.max_verifier_returns + 1
    assert "n'existe pas" in state["verification"]["rejected_claims"][0]
    assert world.human.get("/diagnoses").json() == []  # rien de non vérifié n'est publié


def test_a_claim_that_does_not_name_its_service_is_dropped(world):
    def answer(messages):
        ev = evidence_ids(messages)[0]
        return reply(final([{"statement": "db a un CPU anormal.", "evidence_ids": [ev]},
                            {"statement": "orders est la vraie cause.", "evidence_ids": [ev]}]))

    llm = FakeLLM([reply(tool_calls=[tool("query_metrics", {"service": "db"})]), answer])
    _, state = run(world, llm)
    assert state["status"] == "diagnosed"  # pas de proposition : le graphe s'arrête après publication
    assert len(state["verification"]["rejected_claims"]) == 1
    assert [c["statement"] for c in state["diagnosis"]["claims"]] == ["db a un CPU anormal."]


def test_tool_budget_is_enforced(world):
    llm = FakeLLM([reply(tool_calls=[tool("get_dependencies", {"service": "db"})])])  # ne s'arrête jamais
    _, state = run(world, llm)
    assert state["status"] == "escalated" and "budget" in state["reason"]
    assert state["tool_calls"] == world.s.agent.max_tool_calls


def test_invalid_output_twice_escalates(world):
    _, state = run(world, FakeLLM([reply("je pense que c'est db")]))
    assert state["status"] == "escalated" and "sortie invalide" in state["reason"]


def test_llm_outage_escalates_instead_of_crashing(world):
    def boom(messages):
        raise RuntimeError("429 rate limit")

    _, state = run(world, FakeLLM([boom]))
    assert state["status"] == "escalated" and "LLM indisponible" in state["reason"]


def test_proposal_citing_unknown_evidence_is_blocked_before_the_api(world):
    def answer(messages):
        ev = evidence_ids(messages)[0]
        return reply(final([{"statement": "db a un CPU anormal.", "evidence_ids": [ev]}],
                           {"action": "restart_service", "target": "db", "params": {},
                            "justification": "redémarrer db", "evidence_ids": ["ev-00000000"]}))

    llm = FakeLLM([reply(tool_calls=[tool("query_metrics", {"service": "db"})]), answer])
    _, state = run(world, llm)
    assert state["status"] == "blocked" and "inconnues" in state["reason"]
    assert world.human.get("/proposals").json() == []


def test_guardrail_blocks_an_action_outside_the_whitelist(world):
    def answer(messages):
        ev = evidence_ids(messages)[0]
        return reply(final([{"statement": "db a un CPU anormal.", "evidence_ids": [ev]}],
                           {"action": "delete_volume", "target": "db", "params": {},
                            "justification": "tout effacer", "evidence_ids": [ev]}))

    llm = FakeLLM([reply(tool_calls=[tool("query_metrics", {"service": "db"})]), answer])
    _, state = run(world, llm)
    assert state["status"] == "blocked"
    assert world.human.get("/proposals").json()[0]["status"] == "blocked"


def test_observe_mode_never_proposes(world):
    world.s.mode = "observe"
    _, state = run(world, ScriptedLLM())
    assert state["status"] == "diagnosed" and "proposal" not in state


def test_prompt_lists_only_whitelisted_actions():
    text = describe_actions(load_allowed_actions(ROOT / "config" / "allowed_actions.yaml"))
    assert "restart_service" in text and "prune_unused_images" in text and "timeout_seconds (int, 1..60" in text


def test_watcher_does_not_reopen_the_same_incident(world):
    deps = Deps(settings=world.s, llm=ScriptedLLM(), mcp_server=world.server, api=world.api)
    watcher = Watcher(world.s, Sentinel(world.s, world.prom, world.loki, world.docker, world.topology),
                      Oracle(world.s, world.prom), deps)
    assert len(watcher.run_once(T0)) == 2  # un incident + une alerte de risque
    assert watcher.run_once(T0) == []  # même minute : période de grâce
