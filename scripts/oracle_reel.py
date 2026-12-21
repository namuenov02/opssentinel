import sys
import time

import httpx

from opssentinel.oracle.forecast import predire

nom = sys.argv[1]
seuil = float(sys.argv[2])
fin = time.time()

reponse = httpx.get(
    "http://127.0.0.1:9090/api/v1/query_range",
    params={
        "query": f'container_memory_usage_bytes{{name="{nom}"}}',
        "start": fin - 600,
        "end": fin,
        "step": 30,
    },
)
series = reponse.json()["data"]["result"]
if not series or len(series[0]["values"]) < 2:
    sys.exit("Pas assez de mesures : verifie le nom et attends une minute.")

points = series[0]["values"]
minutes = [(float(t) - float(points[0][0])) / 60 for t, _ in points]
memoire = [float(v) / 1024 / 1024 for _, v in points]

print(f"{len(points)} mesures, memoire actuelle : {memoire[-1]:.1f} Mo")
alerte = predire(nom, minutes, memoire, seuil)
if alerte is None:
    print("Memoire stable ou en baisse : pas d'alerte.")
else:
    print(f"Seuil atteint dans environ {alerte.time_to_saturation_minutes:.0f} minutes")
