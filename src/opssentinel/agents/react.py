"""Boucle ReAct écrite à la main (Reason + Act), avec un budget d'appels d'outils.

Pourquoi à la main plutôt qu'un agent « tout fait » ? Parce qu'on doit contrôler
exactement : le budget (12 appels), l'enregistrement de chaque preuve, le format
de sortie, et ce qui se passe quand ça échoue. Ce sont des exigences du cahier.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError


@dataclass
class ReactResult:
    status: str  # "final" ou "budget_exceeded"
    content: str
    tool_calls: int
    usage: dict[str, int] = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0})


def run_react(llm: Any, model: str, messages: list[dict], toolbox: Any, max_tool_calls: int,
              temperature: float = 0.0, max_tokens: int = 1500, calls_done: int = 0) -> ReactResult:
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    calls = calls_done
    while True:
        response = llm.chat.completions.create(
            model=model, messages=messages, tools=toolbox.specs(), tool_choice="auto",
            temperature=temperature, max_tokens=max_tokens,
        )
        if response.usage:
            usage["prompt_tokens"] += response.usage.prompt_tokens or 0
            usage["completion_tokens"] += response.usage.completion_tokens or 0
        msg = response.choices[0].message
        if not msg.tool_calls:  # pas d'outil demandé : c'est la réponse finale
            return ReactResult("final", msg.content or "", calls, usage)
        # On renvoie au modèle son propre message (avec ses demandes d'outils), champ par champ
        messages.append({
            "role": "assistant", "content": msg.content or "",
            "tool_calls": [{"id": tc.id, "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                           for tc in msg.tool_calls],
        })
        for tc in msg.tool_calls:
            calls += 1
            if calls > max_tool_calls:
                return ReactResult("budget_exceeded", "", calls - 1, usage)
            try:
                args = json.loads(tc.function.arguments or "{}")
                observation = toolbox.call(tc.function.name, args)
            except json.JSONDecodeError as exc:
                observation = {"error": f"arguments JSON invalides : {exc}"}
            messages.append({"role": "tool", "tool_call_id": tc.id,
                             "content": json.dumps(observation, ensure_ascii=False)})


def extract_json(text: str) -> dict:
    """Récupère l'objet JSON d'une réponse (les modèles ajoutent parfois ```json ... ```)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("aucun objet JSON trouvé dans la réponse")
    return json.loads(text[start:end + 1])


def parse_output(text: str, schema: type[BaseModel]) -> tuple[BaseModel | None, str]:
    """(objet validé, "") ou (None, message d'erreur à renvoyer au modèle)."""
    try:
        return schema.model_validate(extract_json(text)), ""
    except (ValueError, ValidationError) as exc:
        return None, str(exc)[:800]
