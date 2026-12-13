import httpx

from opssentinel.oracle.forecast import predire
from opssentinel.sentinel.detector import detecter

API = "http://127.0.0.1:8000"
alerte = predire("mon-service", [0, 10, 20, 30, 40, 50], [40, 45, 49, 55, 60, 65], seuil=90)
incident = detecter("mon-service", [20, 22, 21, 19, 23, 20, 85])

for chemin, objet in [("/alerts", alerte), ("/incidents", incident)]:
    reponse = httpx.post(API + chemin, json=objet.model_dump(mode="json"))
    print(chemin, reponse.status_code)
