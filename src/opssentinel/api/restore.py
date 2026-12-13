from datetime import UTC, datetime, timedelta

from opssentinel.actuator.actuator import BLOCKED_PREFIX
from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail

from .store import ProposalStore

WINDOW = timedelta(hours=1)


def restore_rate_limits(
    guardrail: Guardrail, store: ProposalStore, now: datetime | None = None
) -> int:
    """Rebuild the guardrail's hourly counters from the stored results.

    Returns how many executions were counted.
    """
    now = now or datetime.now(UTC)
    events: list[tuple[datetime, ActionProposal]] = []
    for record in store.list_records():
        result = record.result
        if result is None:
            if record.status == "executing":
                # Crash during execution: assume the command ran.
                events.append((now, record.proposal))
            continue
        if result.output.startswith(BLOCKED_PREFIX):
            continue  # the guardrail refused it, nothing ran
        at = result.executed_at
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if now - at <= WINDOW:
            events.append((at, record.proposal))
    # The guardrail prunes from the oldest end, so entries must be in order.
    events.sort(key=lambda event: event[0])
    for at, proposal in events:
        guardrail.record_execution(proposal, now=at)
    return len(events)