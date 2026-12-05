from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ParamSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(pattern="^(int|float|str)$")
    min: float | None = None
    max: float | None = None
    default: int | float | str | None = None
    choices: list[str] | None = None


class ActionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    allowed_targets: list[str] = Field(min_length=1)
    params: dict[str, ParamSpec] = Field(default_factory=dict)
    max_per_hour: int = Field(default=1, ge=1)
    command: list[str] = Field(min_length=1)


class AllowedActions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actions: dict[str, ActionSpec]


def load_allowed_actions(path: str | Path) -> AllowedActions:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return AllowedActions.model_validate(data)