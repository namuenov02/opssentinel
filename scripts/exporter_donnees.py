import csv
import os

import httpx

PROM = "http://127.0.0.1:9090/api/v1/query_range"
REQUETES = {
    "cpu": 'sum by (name) (rate(container_cpu_usage_seconds_total{name=~"wp-web|wp-db"}[1m]))',
    "memoire_mo": 'sum by (name) (container_memory_working_set_bytes{name=~"wp-web|wp-db"}) / 1048576',
    "reseau_octets_s": 'sum by (name) (rate(container_network_receive_bytes_total{name=~"wp-web|wp-db"}[1m]))',
}

phases = []
with open(os.path.expanduser("~/phases.txt")) as f:
    for ligne in f:
        t, nom = ligne.split()
        phases.append((int(t), nom))
debut, fin = phases[0][0], phases[-1][0]


def phase_de(t):
    nom = phases[0][1]
    for debut_phase, nom_phase in phases[:-1]:
        if t >= debut_phase:
            nom = nom_phase
    return nom


lignes = {}
for colonne, requete in REQUETES.items():
    r = httpx.get(PROM, params={"query": requete, "start": debut, "end": fin, "step": 15}, timeout=30)
    for serie in r.json()["data"]["result"]:
        service = serie["metric"]["name"]
        for t, v in serie["values"]:
            ligne = lignes.setdefault((int(t), service), {})
            ligne[colonne] = round(float(v), 4)

sortie = os.path.expanduser("~/donnees_reelles.csv")
with open(sortie, "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["temps", "service", "cpu", "memoire_mo", "reseau_octets_s", "phase"])
    for (t, service), valeurs in sorted(lignes.items()):
        w.writerow([t, service, valeurs.get("cpu", ""), valeurs.get("memoire_mo", ""),
                    valeurs.get("reseau_octets_s", ""), phase_de(t)])
print(f"{len(lignes)} lignes ecrites dans {sortie}")
