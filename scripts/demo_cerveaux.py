"""Démo des cerveaux d'OpsSentinel : Sentinel, Oracle, Investigator, Vérificateur, Planner.

Toute la chaîne tourne sur un laboratoire SIMULÉ (faux Prometheus/Loki/Docker en HTTP),
puis tout est envoyé à l'API de l'équipe : on approuve ensuite dans l'interface /ui.

    # une seule fois : jetons de service et mot de passe administrateur dans .env
    uv run opssentinel-admin init
    # terminal 1 : l'API et l'interface (lit .env)
    uv run opssentinel-api
    # terminal 2 : la démo (LLM Groq si GROQ_API_KEY est dans .env, sinon LLM de secours)
    uv run python scripts/demo_cerveaux.py
    uv run python scripts/demo_cerveaux.py --llm scripted      # sans réseau
    uv run python scripts/demo_cerveaux.py --injection         # test de sécurité (logs piégés)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from opssentinel.adapters import docker_api
from opssentinel.agents.api_client import OpsApi
from opssentinel.agents.llm import make_llm
from opssentinel.config import load_settings
from opssentinel.demo.lab import PROJECT, Lab, default_t0
from opssentinel.demo.scripted_llm import ScriptedLLM
from opssentinel.mcp_server.server import build_server
from opssentinel.oracle.scan import Oracle
from opssentinel.sentinel.scan import Sentinel
from opssentinel.supervisor.graph import Deps, build_graph, handle

ROOT = Path(__file__).resolve().parents[1]


def title(text: str) -> None:
    print(f"\n\033[1;36m=== {text} ===\033[0m")


def show_evidence(deps: Deps, case_id: str) -> None:
    for ev in deps.evidence(case_id).items.values():
        args = ", ".join(f"{k}={v}" for k, v in ev.params.items() if k != "end")
        print(f"   {ev.id}  {ev.tool}({args})  -> anomalous={ev.result.get('anomalous')}")


def main() -> int:
    load_dotenv(ROOT / ".env")
    for name in ("httpx", "drain3", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--llm", choices=["auto", "groq", "ollama", "scripted"], default="auto")
    parser.add_argument("--api", default=os.environ.get("OPSSENTINEL_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--injection", action="store_true", help="ajoute un texte malveillant dans les logs")
    args = parser.parse_args()

    settings = load_settings(ROOT / "config" / "opssentinel.yaml")
    settings.target.compose_project = PROJECT
    if args.llm in ("groq", "ollama"):
        settings.agent.provider = args.llm
    use_scripted = args.llm == "scripted" or (args.llm == "auto" and not os.environ.get("GROQ_API_KEY")
                                               and settings.agent.provider == "groq")

    t0 = default_t0()
    lab = Lab(t0, injection=args.injection)
    prom, loki, docker = lab.prometheus(), lab.loki(), lab.docker()

    def topology():
        return docker_api.build_topology(docker_api.containers_info(docker, PROJECT))

    title("1. Laboratoire simulé (vrais clients HTTP, fausses données)")
    print(f"   projet Compose : {PROJECT}   instant de l'incident : {t0:%H:%M:%S} UTC")
    print("   dépendances (appelant -> appelé) :", ", ".join(f"{a}->{b}" for a, b in sorted(topology().edges)))

    api = OpsApi(args.api)
    if not api.health():
        print(f"\n\033[33m!! API injoignable sur {args.api} : lance-la dans un autre terminal :\033[0m")
        print("   uv run opssentinel-api")
        return 1
    if not os.environ.get("OPSSENTINEL_AGENT_TOKEN"):
        print("\n\033[33m!! OPSSENTINEL_AGENT_TOKEN absent de .env : lance d'abord  uv run opssentinel-admin init\033[0m")
        return 1

    title("2. Sentinel : détection + regroupement + causes probables (BF-02, BF-03)")
    started = time.perf_counter()
    incidents = Sentinel(settings, prom, loki, docker, topology).scan(t0)
    print(f"   {len(incidents)} incident(s) en {time.perf_counter() - started:.2f} s")
    for inc in incidents:
        print(f"   {inc.id} : services {inc.services_affected}, {inc.alerts_count} alertes regroupées")
        for c in inc.probable_causes:
            print(f"     - {c.service:9s} {c.score:5.0%}  {c.reason}")

    title("3. Oracle : prévision + temps avant saturation (BF-04, BF-05)")
    started = time.perf_counter()
    alerts = Oracle(settings, prom).scan(t0)
    print(f"   {len(alerts)} alerte(s) en {time.perf_counter() - started:.2f} s")
    for a in alerts:
        print(f"   {a.id} : {a.service}/{a.resource} {a.current_value / 2**20:.0f} Mio, seuil {a.threshold / 2**20:.0f} Mio"
              f" -> saturation dans ~{a.time_to_saturation_minutes:.0f} min"
              f" (fourchette {a.time_to_saturation_low:.0f} à {a.time_to_saturation_high or 0:.0f} min)")

    if use_scripted:
        llm, label = ScriptedLLM(), "LLM de SECOURS scénarisé (hors ligne)"
    else:
        llm, label = make_llm(settings.agent), f"{settings.agent.provider} / {settings.agent.model}"
    deps = Deps(settings=settings, llm=llm, mcp_server=build_server(settings, prom, loki, docker), api=api)
    graph = build_graph(deps)

    for inc in incidents:
        title(f"4. Investigator + Vérificateur ({label})")
        started = time.perf_counter()
        state = handle(deps, graph, "incident", inc)
        print(f"   statut : {state['status']}   {state.get('tool_calls', 0)} appels d'outils MCP"
              f"   jetons : {state.get('usage', {})}   {time.perf_counter() - started:.1f} s")
        show_evidence(deps, inc.id)
        if state.get("diagnosis"):
            d = state["diagnosis"]
            print(f"   cause racine : {d['root_cause_service']} (confiance {d['confidence']})")
            print(f"   {d['root_cause_summary']}")
            for c in d["claims"]:
                print(f"     ✓ {c['statement']}  {c['evidence_ids']}")
        v = state.get("verification") or {}
        for r in v.get("rejected_claims", []):
            print(f"     ✗ rejetée : {r}")
        if state["status"] == "escalated":
            print(f"   \033[33mescaladé : {state.get('reason')}\033[0m")
        if state.get("proposal"):
            p = state["proposal"]
            print(f"   proposition : {p['action']} {p['target']} {p['params']} -> {state['status']}")

    for alert in alerts:
        title(f"5. Planner ({label})")
        state = handle(deps, graph, "risk", alert)
        show_evidence(deps, alert.id)
        if state.get("proposal"):
            p = state["proposal"]
            print(f"   proposition : {p['action']} {p['target']} {p['params']} -> {state['status']}")
            print(f"   justification : {p['justification']}")
        else:
            print(f"   statut : {state['status']} {state.get('reason', '')}")

    title("6. Validation humaine (BF-09) dans l'interface de l'équipe")
    print(f"   Ouvre {args.api} et connecte-toi : Overview, Incidents, Risk alerts, Diagnoses (preuves dépliables)")
    print("   Actions -> Approve -> Execute (simulation : la commande est affichée, rien n'est exécuté)")
    print(f"   Rapport d'incident (BF-11) : {args.api}/incidents/<id>/report")
    return 0


if __name__ == "__main__":
    sys.exit(main())
