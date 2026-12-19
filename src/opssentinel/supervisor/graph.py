"""Le superviseur (LangGraph) : il enchaîne les étapes 4 à 7 de l'architecture.

    Incident  ──► investigate ──► verify ──(ok)──► publish ──(proposition)──► submit ──► FIN
                      ▲             │                  └──(aucune)──────────────────────► FIN
                      └─(≤2 renvois)┘
    RiskAlert ──► plan ──(proposition)──► submit ──► FIN
    (budget dépassé, sortie invalide, 3e refus du vérificateur) ──► escalate ──► FIN

- Le routage est DÉTERMINISTE (du code) : un LLM ne décide jamais du chemin.
- submit envoie la proposition à l'API de l'équipe : le garde-fou la met en
  « pending » (ou « blocked »), et le traitement est SUSPENDU jusqu'à ce qu'un
  humain l'approuve ou la rejette dans l'interface (BF-09). L'exécution et le
  contrôle du retour à la normale (BF-10) sont faits par l'actionneur de l'API.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from opssentinel.agents.api_client import OpsApi
from opssentinel.agents.evidence import EvidenceLog
from opssentinel.agents.react import parse_output, run_react
from opssentinel.agents.rules import ProposalDraft, rules_text
from opssentinel.agents.toolbox import Toolbox
from opssentinel.config import Settings
from opssentinel.contracts import ActionProposal, Diagnosis, VerificationResult
from opssentinel.investigator.prompts import INVESTIGATOR, InvestigatorOutput
from opssentinel.planner.prompts import PLANNER, PlannerOutput
from opssentinel.verifier.verifier import verify


class State(TypedDict, total=False):
    kind: str  # "incident" ou "risk"
    source: dict  # Incident ou RiskAlert (JSON)
    output: dict | None  # sortie de l'Investigator ou du Planner
    verification: dict | None
    returns: int  # nombre de renvois par le vérificateur
    feedback: str
    diagnosis: dict | None  # diagnostic VÉRIFIÉ (affirmations confirmées seulement)
    proposal: dict | None  # ActionProposal soumise
    record: dict | None  # réponse de l'API (status pending / blocked)
    status: str
    reason: str
    usage: dict
    tool_calls: int


@dataclass
class Deps:
    settings: Settings
    llm: Any  # client compatible OpenAI (Groq, Ollama, ou faux LLM en test/démo)
    mcp_server: Any  # URL du serveur MCP, ou objet MCPServer en test/démo
    api: OpsApi | None = None  # None = rien n'est envoyé (tests)
    logs: dict[str, EvidenceLog] = field(default_factory=dict)  # un registre de preuves par dossier

    def evidence(self, case_id: str) -> EvidenceLog:
        if case_id not in self.logs:
            self.logs[case_id] = EvidenceLog(publish=self.api.post_evidence if self.api else None)
        return self.logs[case_id]


def _merge(a: dict | None, b: dict) -> dict:
    a = dict(a or {})
    for k, v in b.items():
        a[k] = a.get(k, 0) + v
    return a


def build_graph(deps: Deps):
    s = deps.settings

    def toolbox(state: State) -> Toolbox:
        src = state["source"]
        when = src.get("detected_at") or src.get("created_at")
        return Toolbox(deps.mcp_server, deps.evidence(src["id"]), datetime.fromisoformat(when))

    def ask(system: str, user: str, box: Toolbox, schema) -> tuple[Any, dict, int, str]:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        usage, calls = {}, 0
        for _attempt in range(2):  # une seule seconde chance si le format est faux
            try:
                res = run_react(deps.llm, s.agent.model, messages, box, s.agent.max_tool_calls,
                                s.agent.temperature, s.agent.max_tokens, calls_done=calls)
            except Exception as exc:  # noqa: BLE001 - quota, réseau, clé : on escalade au lieu de planter
                return None, usage, calls, f"LLM indisponible ({exc.__class__.__name__}: {str(exc)[:120]})"
            usage, calls = _merge(usage, res.usage), res.tool_calls
            if res.status == "budget_exceeded":
                return None, usage, calls, f"budget de {s.agent.max_tool_calls} appels d'outils dépassé"
            obj, error = parse_output(res.content, schema)
            if obj is not None:
                return obj, usage, calls, "ok"
            messages += [{"role": "assistant", "content": res.content},
                         {"role": "user", "content": f"Invalid output: {error}\nAnswer with ONLY the JSON object."}]
        return None, usage, calls, "sortie invalide après 2 essais"

    def rules() -> dict:
        return rules_text(s.paths.allowed_actions, s.agent.max_tool_calls)

    # ---- nœuds ---------------------------------------------------------------
    def investigate(state: State) -> dict:
        user = "Incident:\n" + json.dumps(state["source"], ensure_ascii=False)
        if state.get("feedback"):
            user += "\n\n" + state["feedback"]
        out, usage, calls, why = ask(INVESTIGATOR.format(**rules()), user, toolbox(state), InvestigatorOutput)
        update = {"usage": _merge(state.get("usage"), usage), "tool_calls": state.get("tool_calls", 0) + calls}
        if out is None:
            return update | {"status": "escalated", "reason": why}
        return update | {"output": out.model_dump(mode="json"), "status": "verifying"}

    def verify_node(state: State) -> dict:
        out = InvestigatorOutput.model_validate(state["output"])
        diagnosis = out.diagnosis.to_diagnosis(state["source"]["id"])
        verdict = verify(diagnosis, deps.evidence(state["source"]["id"]), toolbox(state).replay)
        update = {"verification": verdict.result.model_dump(mode="json")}
        if verdict.result.verified:
            kept = out.diagnosis.to_diagnosis(state["source"]["id"], claims=verdict.accepted)
            return update | {"diagnosis": kept.model_dump(mode="json"), "status": "verified"}
        returns = state.get("returns", 0) + 1
        return update | {"returns": returns, "feedback": verdict.feedback(), "status": "verifying",
                         "reason": "diagnostic non vérifié"}

    def publish(state: State) -> dict:
        if deps.api is not None:
            diagnosis = Diagnosis.model_validate(state["diagnosis"])
            deps.api.post_diagnosis(diagnosis)
            if state.get("verification"):
                # Le diagnostic est publié d'abord : l'API refuse un verdict sans diagnostic.
                deps.api.post_verification(
                    diagnosis.incident_id,
                    VerificationResult.model_validate(state["verification"]),
                )
        return {"status": "diagnosed"}

    def plan(state: State) -> dict:
        user = "Risk alert:\n" + json.dumps(state["source"], ensure_ascii=False)
        out, usage, calls, why = ask(PLANNER.format(**rules()), user, toolbox(state), PlannerOutput)
        update = {"usage": _merge(state.get("usage"), usage), "tool_calls": state.get("tool_calls", 0) + calls}
        if out is None:
            return update | {"status": "escalated", "reason": why}
        return update | {"output": out.model_dump(mode="json"), "status": "planned"}

    def submit(state: State) -> dict:
        src = state["source"]
        draft = ProposalDraft.model_validate(state["output"]["proposal"])
        unknown = deps.evidence(src["id"]).unknown(draft.evidence_ids)
        if unknown:  # une preuve citée qui n'existe pas = proposition rejetée AVANT l'API
            return {"status": "blocked", "reason": f"preuves citées inconnues : {unknown}"}
        proposal = ActionProposal(source_type="incident" if state["kind"] == "incident" else "risk_alert",
                                  source_id=src["id"], **draft.model_dump())
        update: dict = {"proposal": proposal.model_dump(mode="json")}
        if deps.api is None:
            return update | {"status": "proposed"}
        record = deps.api.post_proposal(proposal)  # le garde-fou de l'API décide : pending ou blocked
        status = "awaiting_approval" if record["status"] == "pending" else "blocked"
        return update | {"record": record, "status": status, "reason": "; ".join(record.get("guardrail_reasons", []))}

    def escalate(state: State) -> dict:
        return {"status": "escalated"}

    # ---- routage (du code, pas du LLM) ----------------------------------------
    def has_proposal(state: State) -> bool:
        return s.mode == "propose" and bool((state.get("output") or {}).get("proposal"))

    def after_verify(state: State) -> str:
        if state["status"] == "verified":
            return "publish"
        return "investigate" if state["returns"] <= s.agent.max_verifier_returns else "escalate"

    g = StateGraph(State)
    for name, fn in [("investigate", investigate), ("verify", verify_node), ("publish", publish),
                     ("plan", plan), ("submit", submit), ("escalate", escalate)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, lambda st: "investigate" if st["kind"] == "incident" else "plan",
                            ["investigate", "plan"])
    g.add_conditional_edges("investigate", lambda st: "escalate" if st["status"] == "escalated" else "verify",
                            ["verify", "escalate"])
    g.add_conditional_edges("verify", after_verify, ["publish", "investigate", "escalate"])
    g.add_conditional_edges("publish", lambda st: "submit" if has_proposal(st) else END, ["submit", END])
    g.add_conditional_edges(
        "plan", lambda st: "escalate" if st["status"] == "escalated" else ("submit" if has_proposal(st) else END),
        ["submit", "escalate", END])
    g.add_edge("submit", END)
    g.add_edge("escalate", END)
    return g.compile()


def handle(deps: Deps, graph, kind: str, source) -> State:
    """Traite UN incident ou UNE alerte : l'enregistre dans l'API, puis lance le graphe."""
    if deps.api is not None:
        (deps.api.post_incident if kind == "incident" else deps.api.post_alert)(source)
    return graph.invoke({"kind": kind, "source": source.model_dump(mode="json")})
