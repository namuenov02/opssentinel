"""Envoie à l'API une alerte et un incident produits par les détecteurs v1 (méthodes de référence).

Usage : uv run python scripts/envoyer_demo.py   (jeton OPSSENTINEL_AGENT_TOKEN lu dans .env)
"""

import os

import httpx
from dotenv import find_dotenv, load_dotenv

from opssentinel.oracle.forecast import predire
from opssentinel.sentinel.detector import detecter

load_dotenv(find_dotenv(usecwd=True))
API = os.environ.get("OPSSENTINEL_API_URL", "http://127.0.0.1:8000")
HEADERS = {"Authorization": f"Bearer {os.environ.get('OPSSENTINEL_AGENT_TOKEN', '')}"}
alerte = predire("mon-service", [0, 10, 20, 30, 40, 50], [40, 45, 49, 55, 60, 65], seuil=90)
incident = detecter("mon-service", [20, 22, 21, 19, 23, 20, 85])

for chemin, objet in [("/alerts", alerte), ("/incidents", incident)]:
    reponse = httpx.post(API + chemin, json=objet.model_dump(mode="json"), headers=HEADERS)
    print(chemin, reponse.status_code)
