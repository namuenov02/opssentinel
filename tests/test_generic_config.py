from pathlib import Path

import pytest

from opssentinel.actuator import load_recovery_config
from opssentinel.contracts import ActionProposal
from opssentinel.guardrail import Guardrail, load_allowed_actions

ROOT = Path(__file__).parent.parent
WP = ROOT / "config" / "generic-wordpress"
CONFIG_DIRS = [ROOT / "config", WP]

# Names of services from stacks used during development or testing.
FORBIDDEN_NAMES = ("wordpress", "mysql", "mariadb", "postgres", "redis", "nginx")
SOURCE_SUFFIXES = {".py", ".js", ".html", ".css"}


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


@pytest.fixture
def guardrail() -> Guardrail:
    return Guardrail(load_allowed_actions(WP / "allowed_actions.yaml"))


# ---------- the WordPress configuration ----------


def test_web_restart_is_allowed(guardrail):
    decision = guardrail.check(proposal("restart_wordpress", "wp-web"))
    assert decision.allowed
    assert decision.dry_run_command == ["docker", "restart", "--time", "10", "wp-web"]


def test_database_restart_uses_a_longer_grace_period(guardrail):
    decision = guardrail.check(proposal("restart_database", "wp-db"))
    assert decision.allowed
    assert decision.dry_run_command == ["docker", "restart", "--time", "30", "wp-db"]


def test_each_action_is_bound_to_its_container(guardrail):
    assert not guardrail.check(proposal("restart_database", "wp-web")).allowed
    assert not guardrail.check(proposal("restart_wordpress", "wp-db")).allowed
    assert not guardrail.check(proposal("clean_temp_files", "wp-db")).allowed


def test_containers_of_other_stacks_are_denied(guardrail):
    assert not guardrail.check(proposal("restart_wordpress", "api")).allowed
    assert not guardrail.check(proposal("restart_service", "wp-web")).allowed


def test_database_restart_is_limited_to_once_per_hour(guardrail):
    p = proposal("restart_database", "wp-db")
    assert guardrail.check(p).allowed
    guardrail.record_execution(p)
    assert not guardrail.check(p).allowed


def test_clean_temp_files_command(guardrail):
    decision = guardrail.check(proposal("clean_temp_files", "wp-web"))
    assert decision.allowed
    assert decision.dry_run_command == [
        "docker", "exec", "wp-web", "find", "/tmp", "-type", "f", "-mtime", "+1", "-delete",
    ]


def test_database_recovery_waits_longer_than_web_recovery():
    checks = load_recovery_config(WP / "recovery_checks.yaml").checks
    assert checks["restart_database"].timeout_seconds > checks["restart_wordpress"].timeout_seconds


# ---------- rules for every configuration ----------


@pytest.mark.parametrize("directory", CONFIG_DIRS, ids=lambda path: path.name)
def test_recovery_checks_refer_to_allowed_actions(directory):
    allowed = load_allowed_actions(directory / "allowed_actions.yaml")
    recovery = load_recovery_config(directory / "recovery_checks.yaml")
    assert set(recovery.checks) <= set(allowed.actions)


@pytest.mark.parametrize("directory", CONFIG_DIRS, ids=lambda path: path.name)
def test_recovery_queries_use_the_target_placeholder(directory):
    recovery = load_recovery_config(directory / "recovery_checks.yaml")
    for name, check in recovery.checks.items():
        assert "{target}" in check.query, name


# ---------- genericity ----------


def test_no_service_name_is_hard_coded_in_the_source():
    offenders: list[str] = []
    for path in (ROOT / "src" / "opssentinel").rglob("*"):
        if not path.is_file() or path.suffix not in SOURCE_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8").lower()
        offenders += [f"{path.name}: {name}" for name in FORBIDDEN_NAMES if name in text]
    assert offenders == []