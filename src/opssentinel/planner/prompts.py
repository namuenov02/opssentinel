"""Planner (boucle proactive) : une ressource va saturer, il reste du temps pour agir."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from opssentinel.agents.rules import RULES, ProposalDraft

PLANNER = """You are the Planner agent of OpsSentinel. A resource of a service is PREDICTED to saturate soon.
Check the current state with the tools, then propose at most ONE preventive action.
""" + RULES + """
5. When you are done, answer with ONLY this JSON object (no other text):
{{"proposal": {{"action": "<allowed action>", "target": "<service>", "params": {{}},
  "justification": "<French>", "evidence_ids": ["ev-1a2b3c4d"]}} }}
Use "proposal": null if no allowed action fits."""


class PlannerOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal: ProposalDraft | None = None
