"""Analyse d'une campagne WordPress : chaque phase est-elle jugée anormale par Sentinel ?

Même méthode et même seuil que Sentinel (lus dans config/opssentinel.yaml), sans réglage
propre à WordPress : c'est le principe du test de généricité.
Usage : uv run python labs/wordpress/analyse_reelle.py labs/wordpress/runs/<campagne>/metriques.csv
"""

import sys

import pandas as pd

from opssentinel.config import load_settings
from opssentinel.sentinel.detectors import IsolationForestScorer, metric_score

DETECTION = load_settings().detection
LIMITE = DETECTION.z_threshold
# Plancher d'echelle par mesure (memes valeurs que config/opssentinel.yaml)
PLANCHER = {"cpu": 0.02, "memoire_mo": 5.0, "reseau_octets_s": 2000.0}
PHASES = ["pic_trafic", "calme", "panne_base", "retour_calme"]

df = pd.read_csv(sys.argv[1])
modele = IsolationForestScorer()

print("MOYENNES PAR PHASE (la reference = 5 premieres minutes)")
df["phase_nom"] = df["phase"]
df.loc[df.groupby("service").cumcount() < 20, "phase_nom"] = "reference"
moyennes = df.groupby(["service", "phase_nom"])[list(PLANCHER)].mean().round(3)
print(moyennes.to_string())

print(f"\nSCORES D'ANOMALIE ({DETECTION.method}, au-dessus de {LIMITE:g} = anormal)")
lignes = []
for service, donnees in df.groupby("service"):
    donnees = donnees.sort_values("temps")
    reference = donnees.iloc[:20]
    suite = donnees.iloc[20:]
    for phase in PHASES:
        recent = suite[suite["phase"] == phase].iloc[4:]
        if recent.empty:
            continue
        ligne = {"service": service, "phase": phase}
        for m, plancher in PLANCHER.items():
            ligne[m] = round(metric_score(DETECTION.method, reference[m], recent[m], min_scale=plancher), 1)
        ligne["verdict"] = "ANORMAL" if max(abs(ligne[m]) for m in PLANCHER) > LIMITE else "normal"
        ligne["isolation_forest"] = round(modele.score(reference[list(PLANCHER)], recent[list(PLANCHER)]), 1)
        lignes.append(ligne)

print(pd.DataFrame(lignes).to_string(index=False))
