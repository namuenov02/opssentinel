import os
import subprocess
from typing import Protocol

from pydantic import BaseModel


class CommandOutput(BaseModel):
    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    def run(self, command: list[str], timeout_seconds: float) -> CommandOutput: ...


class SubprocessRunner:
    """Really executes the command. No shell is ever involved."""

    def run(self, command: list[str], timeout_seconds: float) -> CommandOutput:
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return CommandOutput(
                returncode=124, stderr=f"timeout after {timeout_seconds}s"
            )
        except FileNotFoundError as exc:
            return CommandOutput(
                returncode=127, stderr=f"command not found: {exc.filename}"
            )
        return CommandOutput(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


class DryRunRunner:
    """Executes nothing, only records the commands that would have run."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def run(self, command: list[str], timeout_seconds: float) -> CommandOutput:
        self.commands.append(command)
        return CommandOutput(returncode=0, stdout="[dry-run] " + " ".join(command))


def is_dry_run() -> bool:
    """Dry-run unless ACTUATOR_DRY_RUN is explicitly set to 'false'."""
    return os.environ.get("ACTUATOR_DRY_RUN", "true").strip().lower() != "false"


def build_runner() -> CommandRunner:
    return DryRunRunner() if is_dry_run() else SubprocessRunner()