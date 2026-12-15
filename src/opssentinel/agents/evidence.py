"""Registre des preuves d'UNE investigation.

Chaque appel d'outil réussi devient une `Evidence` (contrat de l'équipe) :
- gardée ici en mémoire, pour que le vérificateur sache quelles preuves
  appartiennent VRAIMENT à cette investigation (une preuve inventée par le LLM
  n'y est pas) ;
- publiée vers l'API de l'équipe (POST /evidence) pour la traçabilité : l'API
  refuse ensuite un diagnostic qui cite une preuve inconnue, et le rapport
  d'incident (BF-11) est construit à partir de ces seules preuves.
"""

from __future__ import annotations

from collections.abc import Callable

from opssentinel.contracts import Evidence


class EvidenceLog:
    def __init__(self, publish: Callable[[Evidence], object] | None = None):
        self.items: dict[str, Evidence] = {}
        self.publish = publish

    def add(self, tool: str, params: dict, result: dict) -> Evidence:
        evidence = Evidence(tool=tool, params=params, result=result)
        self.items[evidence.id] = evidence
        if self.publish is not None:
            self.publish(evidence)
        return evidence

    def get(self, evidence_id: str) -> Evidence | None:
        return self.items.get(evidence_id)

    def unknown(self, ids: list[str]) -> list[str]:
        """Identifiants cités qui n'appartiennent pas à cette investigation."""
        return [i for i in ids if i not in self.items]
