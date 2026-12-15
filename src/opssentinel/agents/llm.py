"""Client LLM compatible OpenAI : Groq (en ligne) ou Ollama (local), sans changer le code.

Groq et Ollama parlent le même format d'API (chat.completions + tools) : seul
l'URL de base change. On lit les mêmes variables que le .env.example de l'équipe :
LLM_PROVIDER, LLM_MODEL, GROQ_API_KEY, OLLAMA_BASE_URL.
"""

from __future__ import annotations

import os

from openai import OpenAI

from opssentinel.config import Agent

GROQ_URL = "https://api.groq.com/openai/v1"


def ollama_url() -> str:
    url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")
    return url if url.endswith("/v1") else url + "/v1"


def make_llm(agent: Agent) -> OpenAI:
    if agent.provider == "groq":
        key = os.environ.get("GROQ_API_KEY", "")
        if not key:
            raise RuntimeError("GROQ_API_KEY manquante : ajoute-la dans le fichier .env (jamais dans Git)")
        # max_retries : l'offre gratuite limite les jetons par minute (erreur 429) ; le client
        # attend le délai indiqué par Groq puis réessaie
        return OpenAI(base_url=GROQ_URL, api_key=key, max_retries=6, timeout=60)
    return OpenAI(base_url=ollama_url(), api_key="ollama", timeout=300)  # Ollama ignore la clé
