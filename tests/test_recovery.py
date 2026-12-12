from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from opssentinel.actuator import (
    Actuator,
    DryRunRunner,
    PrometheusRecoveryCheck,
    RecoveryConfig,
    build_recovery_check,
    load_recovery_config,
)
from opssentinel.actuator.recovery import CheckSpec
from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail, load_allowed_actions

ROOT = Path(__file__).parent.parent
ALLOWED = ROOT / "config" / "allowed_actions.yaml"
RECOVERY = ROOT / "config" / "recovery_checks.yaml"
QUERY = 'up{name="{target}"}'


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def vector(value: str | None) -> dict:
    result = [] if value is None else [{"metric": {}, "value": [0, value]}]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def make_check(samples: list[str | None], requests: list | None = None):
    """Prometheus mock that replays `samples`, then repeats the last one."""
    queue = list(samples)

    def handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(200, json=vector(value))

    return build_check(handler)


def build_check(handler) -> PrometheusRecoveryCheck:
    config = RecoveryConfig(
        checks={
            "restart_service": CheckSpec(
                query=QUERY,
                initial_delay_seconds=0,
                interval_seconds=5,
                timeout_seconds=20,
                stable_checks=3,
            )
        }
    )
    client = httpx.Client(
        base_url="http://prom", transport=httpx.MockTransport(handler)
    )
    clock = FakeClock()
    return PrometheusRecoveryCheck(
        config, client=client, sleep=clock.sleep, monotonic=clock.monotonic
    )


def proposal(action: str = "restart_service", target: str = "api") -> ActionProposal:
    return ActionProposal(
        source_type="incident",
        source_id="inc-1",
        action=action,
        target=target,
        justification="test",
        evidence_ids=["ev-1"],
    )


def test_recovers_after_stable_checks():
    requests: list = []
    result = make_check(["1"], requests)(proposal())
    assert result is not None and result.recovered
    assert len(requests) == 3


def test_recovers_after_initial_failures():
    result = make_check([None, "0", "1"])(proposal())
    assert result is not None and result.recovered


def test_streak_resets_on_unhealthy_sample():
    requests: list = []
    result = make_check(["1", "0", "1", "1", "1"], requests)(proposal())
    assert result is not None and result.recovered
    # Without the reset, 3 healthy samples would have been reached after 3 probes.
    assert len(requests) == 5


def test_times_out_when_never_healthy():
    result = make_check([None])(proposal())
    assert result is not None and not result.recovered
    assert "not stable within 20s" in result.detail
    assert "no sample" in result.detail


def test_nan_is_not_healthy():
    result = make_check(["NaN"])(proposal())
    assert result is not None and not result.recovered


def test_prometheus_down_is_reported():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    result = build_check(handler)(proposal())
    assert result is not None and not result.recovered
    assert "prometheus error" in result.detail


def test_action_without_check_returns_none():
    assert make_check(["1"])(proposal(action="prune_unused_images")) is None


def test_unsafe_target_is_never_sent_to_prometheus():
    requests: list = []
    result = make_check(["1"], requests)(proposal(target='api"} or vector(1) #'))
    assert result is not None and not result.recovered
    assert requests == []


def test_target_is_substituted_in_query():
    requests: list = []
    make_check(["1"], requests)(proposal(target="cart"))
    assert requests[0].url.params["query"] == 'up{name="cart"}'


def test_shipped_config_is_valid():
    config = load_recovery_config(RECOVERY)
    assert "restart_service" in config.checks


def test_builder_skips_in_dry_run(monkeypatch):
    monkeypatch.setenv("ACTUATOR_DRY_RUN", "true")
    assert build_recovery_check(RECOVERY) is None


def test_builder_returns_checker_for_real_runs(monkeypatch):
    monkeypatch.setenv("ACTUATOR_DRY_RUN", "false")
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.example:9090")
    assert build_recovery_check(RECOVERY) is not None


def test_builder_without_config_file(monkeypatch, tmp_path):
    monkeypatch.setenv("ACTUATOR_DRY_RUN", "false")
    assert build_recovery_check(tmp_path / "missing.yaml") is None


def test_actuator_attaches_recovery_result():
    guardrail = Guardrail(load_allowed_actions(ALLOWED))
    actuator = Actuator(
        guardrail, DryRunRunner(), recovery_check=make_check(["1"])
    )
    result = actuator.execute(proposal(), "amine", datetime.now(UTC))
    assert result.success
    assert result.recovery is not None and result.recovery.recovered


@pytest.mark.parametrize("value", ["0", "-0"])
def test_zero_is_unhealthy(value):
    result = make_check([value])(proposal())
    assert result is not None and not result.recovered