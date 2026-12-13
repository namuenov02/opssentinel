from collections.abc import Callable
from datetime import UTC, datetime

from opssentinel.contracts import ActionProposal, ActionResult, RecoveryCheck
from opssentinel.guardrail import Guardrail

from .runner import CommandRunner

MAX_OUTPUT_CHARS = 2000
BLOCKED_PREFIX = "blocked by guardrail: "

RecoveryChecker = Callable[[ActionProposal], RecoveryCheck | None]


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + "... [truncated]"


class Actuator:
    def __init__(
        self,
        guardrail: Guardrail,
        runner: CommandRunner,
        recovery_check: RecoveryChecker | None = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        self._guardrail = guardrail
        self._runner = runner
        self._recovery_check = recovery_check
        self._timeout_seconds = timeout_seconds

    def execute(
        self,
        proposal: ActionProposal,
        approved_by: str,
        approved_at: datetime,
    ) -> ActionResult:
        if not approved_by.strip():
            raise ValueError("approved_by is required")

        # Never trust an earlier check: rules or limits may have changed.
        decision = self._guardrail.check(proposal)
        if not decision.allowed or decision.dry_run_command is None:
            return ActionResult(
                proposal_id=proposal.id,
                approved_by=approved_by,
                approved_at=approved_at,
                success=False,
                output=BLOCKED_PREFIX + "; ".join(decision.reasons),
            )

        output = self._runner.run(decision.dry_run_command, self._timeout_seconds)
        # Count every real attempt, even a failed one, against the hourly limit.
        self._guardrail.record_execution(proposal)

        success = output.returncode == 0
        text = output.stdout if success else (output.stderr or output.stdout)

        recovery: RecoveryCheck | None = None
        if success and self._recovery_check is not None:
            try:
                recovery = self._recovery_check(proposal)
            except Exception as exc:  # noqa: BLE001 - a failing check must not hide the result
                recovery = RecoveryCheck(
                    recovered=False, detail=f"recovery check failed: {exc}"
                )

        return ActionResult(
            proposal_id=proposal.id,
            approved_by=approved_by,
            approved_at=approved_at,
            executed_at=datetime.now(UTC),
            success=success,
            output=_truncate(text),
            recovery=recovery,
        )