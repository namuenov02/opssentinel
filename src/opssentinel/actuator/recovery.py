import math
import os
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field

from opssentinel.contracts import ActionProposal, RecoveryCheck
from opssentinel.guardrail.guardrail import SAFE_NAME

from .runner import is_dry_run

DEFAULT_CONFIG = (
    Path(__file__).resolve().parents[3] / "config" / "recovery_checks.yaml"
)


class CheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1)
    initial_delay_seconds: float = Field(default=5.0, ge=0)
    interval_seconds: float = Field(default=5.0, gt=0)
    timeout_seconds: float = Field(default=60.0, gt=0)
    stable_checks: int = Field(default=3, ge=1)


class RecoveryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prometheus_url: str = "http://localhost:9090"
    checks: dict[str, CheckSpec] = Field(default_factory=dict)


def load_recovery_config(path: str | Path) -> RecoveryConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return RecoveryConfig.model_validate(data)


class PrometheusRecoveryCheck:
    """Callable used by the actuator once an action has been executed."""

    def __init__(
        self,
        config: RecoveryConfig,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._client = client or httpx.Client(
            base_url=config.prometheus_url, timeout=10.0
        )
        self._sleep = sleep
        self._monotonic = monotonic

    def __call__(self, proposal: ActionProposal) -> RecoveryCheck | None:
        spec = self._config.checks.get(proposal.action)
        if spec is None:
            return None
        if not SAFE_NAME.match(proposal.target):
            return RecoveryCheck(
                recovered=False, detail="unsafe target name, check skipped"
            )

        query = spec.query.replace("{target}", proposal.target)
        self._sleep(spec.initial_delay_seconds)
        deadline = self._monotonic() + spec.timeout_seconds
        streak = 0
        last = "no probe"
        while True:
            healthy, last = self._probe(query)
            streak = streak + 1 if healthy else 0
            if streak >= spec.stable_checks:
                return RecoveryCheck(
                    recovered=True,
                    detail=f"healthy for {streak} consecutive checks",
                )
            if self._monotonic() >= deadline:
                break
            self._sleep(spec.interval_seconds)
        return RecoveryCheck(
            recovered=False,
            detail=(
                f"not stable within {spec.timeout_seconds:g}s; "
                f"last probe: {last}"
            ),
        )

    def _probe(self, query: str) -> tuple[bool, str]:
        try:
            response = self._client.get("/api/v1/query", params={"query": query})
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            return False, f"prometheus error: {exc.__class__.__name__}"
        if not isinstance(body, dict) or body.get("status") != "success":
            return False, "prometheus returned an error status"
        data = body.get("data") or {}
        if data.get("resultType") != "vector":
            return False, "unexpected result type"
        result = data.get("result") or []
        if not result:
            return False, "query returned no sample"
        try:
            values = [float(item["value"][1]) for item in result]
        except (KeyError, IndexError, TypeError, ValueError):
            return False, "unexpected response format"
        if not all(math.isfinite(v) for v in values):
            return False, "a sample is not a finite number"
        if any(v == 0 for v in values):
            return False, "a sample is 0 (unhealthy)"
        return True, "all samples are non-zero"


def build_recovery_check(
    path: str | Path | None = None,
) -> PrometheusRecoveryCheck | None:
    """Return a checker only for real executions with a config file present."""
    if is_dry_run():
        return None
    config_path = Path(path or os.environ.get("RECOVERY_CHECKS_PATH", DEFAULT_CONFIG))
    if not config_path.exists():
        return None
    config = load_recovery_config(config_path)
    url = os.environ.get("PROMETHEUS_URL")
    if url:
        config = config.model_copy(update={"prometheus_url": url})
    return PrometheusRecoveryCheck(config)