"""Envoi des objets produits par les cerveaux vers l'API de l'équipe (FastAPI d'Amine).

POST /incidents, /alerts, /evidence, /diagnoses, /proposals : l'API stocke tout
dans SQLite, applique le garde-fou aux propositions (pending ou blocked) et
affiche le tout dans l'interface /ui, où l'humain approuve ou rejette (BF-09).
"""

from __future__ import annotations

from urllib.parse import quote

import httpx
from pydantic import BaseModel

from opssentinel.contracts import (
    ActionProposal,
    Diagnosis,
    Evidence,
    Incident,
    RiskAlert,
    VerificationResult,
)


class OpsApi:
    def __init__(self, base_url: str = "http://127.0.0.1:8000", client: httpx.Client | None = None):
        # client= sert aux tests : TestClient(create_app()) est un httpx.Client sans réseau
        self.http = client or httpx.Client(base_url=base_url, timeout=15)

    def _post(self, path: str, obj: BaseModel) -> dict:
        response = self.http.post(path, json=obj.model_dump(mode="json"))
        if response.status_code >= 400:
            raise RuntimeError(f"API {path} -> {response.status_code}: {response.text[:300]}")
        return response.json()

    def health(self) -> bool:
        try:
            return self.http.get("/health").status_code == 200
        except httpx.HTTPError:
            return False

    def post_incident(self, incident: Incident) -> dict:
        return self._post("/incidents", incident)

    def post_alert(self, alert: RiskAlert) -> dict:
        return self._post("/alerts", alert)

    def post_evidence(self, evidence: Evidence) -> dict:
        return self._post("/evidence", evidence)

    def post_diagnosis(self, diagnosis: Diagnosis) -> dict:
        return self._post("/diagnoses", diagnosis)

    def post_verification(self, incident_id: str, result: VerificationResult) -> dict:
        """Verdict du vérificateur pour un diagnostic déjà publié (une seule fois par incident)."""
        return self._post(f"/diagnoses/{quote(incident_id, safe='')}/verification", result)
    
    def post_proposal(self, proposal: ActionProposal) -> dict:
        """Renvoie l'enregistrement : status 'pending' (garde-fou OK) ou 'blocked' (+ raisons)."""
        return self._post("/proposals", proposal)
