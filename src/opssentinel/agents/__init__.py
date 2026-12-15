"""Plomberie commune aux deux agents LLM (Investigator et Planner).

llm.py        : client compatible OpenAI (Groq ou Ollama), choisi par LLM_PROVIDER
evidence.py   : registre des preuves d'UNE investigation
toolbox.py    : pont agent <-> serveur MCP ops-mcp (chaque appel = une preuve)
react.py      : boucle ReAct écrite à la main, avec budget d'appels
rules.py      : règles communes des prompts + description des actions autorisées
api_client.py : envoi des objets produits vers l'API de l'équipe
"""
