import os

import pandas as pd

from opssentinel.sentinel.detectors import IsolationForestScorer, robust_z

LIMITE = 3
# Plancher d'echelle par mesure (memes valeurs que config/opssentinel.yaml)
PLANCHER = {"cpu": 0.02, "memoire_mo": 5.0, "reseau_octets_s": 2000.0}
PHASES = ["pic_trafic", "calme", "panne_base", "retour_calme"]

df = pd.read_csv(os.path.expanduser("~/donnees_reelles.csv"))
modele = IsolationForestScorer()

print("MOYENNES PAR PHASE (la reference = 5 premieres minutes)")
df["phase_nom"] = df["phase"]
df.loc[df.groupby("service").cumcount() < 20, "phase_nom"] = "reference"
moyennes = df.groupby(["service", "phase_nom"])[list(PLANCHER)].mean().round(3)
print(moyennes.to_string())

print("\nSCORES D'ANOMALIE (au-dessus de 3 = anormal)")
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
            ligne[m] = round(robust_z(reference[m], recent[m], min_scale=plancher), 1)
        ligne["verdict"] = "ANORMAL" if max(abs(ligne[m]) for m in PLANCHER) > LIMITE else "normal"
        ligne["isolation_forest"] = round(modele.score(reference[list(PLANCHER)], recent[list(PLANCHER)]), 1)
        lignes.append(ligne)

print(pd.DataFrame(lignes).to_string(index=False))
