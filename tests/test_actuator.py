from datetime import UTC, datetime
from pathlib import Path

import pytest

from opssentinel.actuator import (
    Actuator,
    CommandOutput,
    DryRunRunner,
    SubprocessRunner,
)
from opssentinel.contracts import ActionProposal, RecoveryCheck
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"


class FailingRunner:
    def run(self, command: list[str], timeout_seconds: float) -> CommandOutput:
        return CommandOutput(returncode=1, stderr="boom")


def make_proposal(action: str = "restart_service", target: str = "api") -> ActionProposal:
    return ActionProposal(
        source_type="incident",
        source_id="inc-1",
        action=action,
        target=target,
        justification="test",
        evidence_ids=["ev-1"],
    )


def make_actuator(runner, recovery_check=None) -> Actuator:
    guardrail = Guardrail(load_allowed_actions(CONFIG))
    return Actuator(guardrail, runner, recovery_check=recovery_check)


def run(actuator: Actuator, proposal: ActionProposal):
    return actuator.execute(proposal, "amine", datetime.now(UTC))


def test_executes_allowed_action():
    runner = DryRunRunner()
    result = run(make_actuator(runner), make_proposal())
    assert result.success
    assert result.approved_by == "amine"
    assert runner.commands == [["docker", "restart", "--time", "10", "api"]]


def test_blocked_action_is_never_executed():
    runner = DryRunRunner()
    result = run(make_actuator(runner), make_proposal(action="delete_everything"))
    assert not result.success
    assert "blocked by guardrail" in result.output
    assert runner.commands == []


def test_rate_limit_blocks_third_execution():
    runner = DryRunRunner()
    actuator = make_actuator(runner)
    proposal = make_proposal()
    assert run(actuator, proposal).success
    assert run(actuator, proposal).success
    third = run(actuator, proposal)
    assert not third.success
    assert len(runner.commands) == 2


def test_failed_command_reports_failure_without_recovery_check():
    called = []
    actuator = make_actuator(
        FailingRunner(),
        recovery_check=lambda p: called.append(p) or RecoveryCheck(recovered=True),
    )
    result = run(actuator, make_proposal())
    assert not result.success
    assert result.output == "boom"
    assert result.recovery is None
    assert called == []


def test_recovery_check_is_used():
    actuator = make_actuator(
        DryRunRunner(),
        recovery_check=lambda p: RecoveryCheck(recovered=True, detail="healthy"),
    )
    result = run(actuator, make_proposal())
    assert result.recovery is not None
    assert result.recovery.recovered


def test_recovery_check_exception_is_reported():
    def broken(proposal):
        raise RuntimeError("prometheus down")

    result = run(make_actuator(DryRunRunner(), recovery_check=broken), make_proposal())
    assert result.success
    assert result.recovery is not None
    assert not result.recovery.recovered
    assert "prometheus down" in result.recovery.detail


def test_approver_is_required():
    with pytest.raises(ValueError):
        make_actuator(DryRunRunner()).execute(
            make_proposal(), "  ", datetime.now(UTC)
        )


def test_subprocess_runner_command_not_found():
    output = SubprocessRunner().run(["definitely-not-a-command-xyz"], 5)
    assert output.returncode == 127


def test_subprocess_runner_timeout():
    output = SubprocessRunner().run(["sleep", "5"], 0.1)
    assert output.returncode == 124