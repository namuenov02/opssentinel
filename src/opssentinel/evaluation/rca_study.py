"""Terrain 1 du cahier des charges : le classement des causes de Sentinel sur RCAEval (735 pannes réelles).

Question posée : quand une panne arrive, Sentinel met-il le BON service en tête de sa liste de causes ?

Protocole : celui de RCAEval (main.py), reproduit à l'identique pour que la comparaison avec les
méthodes publiées soit honnête :
- fenêtre normale = les 10 minutes avant l'injection, fenêtre anormale = les 10 minutes après
  (600 points à 1 s) ; latence p90 seulement, valeurs infinies et manquantes comblées ;
- une métrique constante dans l'une des deux fenêtres est écartée ; mémoire en Mo ;
- le classement des métriques est ramené aux services (« carts-db_cpu » -> carts), premier rang gardé ;
- AC@k = part des pannes où la vraie cause est dans les k premiers ; Avg@5 = moyenne de AC@1..AC@5.
Contrôle : notre réimplémentation de BARO retrouve à l'identique les chiffres publiés sur RE2-TT
(tableau 6 de l'article) : même données, même protocole.

Méthodes comparées, toutes sur exactement les mêmes 735 pannes :
- opssentinel        : le code de production. z-score de chaque métrique (méthode retenue sur NAB),
                       score d'un service = son pire |z|, classement par rank_causes (sans graphe :
                       RCAEval ne fournit pas les dépendances) ;
- opssentinel_robust : idem avec le z-score robuste (médiane, MAD) ;
- nsigma             : méthode publiée (RCAEval) : écart maximal en nombre d'écarts-types ;
- baro               : méthode publiée (Pham et al., FSE 2024) : écart maximal en écarts interquartiles ;
- hasard             : niveau d'un classement tiré au sort, calculé exactement (pas simulé).

    uv run --with pyarrow python -m opssentinel.evaluation.rca_study      # ~3 min
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.preprocessing import RobustScaler, StandardScaler

from opssentinel.evaluation import rcaeval
from opssentinel.sentinel.detectors import metric_score
from opssentinel.sentinel.rca import rank_causes

METHODS = ["opssentinel", "opssentinel_robust", "nsigma", "baro"]
LABELS = {"opssentinel": "OpsSentinel (z-score, production)", "opssentinel_robust": "OpsSentinel (z-score robuste)",
          "nsigma": "NSigma (publiée)", "baro": "BARO (publiée)", "chance": "hasard"}
WINDOW_POINTS = 600  # RCAEval : length = 20 min -> 20 * 60 // 2 points de chaque côté (1 point par seconde)
PRODUCTION_RECENT = 180  # Sentinel compare les 3 dernières minutes à la référence (config detection.recent_minutes)
KS = (1, 2, 3, 4, 5)

# Pham et al., « RCAEval », WWW Companion 2025, tableau 6 : RE2-TT (90 pannes), moyenne des 6 types de panne.
PUBLISHED_RE2_TT = {  # méthode : (AC@1, AC@3, Avg@5)
    "BARO (métriques)": (0.67, 0.82, 0.80), "CausalRCA (métriques)": (0.22, 0.47, 0.43),
    "CIRCA (métriques)": (0.32, 0.47, 0.46), "MicroCause (métriques)": (0.10, 0.22, 0.20),
    "RCD (métriques)": (0.09, 0.13, 0.13), "MicroRank (traces)": (0.16, 0.37, 0.31),
    "TraceRCA (traces)": (0.66, 0.79, 0.77), "BARO (multi-source)": (0.69, 0.82, 0.81),
    "CIRCA (multi-source)": (0.06, 0.11, 0.13), "PDiagnose (multi-source)": (0.48, 0.70, 0.67),
    "RCD (multi-source)": (0.10, 0.64, 0.54),
}
PUBLISHED_BARO_RE2_TT_AVG5 = {"cpu": 0.72, "mem": 0.99, "disk": 1.0, "socket": 0.83, "delay": 0.63, "loss": 0.64}


def to_service(name: str) -> str:
    """Le service d'une métrique « service_indicateur », base de données rattachée à son service (règle RCAEval)."""
    return name.split("_")[0].replace("-db", "")


def _drop_constant(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[:, (frame != frame.iloc[0]).any()]


def prepare(data: pd.DataFrame, inject: int, dataset: str, points: int = WINDOW_POINTS,
            recent: int | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fenêtres normale et anormale d'une panne, prétraitées exactement comme RCAEval (main.py + baro.py).

    recent : ne garder que les `recent` premiers points après l'injection (analyse de sensibilité).
    """
    data = data.drop(columns=[c for c in ("time.1",) if c in data])
    data = data.loc[:, ~data.columns.str.endswith("_latency-50")]  # latence p90 seulement
    if dataset == "RE2-TT":  # RCAEval ne garde que les conteneurs de l'application (« ts-... »)
        data = data.loc[:, data.columns.str.startswith("ts-") | (data.columns == "time")]
    data = data.replace([np.inf, -np.inf], np.nan).ffill().fillna(0)
    normal = data[data["time"] < inject].tail(points)
    anomal = data[data["time"] >= inject].head(recent or points)
    rename = {c: c.replace("_latency-90", "_latency") for c in data.columns if c.endswith("_latency-90")}

    def clean(frame: pd.DataFrame) -> pd.DataFrame:
        frame = _drop_constant(frame.drop(columns=["time"]).rename(columns=rename))
        mem = [c for c in frame.columns if c.endswith("_mem")]
        return frame.assign(**{c: frame[c] / 1e6 for c in mem})  # mémoire en Mo

    normal, anomal = clean(normal), clean(anomal)
    common = [c for c in normal.columns if c in anomal.columns]
    return normal[common], anomal[common]


def _service_order(metric_ranks: list[str]) -> list[str]:
    order: list[str] = []
    for name in metric_ranks:
        service = to_service(name)
        if service not in order:
            order.append(service)
    return order


def rank_scaler(normal: pd.DataFrame, anomal: pd.DataFrame, robust: bool) -> list[str]:
    """BARO (robust=True : médiane et écart interquartile) ou NSigma (moyenne et écart-type), comme RCAEval :
    chaque métrique est normalisée sur la fenêtre normale, son score est son écart MAXIMAL après l'injection."""
    if normal.empty:
        return []
    scaler = (RobustScaler() if robust else StandardScaler()).fit(normal.to_numpy())
    scores = scaler.transform(anomal.to_numpy()).max(axis=0)
    ranked = sorted(zip(normal.columns, scores, strict=True), key=lambda kv: kv[1], reverse=True)
    return _service_order([name for name, _ in ranked])


def rank_opssentinel(normal: pd.DataFrame, anomal: pd.DataFrame, method: str = "zscore") -> list[str]:
    """Le code de production : metric_score (comme Sentinel.metric_signals) puis rank_causes (sentinel/rca.py)."""
    best: dict[str, float] = {}
    for name in normal.columns:
        score = abs(metric_score(method, normal[name], anomal[name]))
        service = to_service(name)
        best[service] = max(best.get(service, 0.0), score)
    return [service for service, _, _ in rank_causes(best)]


def rankings(normal: pd.DataFrame, anomal: pd.DataFrame) -> dict[str, list[str]]:
    return {"opssentinel": rank_opssentinel(normal, anomal, "zscore"),
            "opssentinel_robust": rank_opssentinel(normal, anomal, "robust_z"),
            "nsigma": rank_scaler(normal, anomal, robust=False),
            "baro": rank_scaler(normal, anomal, robust=True)}


def position(order: list[str], truth: str) -> int:
    """Rang (1 = en tête) de la vraie cause, 0 si elle n'est pas classée."""
    return order.index(truth) + 1 if truth in order else 0


def evaluate(dest: Path = rcaeval.DEFAULT_DIR, cases: list[str] | None = None, recent: int | None = None,
             log=print) -> pd.DataFrame:
    index = rcaeval.load_index(dest)
    if cases is not None:
        index = index[index["case"].isin(cases)]
    rows = []
    started = time.perf_counter()
    for i, case in enumerate(index.itertuples(index=False), 1):
        data, inject = rcaeval.load_case(case.case, dest)
        normal, anomal = prepare(data, inject, case.dataset, recent=recent)
        n_services = len({to_service(c) for c in normal.columns})
        row = {"case": case.case, "dataset": case.dataset, "suite": case.suite, "fault": case.fault,
               "truth": case.root_cause_service, "n_services": n_services}
        for method, order in rankings(normal, anomal).items():
            row[method] = position(order, case.root_cause_service)
        rows.append(row)
        if i % 100 == 0:
            log(f"  {i}/{len(index)} pannes ({time.perf_counter() - started:.0f} s)")
    return pd.DataFrame(rows)


def chance_ac(n: int, k: int) -> float:
    return min(k, n) / n if n else 0.0


def scores(frame: pd.DataFrame) -> dict[str, dict[str, float]]:
    """AC@1, AC@3, Avg@5 de chaque méthode (et du hasard) sur un ensemble de pannes."""
    out = {}
    for method in METHODS:
        pos = frame[method].to_numpy()
        ac = {k: float(np.mean((pos >= 1) & (pos <= k))) for k in KS}
        out[method] = {"ac1": ac[1], "ac3": ac[3], "avg5": float(np.mean([ac[k] for k in KS]))}
    ac = {k: float(np.mean([chance_ac(n, k) for n in frame["n_services"]])) for k in KS}
    out["chance"] = {"ac1": ac[1], "ac3": ac[3], "avg5": float(np.mean([ac[k] for k in KS]))}
    return out


def _avg5_per_case(frame: pd.DataFrame, method: str) -> np.ndarray:
    pos = frame[method].to_numpy()
    return np.mean([(pos >= 1) & (pos <= k) for k in KS], axis=0)


def bootstrap(frame: pd.DataFrame, n: int = 2000, seed: int = 0, against=("baro", "nsigma")) -> dict:
    """Intervalles à 95 % de l'Avg@5 par rééchantillonnage des pannes (2 000 tirages), et comparaison
    appariée aux méthodes publiées : mêmes pannes tirées pour toutes les méthodes."""
    rng = np.random.default_rng(seed)
    per_case = {m: _avg5_per_case(frame, m) for m in METHODS}
    draws = rng.integers(0, len(frame), size=(n, len(frame)))
    means = {m: v[draws].mean(axis=1) for m, v in per_case.items()}
    out = {m: {"low": float(np.percentile(v, 2.5)), "high": float(np.percentile(v, 97.5))} for m, v in means.items()}
    for m in METHODS:
        for other in against:
            diff = means[m] - means[other]
            out[m] |= {f"diff_vs_{other}_low": float(np.percentile(diff, 2.5)),
                       f"diff_vs_{other}_high": float(np.percentile(diff, 97.5)),
                       f"share_at_least_{other}": float(np.mean(diff >= 0))}
    return out


def summarize(frame: pd.DataFrame) -> dict:
    groups = {"overall": frame}
    groups |= {suite: g for suite, g in frame.groupby("suite")}
    groups |= {dataset: g for dataset, g in frame.groupby("dataset")}
    summary = {name: {"cases": len(g)} | scores(g) for name, g in groups.items()}
    by_fault = {fault: {"cases": len(g)} | scores(g) for fault, g in frame.groupby("fault")}
    tt = frame[frame["dataset"] == "RE2-TT"]
    reproduction = {}
    if len(tt):
        ours = {f: float(_avg5_per_case(g, "baro").mean()) for f, g in tt.groupby("fault")}
        reproduction = {f: {"ours": round(ours[f], 2), "published": v} for f, v in PUBLISHED_BARO_RE2_TT_AVG5.items()
                        if f in ours}
    return {"summary": summary, "by_fault": by_fault, "bootstrap": bootstrap(frame),
            "bootstrap_by_suite": {s: bootstrap(g) for s, g in frame.groupby("suite")},
            "reproduction_baro_re2_tt": reproduction}


def main() -> None:
    parser = argparse.ArgumentParser(description="Classement des causes sur RCAEval (terrain 1).")
    parser.add_argument("--data", type=Path, default=rcaeval.DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=Path("docs/evaluation/results"))
    args = parser.parse_args()
    rcaeval.download(args.data)  # ne retélécharge que ce qui manque ou a changé
    args.out.mkdir(parents=True, exist_ok=True)
    print(f"RCAEval {rcaeval.REVISION[:7]} : protocole RCAEval (10 min avant / 10 min après l'injection)")
    frame = evaluate(args.data)
    frame.to_csv(args.out / "rcaeval_par_panne.csv", index=False)
    result = {"revision": rcaeval.REVISION, "window_points": WINDOW_POINTS, "methods": LABELS,
              "published_re2_tt": PUBLISHED_RE2_TT} | summarize(frame)
    print(f"Sensibilité : fenêtre anormale de {PRODUCTION_RECENT // 60} min (réglage de production de Sentinel)")
    short = evaluate(args.data, recent=PRODUCTION_RECENT)
    short.to_csv(args.out / "rcaeval_par_panne_fenetre_3min.csv", index=False)
    groups = {"overall": short} | {suite: g for suite, g in short.groupby("suite")}
    result["sensitivity_recent_3min"] = {name: {"cases": len(g)} | scores(g) for name, g in groups.items()}
    (args.out / "rcaeval.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    s = result["summary"]["overall"]
    print(f"\n{len(frame)} pannes. Avg@5 (AC@1) :")
    for m in [*METHODS, "chance"]:
        print(f"  {LABELS[m]:36s} {s[m]['avg5']:.3f} ({s[m]['ac1']:.3f})")
    print("Contrôle BARO sur RE2-TT (nous / publié) :",
          {f: (v["ours"], v["published"]) for f, v in result["reproduction_baro_re2_tt"].items()})


if __name__ == "__main__":
    main()
