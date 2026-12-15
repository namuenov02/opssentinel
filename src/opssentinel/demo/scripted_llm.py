"""Faux LLM « scénarisé » : même interface que le client OpenAI (chat.completions.create).

À quoi ça sert ?
- aux tests et à la CI : zéro réseau, zéro clé, résultat reproductible ;
- à la démo, en SECOURS seulement : si Groq est injoignable (réseau, quota), la
  chaîne complète tourne quand même. Le terminal l'annonce clairement.

Il joue une enquête plausible : il appelle de VRAIS outils MCP (donc de vraies
preuves), lit leurs résultats dans la conversation, puis rédige le JSON final en
citant les identifiants de preuves reçus. Il ne connaît PAS la réponse à l'avance :
il suit la cause n°1 classée par Sentinel.
"""

from __future__ import annotations

import json
from types import SimpleNamespace


def _call(name: str, args: dict, n: int):
    return SimpleNamespace(id=f"call_{n}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _reply(content: str = "", tool_calls: list | None = None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)],
                           usage=SimpleNamespace(prompt_tokens=900, completion_tokens=120))


def _source(messages: list[dict]) -> tuple[str, dict]:
    text = next(m["content"] for m in messages if m["role"] == "user")
    head, _, body = text.partition("\n")
    return ("incident" if head.startswith("Incident") else "risk"), json.loads(body.split("\n\n")[0])


def _results(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if m["role"] == "tool":
            data = json.loads(m["content"])
            if "evidence_id" in data:
                out.append(data)
    return out


def _metric_fact(result: dict) -> str:
    for name, fact in result.get("metrics", {}).items():
        if isinstance(fact, dict) and abs(fact.get("z", 0)) >= 4:
            return f"{name} z={fact['z']} (dernière valeur {fact['last']}, médiane {fact['baseline_median']})"
    return "métriques hors de la normale"


class ScriptedLLM:
    def __init__(self):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.calls = 0

    def _create(self, **kwargs):
        self.calls += 1
        messages = kwargs["messages"]
        kind, source = _source(messages)
        done = _results(messages)
        return self._incident(source, done) if kind == "incident" else self._risk(source, done)

    def _incident(self, incident: dict, done: list[dict]):
        root = incident["probable_causes"][0]["service"]
        others = [c["service"] for c in incident["probable_causes"][1:]]  # les suspects suivants
        plan = [("query_metrics", {"service": root, "minutes": 30}),
                ("recent_changes", {"service": root, "minutes": 60})]
        plan += [("search_logs", {"service": s, "minutes": 30}) for s in others[:1]]
        if len(done) < len(plan):
            name, args = plan[len(done)]
            return _reply(tool_calls=[_call(name, args, len(done) + 1)])
        metrics, changes = done[0], done[1]
        claims = [{"statement": f"Le service {root} est anormal : {_metric_fact(metrics)}.",
                   "evidence_ids": [metrics["evidence_id"]]}]
        if changes.get("disruptive_count"):
            actions = ", ".join(e["action"] for e in changes["events"])
            claims.append({"statement": f"{root} a subi des événements Docker récents : {actions}.",
                           "evidence_ids": [changes["evidence_id"]]})
        for logs in done[2:]:
            if logs.get("errors_now"):
                claims.append({"statement": f"{logs['service']} journalise {logs['errors_now']} lignes d'erreur "
                                            f"(contre {logs['errors_before']} avant), conséquence de la panne de {root}.",
                               "evidence_ids": [logs["evidence_id"]]})
        answer = {
            "diagnosis": {"root_cause_service": root,
                          "root_cause_summary": f"{root} a été tué par manque de mémoire puis a redémarré en "
                                                f"saturant son CPU ; ses appelants échouent en cascade.",
                          "claims": claims, "confidence": "high" if len(claims) >= 2 else "medium"},
            "proposal": {"action": "restart_service", "target": root, "params": {"timeout_seconds": 10},
                         "justification": f"Redémarrer {root} proprement pour libérer le processus bloqué ; "
                                          f"la cause mémoire reste à traiter par l'équipe.",
                         "evidence_ids": [metrics["evidence_id"]]},
        }
        return _reply(content=json.dumps(answer, ensure_ascii=False))

    def _risk(self, alert: dict, done: list[dict]):
        service = alert["service"]
        if not done:
            return _reply(tool_calls=[_call("query_metrics", {"service": service, "minutes": 60}, 1)])
        ev = done[0]["evidence_id"]
        tts = alert["time_to_saturation_minutes"]
        answer = {"proposal": {
            "action": "restart_service", "target": service, "params": {"timeout_seconds": 10},
            "justification": f"Fuite mémoire probable sur {service} : saturation prévue dans ~{tts:.0f} min "
                             f"(au plus tôt {alert['time_to_saturation_low']:.0f} min). Un redémarrage planifié "
                             f"libère la mémoire avant l'incident ; la correction de la fuite reste à faire.",
            "evidence_ids": [ev]}}
        return _reply(content=json.dumps(answer, ensure_ascii=False))
