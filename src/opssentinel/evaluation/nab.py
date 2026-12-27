"""Jeu de données public NAB (Numenta Anomaly Benchmark) : téléchargement vérifié et lecture.

Pourquoi NAB ?
- de VRAIES séries de supervision annotées : 17 métriques AWS CloudWatch (CPU, réseau,
  disque d'instances EC2, requêtes ELB, CPU RDS) et des pannes système à cause connue ;
- des fenêtres d'anomalie posées par Numenta selon une procédure publiée
  (Lavin & Ahmad, « Evaluating Real-time Anomaly Detection Algorithms – the Numenta
  Anomaly Benchmark », IEEE ICMLA 2015) ;
- licence MIT : utilisable et citable dans un projet académique.

Reproductibilité : on ne versionne PAS les données dans Git. On télécharge une version
figée (un commit précis du dépôt numenta/NAB) et chaque fichier est vérifié par son
empreinte SHA-256 (nab_manifest.json). Même commit + même empreinte = mêmes données
pour tout le monde, sur toutes les machines.

    uv run python -m opssentinel.evaluation.nab              # corpus « ops » (20 séries)
    uv run python -m opssentinel.evaluation.nab --corpus all # les 58 séries de NAB
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

import httpx
import pandas as pd

NAB_REPO = "numenta/NAB"
NAB_COMMIT = "ea702d75cc2258d9d7dd35ca8e5e2539d71f3140"  # 2024-12-03, passage sous licence MIT
RAW_URL = f"https://raw.githubusercontent.com/{NAB_REPO}/{NAB_COMMIT}/{{path}}"
DEFAULT_DIR = Path("data/external/nab")
MANIFEST: dict[str, str] = json.loads(Path(__file__).with_name("nab_manifest.json").read_text())
LABEL_FILES = ["labels/combined_windows.json", "labels/combined_labels.json"]

# Corpus « ops » : les séries qui ressemblent à ce que surveille OpsSentinel (métriques de serveurs).
# On écarte de NAB les séries hors sujet (taxis de New York, frappes clavier, température ambiante,
# trafic routier, tweets, publicité) : elles ne disent rien de notre cas d'usage.
OPS_SERIES = sorted(
    [k.removeprefix("data/") for k in MANIFEST if k.startswith("data/realAWSCloudwatch/")]
    + [
        "realKnownCause/cpu_utilization_asg_misconfiguration.csv",
        "realKnownCause/ec2_request_latency_system_failure.csv",
        "realKnownCause/machine_temperature_system_failure.csv",
    ]
)
ALL_SERIES = sorted(k.removeprefix("data/") for k in MANIFEST if k.startswith("data/"))
FORECAST_SERIES = [s for s in OPS_SERIES if s.startswith("realAWSCloudwatch/")]


def series_keys(corpus: str) -> list[str]:
    return {"ops": OPS_SERIES, "all": ALL_SERIES, "forecast": FORECAST_SERIES}[corpus]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(dest: Path = DEFAULT_DIR, corpus: str = "ops", client: httpx.Client | None = None) -> list[Path]:
    """Télécharge les fichiers manquants et VÉRIFIE chaque empreinte (un fichier altéré est refusé)."""
    paths = [f"data/{k}" for k in series_keys(corpus)] + LABEL_FILES
    http = client or httpx.Client(timeout=60, follow_redirects=True)
    written = []
    for rel in paths:
        target = dest / rel
        if target.exists() and sha256(target) == MANIFEST[rel]:
            continue  # déjà là et intact
        response = http.get(RAW_URL.format(path=rel))
        response.raise_for_status()
        digest = hashlib.sha256(response.content).hexdigest()
        if digest != MANIFEST[rel]:
            raise ValueError(f"empreinte inattendue pour {rel} : {digest} (attendu {MANIFEST[rel]})")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(response.content)
        written.append(target)
    return written


def load_series(key: str, dest: Path = DEFAULT_DIR) -> pd.DataFrame:
    """Une série : colonnes timestamp (datetime) et value (float), triée par le temps."""
    frame = pd.read_csv(dest / "data" / key, parse_dates=["timestamp"])
    return frame.sort_values("timestamp").reset_index(drop=True)


def load_windows(dest: Path = DEFAULT_DIR) -> dict[str, list[tuple[datetime, datetime]]]:
    """Fenêtres d'anomalie annotées par Numenta : clé de série -> [(début, fin), ...]."""
    raw = json.loads((dest / "labels/combined_windows.json").read_text())
    return {k: [(pd.Timestamp(a).to_pydatetime(), pd.Timestamp(b).to_pydatetime()) for a, b in v]
            for k, v in raw.items()}


def load_labels(dest: Path = DEFAULT_DIR) -> dict[str, list[datetime]]:
    """Instant exact de chaque anomalie annotée (au centre de sa fenêtre)."""
    raw = json.loads((dest / "labels/combined_labels.json").read_text())
    return {k: [pd.Timestamp(t).to_pydatetime() for t in v] for k, v in raw.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description="Télécharge et vérifie NAB (version figée).")
    parser.add_argument("--corpus", choices=["ops", "all"], default="ops")
    parser.add_argument("--dest", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    written = download(args.dest, args.corpus)
    n = len(series_keys(args.corpus))
    print(f"NAB {NAB_COMMIT[:7]} : {n} séries vérifiées dans {args.dest} ({len(written)} téléchargées)")


if __name__ == "__main__":
    main()
