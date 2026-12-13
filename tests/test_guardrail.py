from pathlib import Path

import pytest

from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


@pytest.fixture
def guardrail() -> Guardrail:
    return Guardrail(load_allowed_actions(CONFIG))


def proposal(action: str, target: str, params: dict | None = None) -> ActionProposal:
    return ActionProposal(
        source_type="incident",
        source_id="inc-1",
        action=action,
        target=target,
        params=params or {},
        justification="test",
        evidence_ids=["ev-1"],
    )

def test_target_with_trailing_newline_denied(guardrail):
    decision = guardrail.check(proposal("restart_service", "api\n"))
    assert not decision.allowed
    
def test_allowed_action_returns_dry_run(guardrail):
    decision = guardrail.check(proposal("restart_service", "api"))
    assert decision.allowed
    assert decision.dry_run_command == ["docker", "restart", "--time", "10", "api"]


def test_custom_param_is_used(guardrail):
    decision = guardrail.check(
        proposal("restart_service", "api", {"timeout_seconds": 30})
    )
    assert decision.allowed
    assert "30" in decision.dry_run_command


def test_unknown_action_denied(guardrail):
    decision = guardrail.check(proposal("delete_everything", "api"))
    assert not decision.allowed
    assert "not in allowed_actions.yaml" in decision.reasons[0]


def test_shell_injection_in_target_denied(guardrail):
    decision = guardrail.check(proposal("restart_service", "api; rm -rf /"))
    assert not decision.allowed


def test_param_out_of_range_denied(guardrail):
    decision = guardrail.check(
        proposal("restart_service", "api", {"timeout_seconds": 9999})
    )
    assert not decision.allowed


def test_unknown_param_denied(guardrail):
    decision = guardrail.check(proposal("restart_service", "api", {"force": True}))
    assert not decision.allowed


def test_wrong_type_denied(guardrail):
    decision = guardrail.check(
        proposal("restart_service", "api", {"timeout_seconds": "10"})
    )
    assert not decision.allowed


def test_target_not_in_allowed_list_denied(guardrail):
    decision = guardrail.check(proposal("prune_unused_images", "api"))
    assert not decision.allowed


def test_rate_limit(guardrail):
    p = proposal("restart_service", "api")
    for _ in range(2):
        assert guardrail.check(p).allowed
        guardrail.record_execution(p)
    decision = guardrail.check(p)
    assert not decision.allowed
    assert "per hour" in decision.reasons[0]


def test_rate_limit_is_per_target(guardrail):
    p = proposal("restart_service", "api")
    for _ in range(2):
        guardrail.record_execution(p)
    assert guardrail.check(proposal("restart_service", "worker")).allowed