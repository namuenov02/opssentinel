"""Investigator (étape 4, boucle réactive) : consigne et format de sortie.

Le LLM remplit un BROUILLON ; le code y ajoute ce qu'il connaît déjà
(incident_id, id de la proposition, source_type...) : moins de champs à
inventer pour le modèle = moins d'erreurs de format.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from opssentinel.agents.rules import RULES, ProposalDraft
from opssentinel.contracts import Claim, Diagnosis

INVESTIGATOR = """You are the Investigator agent of OpsSentinel, which diagnoses incidents in containerized applications.
Find the most likely ROOT-CAUSE service of the incident and propose at most ONE remediation action.
""" + RULES + """
5. When you are done, answer with ONLY this JSON object (no other text):
{{"diagnosis": {{"root_cause_service": "<service>",
  "root_cause_summary": "<1-2 sentences in French>",
  "claims": [{{"statement": "<one factual sentence in French that names the service>", "evidence_ids": ["ev-1a2b3c4d"]}}],
  "confidence": "<low|medium|high>"}},
 "proposal": {{"action": "<allowed action>", "target": "<service>", "params": {{}},
  "justification": "<French>", "evidence_ids": ["ev-1a2b3c4d"]}} }}
Use "proposal": null if no allowed action fits. Every claim cites the evidence_ids that support it, and at least
one claim is about the root-cause service itself and cites an evidence where "anomalous" is true for that service."""


class DiagnosisDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_cause_service: str
    root_cause_summary: str = Field(min_length=5)
    claims: list[Claim] = Field(min_length=1)
    confidence: Literal["low", "medium", "high"]

    def to_diagnosis(self, incident_id: str, claims: list[Claim] | None = None) -> Diagnosis:
        data = self.model_dump()
        if claims is not None:
            data["claims"] = [c.model_dump() for c in claims]
        return Diagnosis(incident_id=incident_id, **data)


class InvestigatorOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis: DiagnosisDraft
    proposal: ProposalDraft | None = None
