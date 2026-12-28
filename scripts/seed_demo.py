"""Load demo data into a running API, as the agents would (service token from .env).

Usage: uv run python scripts/seed_demo.py
"""

import os
import sys

import httpx
from dotenv import find_dotenv, load_dotenv

BASE = os.environ.get("OPSSENTINEL_API_URL", "http://127.0.0.1:8000")


def post(client: httpx.Client, path: str, payload: dict) -> dict:
    response = client.post(path, json=payload)
    response.raise_for_status()
    return response.json()


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    token = os.environ.get("OPSSENTINEL_AGENT_TOKEN")
    if not token:
        sys.exit("OPSSENTINEL_AGENT_TOKEN is missing: run `uv run opssentinel-admin init` first.")
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=BASE, timeout=10, headers=headers) as client:
        ev_metrics = post(client, "/evidence", {
            "tool": "query_metrics",
            "params": {"service": "postgres"},
            "result": {"connections_used": 198, "connections_max": 200},
        })
        ev_logs = post(client, "/evidence", {
            "tool": "search_logs",
            "params": {"service": "api"},
            "result": {"template": "FATAL: too many clients already", "count": 412},
        })
        incident = post(client, "/incidents", {
            "services_affected": ["api", "postgres"],
            "probable_causes": [
                {"service": "postgres", "score": 0.82, "reason": "connections saturated"},
                {"service": "api", "score": 0.11, "reason": "recent redeploy"},
            ],
            "recent_changes": ["api redeployed 12 min ago"],
            "alerts_count": 14,
        })
        post(client, "/diagnoses", {
            "incident_id": incident["id"],
            "root_cause_service": "postgres",
            "root_cause_summary": "Connection pool exhausted after the api redeploy.",
            "claims": [
                {"statement": "198 of 200 connections are used",
                 "evidence_ids": [ev_metrics["id"]]},
                {"statement": "api logs show 412 'too many clients' errors",
                 "evidence_ids": [ev_logs["id"]]},
            ],
            "confidence": "high",
        })
        post(client, "/alerts", {
            "service": "postgres",
            "resource": "disk",
            "current_value": 82.5,
            "threshold": 95.0,
            "time_to_saturation_minutes": 100,
            "time_to_saturation_low": 80,
            "time_to_saturation_high": 130,
        })
        base = {
            "source_type": "incident",
            "source_id": incident["id"],
            "params": {},
            "evidence_ids": [ev_metrics["id"]],
        }
        post(client, "/proposals", {
            **base,
            "action": "restart_service",
            "target": "api",
            "justification": "Release the stuck connections held by the api.",
        })
        post(client, "/proposals", {
            **base,
            "action": "delete_everything",
            "target": "api",
            "justification": "Example of an action the guardrail blocks.",
        })
    sys.stdout.write(f"Demo data loaded. Open {BASE} and sign in.\n")


if __name__ == "__main__":
    main()