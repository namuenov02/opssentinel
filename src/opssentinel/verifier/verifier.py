"""Vérificateur (étape 5, BF-07) : du CODE qui contrôle le travail du LLM.

Pour chaque affirmation du diagnostic, chaque preuve citée doit :
1. appartenir à CETTE investigation (une preuve inventée par le LLM n'y est pas) ;
2. donner le même résultat quand on rejoue l'appel d'outil avec les mêmes paramètres ;
3. concerner le service dont parle l'affirmation.
Les affirmations non confirmées sont REJETÉES. Le diagnostic n'est accepté que si
la cause racine reste soutenue par au moins une affirmation confirmée citant une
preuve « anormale » sur ce service.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from opssentinel.agents.evidence import EvidenceLog
from opssentinel.contracts import Claim, Diagnosis, Evidence, VerificationResult


@dataclass
class Verdict:
    result: VerificationResult  # contrat de l'équipe
    accepted: list[Claim]  # affirmations confirmées (les seules gardées dans le diagnostic publié)

    def feedback(self) -> str:
        """Message renvoyé à l'agent quand le diagnostic est refusé."""
        lines = [f"- {r}" for r in self.result.rejected_claims]
        if self.result.details:
            lines.append(f"- {self.result.details}")
        return ("Your diagnosis was REJECTED by the verifier:\n" + "\n".join(lines)
                + "\nCollect the missing evidence with the tools, then answer again with the full JSON.")


def _mentions(text: str, service: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(service)}(?![\w-])", text, re.IGNORECASE) is not None


def verify(diagnosis: Diagnosis, evidence: EvidenceLog, replay: Callable[[Evidence], dict | None]) -> Verdict:
    cache: dict[str, dict | None] = {}

    def check(eid: str) -> tuple[Evidence | None, str]:
        ev = evidence.get(eid)
        if ev is None:
            return None, f"{eid} n'existe pas dans cette investigation"
        if eid not in cache:
            cache[eid] = replay(ev)
        again = cache[eid]
        if again is None:
            return ev, f"{eid} : impossible de rejouer l'appel {ev.tool}"
        for key in ("service", "anomalous"):
            if again.get(key) != ev.result.get(key):
                return ev, f"{eid} : le résultat rejoué diffère ({key})"
        return ev, ""

    accepted: list[Claim] = []
    rejected: list[str] = []
    root_supported = False
    for i, claim in enumerate(diagnosis.claims, start=1):
        cited, problem = [], ""
        for eid in claim.evidence_ids:
            ev, problem = check(eid)
            if problem:
                break
            cited.append(ev)
        if not problem:
            services = {e.result.get("service") for e in cited if e.result.get("service")}
            if services and not any(_mentions(claim.statement, s) for s in services):
                problem = f"les preuves citées concernent {sorted(services)}, que l'affirmation ne nomme pas"
        if problem:
            rejected.append(f"affirmation {i} « {claim.statement[:80]} » : {problem}")
            continue
        accepted.append(claim)
        root_supported = root_supported or any(
            e.result.get("service") == diagnosis.root_cause_service and e.result.get("anomalous") for e in cited
        )
    details = (f"{len(accepted)} affirmation(s) confirmée(s) sur {len(diagnosis.claims)}" if root_supported else
               f"aucune affirmation confirmée ne montre une anomalie sur {diagnosis.root_cause_service}")
    result = VerificationResult(diagnosis_incident_id=diagnosis.incident_id, verified=root_supported,
                                rejected_claims=rejected, details=details)
    return Verdict(result=result, accepted=accepted)
