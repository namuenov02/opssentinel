"""Pont entre l'agent LLM et le serveur MCP ops-mcp.

- traduit les outils MCP au format « tools » de l'API OpenAI (Groq et Ollama le parlent) ;
- impose la fenêtre de temps (`end`) : toute l'investigation regarde le MÊME instant,
  ce qui rend chaque preuve rejouable à l'identique par le vérificateur ;
- enregistre chaque résultat comme preuve et renvoie son identifiant (ev-1a2b3c4d).
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

from mcp import Client

from opssentinel.agents.evidence import EvidenceLog
from opssentinel.contracts import Evidence

HIDDEN = {"end"}  # paramètres que le LLM ne voit pas : c'est le code qui les fixe


class Toolbox:
    def __init__(self, server: Any, evidence: EvidenceLog, end: datetime):
        self.server = server  # URL "http://127.0.0.1:8765/mcp" en réel, objet MCPServer en test/démo
        self.evidence = evidence
        self.end = end
        self._tools: list | None = None

    async def _list(self) -> list:
        async with Client(self.server) as client:
            return (await client.list_tools()).tools

    async def _call(self, name: str, args: dict) -> Any:
        async with Client(self.server) as client:
            return await client.call_tool(name, args)

    def tools(self) -> list:
        if self._tools is None:
            self._tools = asyncio.run(self._list())
        return self._tools

    def specs(self) -> list[dict]:
        """Outils au format OpenAI, sans les paramètres cachés."""
        specs = []
        for tool in self.tools():
            schema = json.loads(json.dumps(tool.input_schema))
            for key in HIDDEN:
                schema.get("properties", {}).pop(key, None)
            specs.append({"type": "function",
                          "function": {"name": tool.name, "description": tool.description, "parameters": schema}})
        return specs

    def _execute(self, name: str, args: dict) -> tuple[bool, dict]:
        result = asyncio.run(self._call(name, args))
        text = result.content[0].text if result.content else ""
        if result.is_error:
            return False, {"error": text}
        return True, json.loads(text)

    def call(self, name: str, arguments: dict) -> dict:
        """Appelle un outil. Une erreur devient une OBSERVATION pour l'agent, jamais un crash."""
        known = {t.name: t for t in self.tools()}
        if name not in known:
            return {"error": f"outil inconnu {name!r} ; outils : {', '.join(known)}"}
        args = {k: v for k, v in arguments.items() if k not in HIDDEN}
        if "end" in known[name].input_schema.get("properties", {}):
            args["end"] = self.end.isoformat()
        try:
            ok, data = self._execute(name, args)
        except Exception as exc:  # noqa: BLE001 - serveur injoignable, JSON invalide : l'agent doit le savoir
            return {"error": f"échec de l'appel {name}: {exc}"}
        if not ok:
            return data
        evidence = self.evidence.add(name, args, data)
        return {"evidence_id": evidence.id, **data}

    def replay(self, evidence: Evidence) -> dict | None:
        """Rejoue un appel avec EXACTEMENT les mêmes paramètres (utilisé par le vérificateur)."""
        try:
            ok, data = self._execute(evidence.tool, evidence.params)
        except Exception:  # noqa: BLE001 - un rejeu impossible = preuve non confirmée
            return None
        return data if ok else None
