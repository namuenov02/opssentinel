"""Choix du détecteur d'anomalies de Sentinel : 5 modèles comparés sur NAB, dans les MÊMES conditions.

Question : quel modèle Sentinel doit-il utiliser pour juger une métrique (CPU, réseau, latence...) ?

Modèles comparés (tous non supervisés : en production, on n'a pas d'étiquettes d'incidents) :
- zscore    : z-score classique (moyenne, écart-type) — la méthode de référence (v1) ;
- robust_z  : z-score robuste (médiane, MAD) — la méthode actuelle de Sentinel ;
- iforest   : Isolation Forest (forêt d'arbres aléatoires qui « isolent » les points rares) ;
- ocsvm     : One-Class SVM (le SVM des anomalies : une frontière autour du comportement normal) ;
- lof       : Local Outlier Factor (un point est anormal si son voisinage est moins dense).

Protocole (identique pour tous, seul le modèle change) :
1. Les 15 % premiers points de chaque série servent d'apprentissage et ne sont jamais notés
   (« période probatoire » de NAB).
2. Ensuite, flux causal : à chaque instant, le modèle ne voit que le passé. La référence est
   l'historique des 2 derniers jours, rafraîchie toutes les 12 h (le modèle est réentraîné).
3. Une alerte = score au-dessus du seuil ; une même alerte n'est pas répétée pendant 1 h.
4. Le seuil de chaque modèle est choisi SANS voir la série notée (validation croisée
   « leave-one-series-out ») : on le règle sur les autres séries, puis on note la série mise
   de côté. C'est la protection contre un résultat trop optimiste.

Mesures (celles du cahier des charges, pas l'accuracy) :
taux de détection (rappel), précision des alertes, F1, fausses alertes par jour,
délai de détection, temps de calcul par point.

    uv run python -m opssentinel.evaluation.detection_study --corpus ops
"""

from __future__ import annotations

import argparse
import json
import time
import warnings
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.neighbors import LocalOutlierFactor
from sklearn.svm import OneClassSVM

from opssentinel.evaluation import nab
from opssentinel.sentinel.detectors import MAD_TO_STD

DETECTORS = ["zscore", "robust_z", "iforest", "ocsvm", "lof"]
PROBATION = 0.15  # convention NAB
HISTORY = pd.Timedelta(days=2)
REFRESH = pd.Timedelta(hours=12)
COOLDOWN = pd.Timedelta(hours=1)
EMBED = 6  # les modèles voient la forme des 6 derniers points (30 min à 5 min d'intervalle)
THRESHOLDS = np.round(np.geomspace(1.5, 60, 45), 3)


@dataclass
class Scored:
    """Scores d'un détecteur sur une série (uniquement la partie notée, après la période probatoire)."""

    key: str
    detector: str
    times: np.ndarray  # datetime64
    scores: np.ndarray
    seconds: float  # temps total d'apprentissage + notation


def _robust_scale(ref: np.ndarray) -> tuple[float, float]:
    """Même règle que sentinel.detectors.robust_z : médiane, MAD, plancher de 1 % du niveau."""
    med = float(np.median(ref))
    scale = MAD_TO_STD * float(np.median(np.abs(ref - med)))
    return med, max(scale, 0.01 * abs(med), 1e-9)


def _embed(y: np.ndarray, ends: np.ndarray) -> np.ndarray:
    """Fenêtres glissantes : ligne i = y[ends[i]-EMBED+1 .. ends[i]]."""
    idx = ends[:, None] + np.arange(-EMBED + 1, 1)[None, :]
    return y[np.clip(idx, 0, len(y) - 1)]


def _model(detector: str):
    if detector == "iforest":
        return IsolationForest(n_estimators=100, random_state=0)
    if detector == "ocsvm":
        return OneClassSVM(kernel="rbf", nu=0.05, gamma="scale")
    return LocalOutlierFactor(n_neighbors=35, novelty=True)


def _model_scores(detector: str, train: np.ndarray, test: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scores « plus grand = plus anormal » pour la référence (in-sample) et pour les nouveaux points."""
    model = _model(detector)
    jitter = np.random.default_rng(0).normal(0, 1e-6, train.shape)  # départage les fenêtres identiques
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model.fit(train + jitter)
        if detector == "lof":  # avec novelty=True, la référence se lit dans negative_outlier_factor_
            return -model.negative_outlier_factor_, -model.score_samples(test)
        if detector == "ocsvm":
            return -model.decision_function(train), -model.decision_function(test)
        return -model.score_samples(train), -model.score_samples(test)


def score_series(y: np.ndarray, times: np.ndarray, detector: str,
                 history_span: pd.Timedelta = HISTORY) -> tuple[np.ndarray, int, float]:
    """Scores causaux de la partie notée. Renvoie (scores, indice du 1er point noté, secondes)."""
    step = pd.Timedelta(np.median(np.diff(times)))
    history, refresh = max(EMBED + 20, int(history_span / step)), max(1, int(REFRESH / step))
    start = max(int(len(y) * PROBATION), EMBED + 20)
    out = np.zeros(len(y) - start)
    t0 = time.perf_counter()
    for r in range(start, len(y), refresh):
        ref = y[max(0, r - history): r]
        block = np.arange(r, min(r + refresh, len(y)))
        med, scale = _robust_scale(ref)
        if detector == "zscore":
            out[block - start] = np.abs(y[block] - ref.mean()) / max(ref.std(ddof=1), 1e-9)  # comme pandas
        elif detector == "robust_z":
            out[block - start] = np.abs(y[block] - med) / scale
        else:
            ref_ends = np.arange(max(EMBED - 1, r - history), r)
            ref_x = (_embed(y, ref_ends) - med) / scale
            new_x = (_embed(y, block) - med) / scale
            ref_s, new_s = _model_scores(detector, ref_x, new_x)
            s_med, s_scale = _robust_scale(ref_s)
            out[block - start] = (new_s - s_med) / max(s_scale, 1e-6)  # « combien de MAD au-dessus du normal »
    return out, start, time.perf_counter() - t0


# ---- mesures par événements -------------------------------------------------------------------
@dataclass
class Counts:
    windows: int = 0
    detected: int = 0
    true_alerts: int = 0
    false_alerts: int = 0
    days: float = 0.0
    delays: tuple = ()

    def __add__(self, other: Counts) -> Counts:
        return Counts(self.windows + other.windows, self.detected + other.detected,
                      self.true_alerts + other.true_alerts, self.false_alerts + other.false_alerts,
                      self.days + other.days, self.delays + other.delays)

    def metrics(self) -> dict:
        alerts = self.true_alerts + self.false_alerts
        precision = self.true_alerts / alerts if alerts else 0.0
        recall = self.detected / self.windows if self.windows else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        return {"recall": recall, "precision": precision, "f1": f1,
                "false_alerts_per_day": self.false_alerts / self.days if self.days else 0.0,
                "median_delay_min": float(np.median(self.delays)) if self.delays else float("nan"),
                "windows": self.windows, "detected": self.detected,
                "true_alerts": self.true_alerts, "false_alerts": self.false_alerts}


def count_events(times: np.ndarray, scores: np.ndarray, threshold: float, windows: list, labels: list) -> Counts:
    """Compare les alertes aux fenêtres annotées.

    - fenêtre détectée : au moins un point au-dessus du seuil dans la fenêtre ;
      délai = premier de ces points − instant annoté de l'anomalie (négatif = avant le pic) ;
    - alertes : débuts d'alerte, espacés d'au moins COOLDOWN ; vraie si dans une fenêtre, fausse sinon.
    """
    first, last = times[0], times[-1]
    alarm_idx = np.nonzero(scores >= threshold)[0]
    onsets, last_onset = [], None
    for i in alarm_idx:
        if last_onset is None or times[i] - last_onset >= COOLDOWN:
            onsets.append(times[i])
            last_onset = times[i]
    onsets = np.array(onsets, dtype="datetime64[ns]")
    in_window = np.zeros(len(onsets), dtype=bool)
    detected, delays, scored_windows = 0, [], 0
    alarm_times = times[alarm_idx]
    for (start, end), label in zip(windows, labels, strict=True):
        start, end, label = (np.datetime64(pd.Timestamp(x)) for x in (start, end, label))
        if end < first or start > last:
            continue  # fenêtre dans la période probatoire (non notée), comme dans NAB
        scored_windows += 1
        in_window |= (onsets >= start) & (onsets <= end)
        hits = alarm_times[(alarm_times >= start) & (alarm_times <= end)]
        if hits.size:
            detected += 1
            delays.append(float((hits[0] - label) / np.timedelta64(1, "m")))
    days = float((last - first) / np.timedelta64(1, "D"))
    return Counts(scored_windows, detected, int(in_window.sum()), int((~in_window).sum()), days, tuple(delays))


# ---- étude complète ---------------------------------------------------------------------------
def run(dest: Path, corpus: str, detectors: list[str], log: Callable[[str], None] = print,
        history_span: pd.Timedelta = HISTORY) -> dict:
    windows, labels = nab.load_windows(dest), nab.load_labels(dest)
    keys = nab.series_keys(corpus)
    table: dict[str, dict[str, list[Counts]]] = {d: {} for d in detectors}  # détecteur -> série -> par seuil
    seconds: dict[str, float] = dict.fromkeys(detectors, 0.0)
    points = 0
    for key in keys:
        frame = nab.load_series(key, dest)
        y, times = frame["value"].to_numpy(float), frame["timestamp"].to_numpy("datetime64[ns]")
        win = sorted(windows.get(key, []))
        lab = sorted(labels.get(key, []))
        if len(lab) != len(win):  # NAB : une étiquette par fenêtre ; sécurité si ce n'est pas le cas
            lab = [a + (b - a) / 2 for a, b in win]
        for d in detectors:
            scores, start, secs = score_series(y, times, d, history_span)
            seconds[d] += secs
            table[d][key] = [count_events(times[start:], scores, t, win, lab) for t in THRESHOLDS]
        points += len(y) - max(int(len(y) * PROBATION), EMBED + 20)
        log(f"  {key} ({len(y)} points, {len(win)} fenêtres)")

    summary, per_series = {}, []
    for d in detectors:
        series = table[d]
        total_by_t = [sum((series[k][j] for k in keys), Counts()) for j in range(len(THRESHOLDS))]
        best_global = int(np.argmax([c.metrics()["f1"] for c in total_by_t]))
        loso_total, chosen = Counts(), []
        for k in keys:  # le seuil de k est choisi sur les AUTRES séries
            others = [sum((series[o][j] for o in keys if o != k), Counts()) for j in range(len(THRESHOLDS))]
            f1s = np.array([c.metrics()["f1"] for c in others])
            j = int(np.flatnonzero(f1s == f1s.max())[-1])  # à égalité : le seuil le plus haut (moins d'alertes)
            chosen.append(THRESHOLDS[j])
            loso_total += series[k][j]
            per_series.append({"detector": d, "series": k, "threshold": float(THRESHOLDS[j]),
                               **series[k][j].metrics()})
        summary[d] = {**loso_total.metrics(),
                      "threshold_median": float(np.median(chosen)),
                      "us_per_point": 1e6 * seconds[d] / points,
                      "optimistic_f1_global_threshold": total_by_t[best_global].metrics()["f1"],
                      "global_threshold": float(THRESHOLDS[best_global])}
    return {"corpus": corpus, "nab_commit": nab.NAB_COMMIT, "series": len(keys), "scored_points": points,
            "protocol": {"probation": PROBATION, "history": str(history_span), "refresh": str(REFRESH),
                         "cooldown": str(COOLDOWN), "embed_points": EMBED},
            "summary": summary, "per_series": per_series}


def bootstrap_f1(per_series: list[dict], n: int = 2000, seed: int = 0) -> dict:
    """Incertitude : on rééchantillonne les SÉRIES (avec remise) et on recalcule le F1 de chaque modèle.

    Renvoie, par modèle, l'intervalle à 95 % du F1 et la part des tirages où il bat chacun des autres.
    Les tirages sont appariés (mêmes séries pour tous les modèles) : la comparaison est équitable.
    """
    frame = pd.DataFrame(per_series)
    detectors = list(dict.fromkeys(frame["detector"]))
    keys = sorted(frame["series"].unique())
    cols = ["windows", "detected", "true_alerts", "false_alerts"]
    counts = {d: frame[frame["detector"] == d].set_index("series").loc[keys, cols].to_numpy(float)
              for d in detectors}
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, len(keys), size=(n, len(keys)))
    f1 = {}
    for d in detectors:
        s = counts[d][draws].sum(axis=1)  # (n, 4)
        alerts = s[:, 2] + s[:, 3]
        precision = np.divide(s[:, 2], alerts, out=np.zeros(n), where=alerts > 0)
        recall = np.divide(s[:, 1], s[:, 0], out=np.zeros(n), where=s[:, 0] > 0)
        f1[d] = np.divide(2 * precision * recall, precision + recall, out=np.zeros(n),
                          where=precision + recall > 0)
    return {d: {"f1_ci95": [float(np.percentile(f1[d], 2.5)), float(np.percentile(f1[d], 97.5))],
                "wins_against": {o: float(np.mean(f1[d] > f1[o])) for o in detectors if o != d}}
            for d in detectors}


def choose(summary: dict, tolerance: float = 0.02) -> str:
    """Règle de décision écrite AVANT de regarder les résultats :
    1) meilleur F1 (équilibre entre pannes vues et fausses alertes) ;
    2) parmi les modèles à moins de `tolerance` du meilleur F1 : le moins de fausses alertes par jour ;
    3) puis le moins coûteux en calcul."""
    best = max(v["f1"] for v in summary.values())
    close = [d for d, v in summary.items() if v["f1"] >= best - tolerance]
    return min(close, key=lambda d: (round(summary[d]["false_alerts_per_day"], 2), summary[d]["us_per_point"]))


def format_table(summary: dict) -> str:
    rows = [{"modèle": d, "rappel": f"{v['recall']:.2f}", "précision": f"{v['precision']:.2f}",
             "F1": f"{v['f1']:.3f}", "fausses alertes/jour": f"{v['false_alerts_per_day']:.2f}",
             "délai médian (min)": f"{v['median_delay_min']:.0f}", "µs/point": f"{v['us_per_point']:.0f}",
             "seuil médian": f"{v['threshold_median']:.1f}"} for d, v in summary.items()]
    return pd.DataFrame(rows).to_string(index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare 5 détecteurs d'anomalies sur NAB.")
    parser.add_argument("--corpus", choices=["ops", "all"], default="ops")
    parser.add_argument("--data", type=Path, default=nab.DEFAULT_DIR)
    parser.add_argument("--out", type=Path, default=Path("docs/evaluation/results"))
    parser.add_argument("--detectors", nargs="+", default=DETECTORS, choices=DETECTORS)
    parser.add_argument("--history-days", type=float, default=HISTORY / pd.Timedelta(days=1),
                        help="analyse de sensibilité : longueur de l'historique de référence")
    args = parser.parse_args()
    history_span = pd.Timedelta(days=args.history_days)
    suffix = "" if history_span == HISTORY else f"_historique_{args.history_days:g}j"
    nab.download(args.data, args.corpus)
    print(f"NAB {nab.NAB_COMMIT[:7]}, corpus « {args.corpus} »")
    result = run(args.data, args.corpus, args.detectors, history_span=history_span)
    result["chosen"] = choose(result["summary"])
    result["bootstrap"] = bootstrap_f1(result["per_series"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"detection_{args.corpus}{suffix}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    pd.DataFrame(result["per_series"]).to_csv(args.out / f"detection_{args.corpus}{suffix}_par_serie.csv", index=False,
                                              float_format="%.4g")
    print(f"\n{result['series']} séries, {result['scored_points']} points notés\n")
    print(format_table(result["summary"]))
    print(f"\nModèle retenu par la règle de décision : {result['chosen']}")
    for d, b in result["bootstrap"].items():
        lo, hi = b["f1_ci95"]
        print(f"  {d:9s} F1 IC95 % [{lo:.2f} ; {hi:.2f}]  bat {result['chosen']} dans "
              f"{b['wins_against'].get(result['chosen'], float('nan')):.0%} des tirages")


if __name__ == "__main__":
    main()

__all__ = ["DETECTORS", "Counts", "asdict", "bootstrap_f1", "choose", "count_events", "run", "score_series"]
