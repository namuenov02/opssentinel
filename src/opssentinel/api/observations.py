from fastapi import APIRouter, HTTPException

from opssentinel.contracts import Diagnosis, Evidence, Incident, RiskAlert

from .db import Database, ModelMap


class ObservationStore:
    """SQLite-backed store for what the agents produce."""

    def __init__(self, db: Database | None = None) -> None:
        db = db or Database()
        self.incidents = ModelMap(db, "incident", Incident)
        self.alerts = ModelMap(db, "alert", RiskAlert)
        self.evidence = ModelMap(db, "evidence", Evidence)
        self.diagnoses = ModelMap(db, "diagnosis", Diagnosis)  # keyed by incident_id

def create_observations_router(store: ObservationStore) -> APIRouter:
    router = APIRouter()

    @router.post("/incidents", response_model=Incident, status_code=201)
    def add_incident(incident: Incident) -> Incident:
        if incident.id in store.incidents:
            raise HTTPException(status_code=409, detail="incident already exists")
        store.incidents[incident.id] = incident
        return incident

    @router.get("/incidents", response_model=list[Incident])
    def list_incidents() -> list[Incident]:
        items = store.incidents.values()
        return sorted(items, key=lambda i: i.detected_at, reverse=True)

    @router.post("/alerts", response_model=RiskAlert, status_code=201)
    def add_alert(alert: RiskAlert) -> RiskAlert:
        if alert.id in store.alerts:
            raise HTTPException(status_code=409, detail="alert already exists")
        store.alerts[alert.id] = alert
        return alert

    @router.get("/alerts", response_model=list[RiskAlert])
    def list_alerts() -> list[RiskAlert]:
        items = store.alerts.values()
        return sorted(items, key=lambda a: a.created_at, reverse=True)

    @router.post("/evidence", response_model=Evidence, status_code=201)
    def add_evidence(evidence: Evidence) -> Evidence:
        if evidence.id in store.evidence:
            raise HTTPException(status_code=409, detail="evidence already exists")
        store.evidence[evidence.id] = evidence
        return evidence

    @router.get("/evidence/{evidence_id}", response_model=Evidence)
    def get_evidence(evidence_id: str) -> Evidence:
        evidence = store.evidence.get(evidence_id)
        if evidence is None:
            raise HTTPException(status_code=404, detail="evidence not found")
        return evidence

    @router.post("/diagnoses", response_model=Diagnosis, status_code=201)
    def add_diagnosis(diagnosis: Diagnosis) -> Diagnosis:
        if diagnosis.incident_id not in store.incidents:
            raise HTTPException(status_code=404, detail="incident not found")
        if diagnosis.incident_id in store.diagnoses:
            raise HTTPException(status_code=409, detail="incident already diagnosed")
        cited = {e for claim in diagnosis.claims for e in claim.evidence_ids}
        missing = sorted(cited.difference(store.evidence))
        if missing:
            raise HTTPException(status_code=422, detail=f"unknown evidence: {missing}")
        store.diagnoses[diagnosis.incident_id] = diagnosis
        return diagnosis

    @router.get("/diagnoses", response_model=list[Diagnosis])
    def list_diagnoses() -> list[Diagnosis]:
        return list(store.diagnoses.values())

    return router