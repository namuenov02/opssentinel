import re
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase

from pydantic import BaseModel, Field

from opssentinel.contracts import ActionProposal

from .config import ActionSpec, AllowedActions, ParamSpec

# Only plain names are accepted for targets and string params.
# This blocks shell metacharacters and path tricks.
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


class GuardrailDecision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    dry_run_command: list[str] | None = None


def _check_value(name: str, spec: ParamSpec, value: object) -> str | None:
    if spec.type == "str":
        if not isinstance(value, str) or not SAFE_NAME.match(value):
            return f"param '{name}' must be a safe string"
    else:
        expected = int if spec.type == "int" else (int, float)
        if isinstance(value, bool) or not isinstance(value, expected):
            return f"param '{name}' must be of type {spec.type}"
        if spec.min is not None and value < spec.min:
            return f"param '{name}' is below the minimum ({spec.min})"
        if spec.max is not None and value > spec.max:
            return f"param '{name}' is above the maximum ({spec.max})"
    if spec.choices is not None and str(value) not in spec.choices:
        return f"param '{name}' must be one of {spec.choices}"
    return None


def _resolve_params(
    spec: ActionSpec, given: dict[str, object]
) -> tuple[dict[str, object], list[str]]:
    errors: list[str] = []
    values: dict[str, object] = {}
    for name in given:
        if name not in spec.params:
            errors.append(f"unknown param '{name}'")
    for name, param in spec.params.items():
        if name in given:
            value = given[name]
        elif param.default is not None:
            value = param.default
        else:
            errors.append(f"missing param '{name}'")
            continue
        error = _check_value(name, param, value)
        if error:
            errors.append(error)
        else:
            values[name] = value
    return values, errors


def _render(spec: ActionSpec, target: str, values: dict[str, object]) -> list[str]:
    replacements = {"target": target, **{k: str(v) for k, v in values.items()}}
    command: list[str] = []
    for token in spec.command:
        for key, value in replacements.items():
            token = token.replace("{" + key + "}", value)
        command.append(token)
    return command


class Guardrail:
    def __init__(self, allowed: AllowedActions) -> None:
        self._allowed = allowed
        self._history: dict[tuple[str, str], deque[datetime]] = defaultdict(deque)

    def _recent_count(self, action: str, target: str, now: datetime) -> int:
        history = self._history[(action, target)]
        while history and now - history[0] > timedelta(hours=1):
            history.popleft()
        return len(history)

    def check(
        self, proposal: ActionProposal, now: datetime | None = None
    ) -> GuardrailDecision:
        now = now or datetime.now(UTC)
        spec = self._allowed.actions.get(proposal.action)
        if spec is None:
            return GuardrailDecision(
                allowed=False,
                reasons=[f"action '{proposal.action}' is not in allowed_actions.yaml"],
            )

        reasons: list[str] = []

        if not SAFE_NAME.match(proposal.target):
            reasons.append("target contains forbidden characters")
        elif not any(fnmatchcase(proposal.target, p) for p in spec.allowed_targets):
            reasons.append(f"target '{proposal.target}' is not allowed for this action")

        values, errors = _resolve_params(spec, proposal.params)
        reasons.extend(errors)

        if self._recent_count(proposal.action, proposal.target, now) >= spec.max_per_hour:
            reasons.append(f"limit of {spec.max_per_hour} per hour reached")

        if reasons:
            return GuardrailDecision(allowed=False, reasons=reasons)

        return GuardrailDecision(
            allowed=True,
            dry_run_command=_render(spec, proposal.target, values),
        )

    def action_names(self) -> list[str]:
        """Les actions de allowed_actions.yaml (affichées dans l'interface)."""
        return sorted(self._allowed.actions)

    def record_execution(
        self, proposal: ActionProposal, now: datetime | None = None
    ) -> None:
        """Call this once an approved action has really been executed."""
        self._history[(proposal.action, proposal.target)].append(now or datetime.now(UTC))