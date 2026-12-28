"""Jeu de données public RCAEval : téléchargement vérifié et lecture (terrain 1 du cahier des charges).

Pourquoi RCAEval ?
- 735 VRAIES pannes injectées dans trois applications à microservices de référence (Online Boutique,
  Sock Shop, Train Ticket), chacune annotée avec le service fautif : exactement la question à laquelle
  répond le classement des causes de Sentinel (« quel service est en cause ? ») ;
- trois suites : RE1 (375 pannes, métriques), RE2 (270 pannes, métriques + logs + traces),
  RE3 (90 pannes au niveau du code) ; 11 types de panne (CPU, mémoire, disque, réseau, code...) ;
- des méthodes publiées sur les mêmes cas (BARO, NSigma, CIRCA, RCD...) et un protocole public
  (AC@k, Avg@5) : on peut se comparer honnêtement ;
- licence MIT. Référence : L. Pham, H. Zhang, H. Ha, F. Salim, X. Zhang, « RCAEval: A Benchmark for
  Root Cause Analysis of Microservice Systems with Telemetry Data », WWW Companion 2025.

Reproductibilité : comme pour NAB, rien n'est versionné dans Git. On télécharge une révision figée du
dépôt Hugging Face phamquiluan/RCAEval et chaque fichier est vérifié par son empreinte SHA-256
(rcaeval_manifest.json). On ne prend que ce dont l'étude a besoin : l'index des cas, les métriques et
l'instant d'injection de chaque panne (~270 Mo ; les logs et traces de RE2/RE3 pèsent ~3 Go).

Les fichiers sont au format Parquet : la lecture demande pyarrow, qu'on n'ajoute pas aux dépendances
du projet (inutile en production). On le fournit à la volée :

    uv run --with pyarrow python -m opssentinel.evaluation.rcaeval          # ~270 Mo, 1-3 min
"""

from __future__ import annotations

import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pandas as pd

REPO = "phamquiluan/RCAEval"
REVISION = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"  # 2026-11-21, révision figée
BASE_URL = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/{{path}}"
DEFAULT_DIR = Path("data/external/rcaeval")
MANIFEST: dict[str, str] = json.loads(Path(__file__).with_name("rcaeval_manifest.json").read_text())
INDEX = "cases.parquet"
CASES = sorted({k.split("/")[0] for k in MANIFEST if "/" in k})
SUITES = ("RE1", "RE2", "RE3")


def suite_of(case: str) -> str:
    return case[:3].upper()  # « re2tt_ts-auth-service_cpu_1 » -> « RE2 »


def files_for(suites=SUITES) -> list[str]:
    return [INDEX] + [k for k in MANIFEST if "/" in k and suite_of(k) in suites]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fetch(http: httpx.Client, rel: str, dest: Path) -> bool:
    target = dest / rel
    if target.exists() and sha256(target) == MANIFEST[rel]:
        return False  # déjà là et intact
    response = http.get(BASE_URL.format(path=rel))
    response.raise_for_status()
    digest = hashlib.sha256(response.content).hexdigest()
    if digest != MANIFEST[rel]:
        raise ValueError(f"empreinte inattendue pour {rel} : {digest} (attendu {MANIFEST[rel]})")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(response.content)
    return True


def download(dest: Path = DEFAULT_DIR, suites=SUITES, client: httpx.Client | None = None,
             workers: int = 8) -> int:
    """Télécharge et vérifie les fichiers des suites demandées ; renvoie le nombre de fichiers écrits."""
    http = client or httpx.Client(timeout=120, follow_redirects=True)
    paths = files_for(suites)
    if workers <= 1:
        return sum(_fetch(http, rel, dest) for rel in paths)
    with ThreadPoolExecutor(max_workers=workers) as pool:  # ~1 500 petits fichiers : en parallèle
        return sum(pool.map(lambda rel: _fetch(http, rel, dest), paths))


def read_parquet(path: Path) -> pd.DataFrame:
    try:
        return pd.read_parquet(path)
    except ImportError as error:  # pyarrow absent : message clair plutôt qu'une trace obscure
        raise SystemExit("Lecture Parquet impossible : lance la commande avec « uv run --with pyarrow ... ».") from error


def load_index(dest: Path = DEFAULT_DIR) -> pd.DataFrame:
    """Un cas par ligne : case, dataset (RE1-OB...), suite, system, root_cause_service, fault..."""
    return read_parquet(dest / INDEX)


def load_case(case: str, dest: Path = DEFAULT_DIR) -> tuple[pd.DataFrame, int]:
    """Métriques du cas (une colonne « time » en secondes Unix + une colonne par métrique « service_indicateur »)
    et instant d'injection de la panne."""
    metrics = read_parquet(dest / case / "metrics.parquet")
    inject = int((dest / case / "inject_time.txt").read_text().strip())
    return metrics, inject


def main() -> None:
    parser = argparse.ArgumentParser(description="Télécharge et vérifie RCAEval (révision figée).")
    parser.add_argument("--suites", nargs="+", choices=SUITES, default=list(SUITES))
    parser.add_argument("--dest", type=Path, default=DEFAULT_DIR)
    args = parser.parse_args()
    written = download(args.dest, args.suites)
    n = len([c for c in CASES if suite_of(c) in args.suites])
    print(f"RCAEval {REVISION[:7]} : {n} pannes vérifiées dans {args.dest} ({written} fichiers téléchargés)")


if __name__ == "__main__":
    main()
