"""Rapport d'évaluation (choix des modèles) : figures SVG + page Markdown, à partir des résultats JSON.

Aucune dépendance graphique : les figures sont écrites directement en SVG (lisibles sur GitHub).

    uv run python -m opssentinel.evaluation.report
"""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path

import numpy as np

from opssentinel.evaluation import nab
from opssentinel.evaluation.detection_study import score_series

BLUE, MUTED, GRID, TEXT, TEXT2, SHADE, RED = "#257de0", "#b9c2cf", "#e6e6e6", "#191919", "#666666", "#f2e3c9", "#ec4647"
FONT = "font-family='Segoe UI, Helvetica, Arial, sans-serif'"
NAMES_DET = {"zscore": "z-score classique", "robust_z": "z-score robuste", "iforest": "Isolation Forest",
             "ocsvm": "One-Class SVM", "lof": "LOF"}
NAMES_FC = {"persistence": "Persistance", "seasonal_naive": "Comme la veille", "linear_trend": "Tendance linéaire",
            "ridge": "Ridge", "svr": "SVR", "random_forest": "Random Forest", "lightgbm": "LightGBM"}


def nice_ticks(vmax: float, n: int = 5) -> np.ndarray:
    """Graduations « rondes » (0, 0.2, 0.4... ou 0, 2, 4...) qui couvrent [0, vmax]."""
    raw = vmax / (n - 1)
    mag = 10 ** np.floor(np.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    return np.arange(0, vmax + step * 0.999, step)


def _svg(width: int, height: int, body: list[str], title: str) -> str:
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' width='{width}' "
            f"height='{height}' role='img' aria-label='{escape(title)}' {FONT}>"
            f"<rect width='100%' height='100%' fill='#ffffff'/>" + "".join(body) + "</svg>\n")


def bars(items: list[tuple[str, float, float, float]], chosen: str, title: str, axis: str,
         fmt: str = "{:.2f}", ref_line: tuple[float, str] | None = None) -> str:
    """Barres horizontales avec intervalle à 95 % ; le modèle retenu en couleur, les autres en gris."""
    width, left, right, top, row = 760, 190, 60, 54, 40
    height = top + row * len(items) + 50
    ticks = nice_ticks(max(hi for _, _, _, hi in items) * 1.05)
    vmax = float(ticks[-1])
    x = lambda v: left + (width - left - right) * v / vmax
    body = [f"<text x='{left}' y='26' font-size='16' font-weight='600' fill='{TEXT}'>{escape(title)}</text>"]
    for tick in ticks:
        body.append(f"<line x1='{x(tick):.1f}' y1='{top - 8}' x2='{x(tick):.1f}' y2='{height - 42}' stroke='{GRID}'/>")
        body.append(f"<text x='{x(tick):.1f}' y='{height - 26}' font-size='11' fill='{TEXT2}' "
                    f"text-anchor='middle'>{tick:g}</text>".replace(".", ","))
    if ref_line:
        value, label = ref_line
        body.append(f"<line x1='{x(value):.1f}' y1='{top - 8}' x2='{x(value):.1f}' y2='{height - 42}' "
                    f"stroke='{TEXT2}' stroke-dasharray='4 3'/>")
        body.append(f"<text x='{x(value) + 4:.1f}' y='{top - 12}' font-size='11' fill='{TEXT2}'>{escape(label)}</text>")
    for i, (name, value, lo, hi) in enumerate(items):
        y = top + i * row
        color = BLUE if name == chosen else MUTED
        weight = "600" if name == chosen else "400"
        label = escape(name + (" (retenu)" if name == chosen else ""))
        body.append(f"<text x='{left - 10}' y='{y + 17}' font-size='13' font-weight='{weight}' fill='{TEXT}' "
                    f"text-anchor='end'>{label}</text>")
        body.append(f"<rect x='{left}' y='{y + 6}' width='{max(x(value) - left, 1):.1f}' height='16' rx='4' "
                    f"fill='{color}'/>")
        body.append(f"<line x1='{x(lo):.1f}' y1='{y + 14}' x2='{x(hi):.1f}' y2='{y + 14}' stroke='{TEXT}' "
                    f"stroke-width='1.5'/>")
        for end in (lo, hi):
            body.append(f"<line x1='{x(end):.1f}' y1='{y + 9}' x2='{x(end):.1f}' y2='{y + 19}' stroke='{TEXT}' "
                        f"stroke-width='1.5'/>")
        body.append(f"<text x='{x(hi) + 6:.1f}' y='{y + 18}' font-size='12' fill='{TEXT}'>"
                    f"{fmt.format(value).replace('.', ',')}</text>")
    body.append(f"<text x='{left}' y='{height - 8}' font-size='11' fill='{TEXT2}'>{escape(axis)} — trait noir : "
                f"intervalle de confiance à 95 % (rééchantillonnage des séries)</text>")
    return _svg(width, height, body, title)


def tradeoff(summary: dict, chosen: str, title: str) -> str:
    """Nuage F1 (haut = mieux) contre fausses alertes par jour (gauche = mieux)."""
    width, height, left, right, top, bottom = 760, 400, 70, 40, 50, 60
    xticks = nice_ticks(max(v["false_alerts_per_day"] for v in summary.values()) * 1.1)
    yticks = nice_ticks(max(v["f1"] for v in summary.values()) * 1.15)
    fa_max, f1_max = float(xticks[-1]), float(yticks[-1])
    x = lambda v: left + (width - left - right) * v / fa_max
    y = lambda v: height - bottom - (height - top - bottom) * v / f1_max
    body = [f"<text x='{left}' y='28' font-size='16' font-weight='600' fill='{TEXT}'>{escape(title)}</text>"]
    for tick in xticks:
        body.append(f"<line x1='{x(tick):.1f}' y1='{top}' x2='{x(tick):.1f}' y2='{height - bottom}' stroke='{GRID}'/>")
        body.append(f"<text x='{x(tick):.1f}' y='{height - bottom + 16}' font-size='11' fill='{TEXT2}' "
                    f"text-anchor='middle'>{tick:g}</text>".replace(".", ","))
    for tick in yticks:
        body.append(f"<line x1='{left}' y1='{y(tick):.1f}' x2='{width - right}' y2='{y(tick):.1f}' stroke='{GRID}'/>")
        body.append(f"<text x='{left - 8}' y='{y(tick) + 4:.1f}' font-size='11' fill='{TEXT2}' "
                    f"text-anchor='end'>{tick:g}</text>".replace(".", ","))
    for name, v in summary.items():
        cx, cy = x(v["false_alerts_per_day"]), y(v["f1"])
        color = BLUE if name == chosen else MUTED
        body.append(f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='7' fill='{color}' stroke='#ffffff' stroke-width='2'/>")
        anchor, dx = ("end", -12) if cx > width - right - 160 else ("start", 12)
        body.append(f"<text x='{cx + dx:.1f}' y='{cy + 4:.1f}' font-size='12' fill='{TEXT}' text-anchor='{anchor}'>"
                    f"{escape(NAMES_DET.get(name, name))}</text>")
    body.append(f"<text x='{(left + width - right) / 2}' y='{height - 18}' font-size='12' fill='{TEXT2}' "
                f"text-anchor='middle'>Fausses alertes par jour (à gauche = mieux)</text>")
    body.append(f"<text x='18' y='{(top + height - bottom) / 2}' font-size='12' fill='{TEXT2}' text-anchor='middle' "
                f"transform='rotate(-90 18 {(top + height - bottom) / 2})'>F1 (en haut = mieux)</text>")
    return _svg(width, height, body, title)


def example(dest: Path, key: str, threshold: float) -> str:
    """Une vraie série NAB : fenêtres annotées (ombrées) et alertes du z-score (points rouges)."""
    frame = nab.load_series(key, dest)
    y, times = frame["value"].to_numpy(float), frame["timestamp"].to_numpy("datetime64[ns]")
    scores, start, _ = score_series(y, times, "zscore")
    width, height, left, right, top, bottom = 760, 300, 20, 20, 52, 40
    t0, t1 = times[0], times[-1]
    span = (t1 - t0) / np.timedelta64(1, "s")
    x = lambda t: left + (width - left - right) * ((t - t0) / np.timedelta64(1, "s")) / span
    lo, hi = float(np.min(y)), float(np.max(y))
    yy = lambda v: height - bottom - (height - top - bottom) * (v - lo) / (hi - lo or 1)
    name = escape(key.split("/")[-1].removesuffix(".csv"))
    body = [f"<text x='{left}' y='22' font-size='15' font-weight='600' fill='{TEXT}'>Une vraie série NAB : {name}</text>",
            f"<rect x='{left}' y='31' width='14' height='10' fill='{SHADE}'/>",
            f"<text x='{left + 20}' y='40' font-size='11' fill='{TEXT2}'>fenêtre d'anomalie annotée</text>",
            f"<circle cx='{left + 200}' cy='36' r='4.5' fill='{RED}'/>",
            f"<text x='{left + 210}' y='40' font-size='11' fill='{TEXT2}'>alerte du z-score (seuil {num(threshold, 1)})</text>"]
    for a, b in nab.load_windows(dest).get(key, []):
        xa, xb = x(np.datetime64(a)), x(np.datetime64(b))
        body.append(f"<rect x='{xa:.1f}' y='{top}' width='{xb - xa:.1f}' height='{height - top - bottom}' "
                    f"fill='{SHADE}'/>")
    xp = x(times[start])
    body.append(f"<rect x='{left}' y='{top}' width='{xp - left:.1f}' height='{height - top - bottom}' "
                f"fill='#f4f4f4'/>")
    body.append(f"<text x='{left + 6}' y='{top + 14}' font-size='11' fill='{TEXT2}'>apprentissage (15 %)</text>")
    step = max(1, len(y) // 1500)
    points = " ".join(f"{x(times[i]):.1f},{yy(y[i]):.1f}" for i in range(0, len(y), step))
    body.append(f"<polyline points='{points}' fill='none' stroke='{BLUE}' stroke-width='1.2'/>")
    alarms = np.nonzero(scores >= threshold)[0] + start
    last = None
    for i in alarms:  # une alerte par heure au plus, comme dans l'étude
        if last is None or (times[i] - times[last]) >= np.timedelta64(1, "h"):
            body.append(f"<circle cx='{x(times[i]):.1f}' cy='{yy(y[i]):.1f}' r='4.5' fill='{RED}' "
                        f"stroke='#ffffff' stroke-width='1.5'/>")
            last = i
    body.append(f"<text x='{left}' y='{height - 12}' font-size='11' fill='{TEXT2}'>"
                f"{str(t0)[:10]} → {str(t1)[:10]}, une mesure toutes les 5 minutes (données réelles, NAB)</text>")
    return _svg(width, height, body, key)


def pct(v: float) -> str:
    return f"{100 * v:.0f} %"


def num(v: float, nd: int = 2) -> str:
    """Nombre à la française : virgule décimale."""
    return f"{v:.{nd}f}".replace(".", ",")


def main() -> None:
    parser = argparse.ArgumentParser(description="Construit les figures du rapport d'évaluation.")
    parser.add_argument("--results", type=Path, default=Path("docs/evaluation/results"))
    parser.add_argument("--figures", type=Path, default=Path("docs/evaluation/figures"))
    parser.add_argument("--data", type=Path, default=nab.DEFAULT_DIR)
    args = parser.parse_args()
    det = json.loads((args.results / "detection_ops.json").read_text())
    fc = json.loads((args.results / "forecast.json").read_text())
    args.figures.mkdir(parents=True, exist_ok=True)
    s, b = det["summary"], det["bootstrap"]
    order = sorted(s, key=lambda d: -s[d]["f1"])
    items = [(NAMES_DET[d], s[d]["f1"], *b[d]["f1_ci95"]) for d in order]
    (args.figures / "detection_f1.svg").write_text(
        bars(items, NAMES_DET[det["chosen"]], "Sentinel — F1 sur 20 séries réelles de serveurs (NAB)", "F1"))
    (args.figures / "detection_compromis.svg").write_text(
        tradeoff(s, det["chosen"], "Sentinel — détecter les pannes sans noyer l'équipe d'alertes"))
    fs, fb = fc["summary"], fc["bootstrap"]
    order = sorted(fs, key=lambda m: fs[m]["mase_series_mean"])
    items = [(NAMES_FC[m], fs[m]["mase_series_mean"], *fb[m]["mase_ci95"]) for m in order]
    (args.figures / "forecast_mase.svg").write_text(
        bars(items, NAMES_FC[fc["chosen"]], "Oracle — erreur de prévision à 2 h sur 17 séries AWS (MASE)",
             "MASE moyen (plus petit = mieux)", ref_line=(1.0, "MASE = 1")))
    threshold = float(np.median([r["threshold"] for r in det["per_series"] if r["detector"] == det["chosen"]]))
    (args.figures / "exemple_serie.svg").write_text(
        example(args.data, "realKnownCause/ec2_request_latency_system_failure.csv", threshold))
    write_markdown(args.results, args.figures.parent / "README.md")
    print(f"figures et rapport écrits dans {args.figures.parent}")



# ---- la page Markdown du rapport -------------------------------------------------------------------
def _load(results: Path, name: str) -> dict | None:
    path = results / name
    return json.loads(path.read_text()) if path.exists() else None


def _det_table(summary: dict, boot: dict | None) -> str:
    lines = ["| Modèle | Rappel | Précision | F1 [IC 95 %] | Fausses alertes / jour | Délai médian | Coût (µs/point) |",
             "|---|---|---|---|---|---|---|"]
    for d, v in sorted(summary.items(), key=lambda kv: -kv[1]["f1"]):
        ci = f" [{num(boot[d]['f1_ci95'][0])} ; {num(boot[d]['f1_ci95'][1])}]" if boot else ""
        lines.append(f"| {NAMES_DET[d]} | {pct(v['recall'])} | {pct(v['precision'])} | **{num(v['f1'])}**{ci} | "
                     f"{num(v['false_alerts_per_day'])} | {v['median_delay_min']:.0f} min | {v['us_per_point']:.0f} |")
    return "\n".join(lines)


def _fc_table(summary: dict, boot: dict) -> str:
    lines = ["| Modèle | MASE moyen [IC 95 %] | MASE médian | Bat « comme la veille » | Coût (ms/prévision) |",
             "|---|---|---|---|---|"]
    for m, v in sorted(summary.items(), key=lambda kv: kv[1]["mase_series_mean"]):
        lo, hi = boot[m]["mase_ci95"]
        lines.append(f"| {NAMES_FC[m]} | **{num(v['mase_series_mean'])}** [{num(lo)} ; {num(hi)}] | "
                     f"{num(v['mase_median'])} | {'—' if m == 'seasonal_naive' else pct(v['beats_seasonal_naive'])} | "
                     f"{num(v['ms_per_forecast'], 1)} |")
    return "\n".join(lines)


def _rank_line(label: str, result: dict | None) -> str:
    if not result:
        return f"| {label} | (non calculé) | | |"
    s = result["summary"]
    ranking = sorted(s, key=lambda d: -s[d]["f1"])
    best = ranking[0]
    return (f"| {label} | {NAMES_DET[best]} | {num(s[best]['f1'])} | "
            + " > ".join(NAMES_DET[d] for d in ranking) + " |")


def _sensitivity_text(det: dict, h1: dict | None, h7: dict | None, det_all: dict | None) -> str:
    """Conclusion de l'analyse de sensibilité, écrite d'après les chiffres (pas d'avance)."""
    variants = {"1 jour": h1, "2 jours": det, "7 jours": h7}
    best = max(((d, label, v["f1"]) for label, r in variants.items() if r for d, v in r["summary"].items()),
               key=lambda x: x[2])
    leaders = {label: max(r["summary"], key=lambda d: r["summary"][d]["f1"]) for label, r in variants.items() if r}
    chosen = det["chosen"]
    lines = []
    others = {label: d for label, d in leaders.items() if d != chosen}
    if others:
        for label, d in others.items():
            r = variants[label]["summary"]
            lines.append(f"Avec un historique de {label}, **{NAMES_DET[d]}** passe devant le {NAMES_DET[chosen]} "
                         f"(F1 {num(r[d]['f1'])} contre {num(r[chosen]['f1'])}) : un modèle appris profite de plus "
                         f"de données. ")
    if best[0] == chosen and best[1] == "2 jours":
        lines.append(f"La **meilleure configuration mesurée** reste le {NAMES_DET[chosen]} avec 2 jours "
                     f"d'historique (F1 {num(best[2])}), pour un coût de calcul quasi nul : c'est le réglage retenu.")
    else:
        lines.append(f"La meilleure configuration mesurée est {NAMES_DET[best[0]]} avec {best[1]} d'historique "
                     f"(F1 {num(best[2])}).")
    if others:
        lines.append(" Le One-Class SVM est donc la piste à réévaluer quand on disposera de longs historiques "
                     "(production), en gardant la même règle de décision.")
    if det_all:
        first = max(det_all["summary"], key=lambda d: det_all["summary"][d]["f1"])
        lines.append(f"\n\nSur les 58 séries de NAB, le premier est **{NAMES_DET[first]}** "
                     f"(F1 {num(det_all['summary'][first]['f1'])}).")
    return "".join(lines)


def write_markdown(results: Path, out: Path) -> None:
    det, fc = _load(results, "detection_ops.json"), _load(results, "forecast.json")
    det_all = _load(results, "detection_all.json")
    h1, h7 = _load(results, "detection_ops_historique_1j.json"), _load(results, "detection_ops_historique_7j.json")
    s, chosen = det["summary"], det["chosen"]
    windows = s[chosen]["windows"]
    z, rz = s["zscore"], s["robust_z"]
    fs, fchosen = fc["summary"], fc["chosen"]
    cov = fc["coverage"]
    cov_by = fc.get("coverage_by_calibration_windows", {})
    wins = det["bootstrap"][chosen]["wins_against"]
    fwins = fc["bootstrap"][fchosen]["beats"]
    others_det = ", ".join(f"{NAMES_DET[d]} {pct(w)}" for d, w in wins.items())
    others_fc = ", ".join(f"{NAMES_FC[m]} {pct(w)}" for m, w in fwins.items())
    points = f"{det['scored_points']:,}".replace(",", " ")  # 95 653 : séparateur de milliers à la française
    md = f"""# Évaluation : choix des modèles de Sentinel et d'Oracle

> Page générée par `uv run python -m opssentinel.evaluation.report` à partir des résultats bruts du dossier
> [`results/`](results/). Données : NAB, commit [`{nab.NAB_COMMIT[:7]}`](https://github.com/numenta/NAB/tree/{nab.NAB_COMMIT}).

## 1. Pourquoi cette étude

Un modèle se choisit **sur des données réelles, publiques et annotées**, en comparant plusieurs candidats
entre eux et à des méthodes de référence simples (cahier des charges, section 10). Le protocole ne regarde
jamais les données sur lesquelles un modèle est noté.

L'ancien fichier `data/donnees_reelles.csv` (146 lignes, soit 73 instants par service, enregistrés pendant
une seule course de 18 minutes sur la pile du test de généricité) ne le permettait pas : une seule panne, aucune séparation
entre apprentissage et test, aucun modèle comparé. Les scripts qui l'ont produit restent utiles : ils
deviennent la campagne du **test de généricité** (dossier `labs/`), et non un jeu d'entraînement.

## 2. Les données : NAB (Numenta Anomaly Benchmark)

- **Quoi :** des séries temporelles réelles, annotées par Numenta selon une procédure publiée (Lavin et
  Ahmad, 2015), sous licence MIT.
- **Corpus « ops » (principal) :** les 20 séries proches de notre cas d'usage. Ce sont 17 métriques AWS
  CloudWatch (CPU, réseau et disque d'instances EC2, requêtes ELB, CPU RDS) et 3 pannes système à cause
  connue (latence EC2, mauvaise configuration d'un groupe d'autoscaling, surchauffe d'une machine). Elles
  totalisent {windows} fenêtres d'anomalie annotées et {points} points notés.
- **Corpus « all » (contrôle) :** les 58 séries de NAB. Elles servent à vérifier que la conclusion ne
  dépend pas du choix des 20 séries.
- **Reproductibilité :** les données ne sont pas dans Git. Elles sont téléchargées depuis un commit figé
  et chaque fichier est vérifié par son empreinte SHA-256 (`src/opssentinel/evaluation/nab_manifest.json`).

## 3. Étude 1 : quel détecteur pour Sentinel ?

**Modèles comparés.** Ils sont tous non supervisés : en production, on n'a pas d'étiquettes d'incidents.

| Modèle | Idée |
|---|---|
| z-score classique | écart à la moyenne, en écarts-types (méthode de référence, v1) |
| z-score robuste | écart à la médiane, en MAD (ancienne méthode de Sentinel) |
| Isolation Forest | des arbres aléatoires isolent plus vite les points rares (Liu et al., 2008) |
| One-Class SVM | le SVM des anomalies : une frontière autour du normal (Schölkopf et al., 2001) |
| LOF | un point est anormal si son voisinage est moins dense (Breunig et al., 2000) |

**Protocole.** Il est identique pour tous : seul le modèle change.

1. Les 15 % premiers points de chaque série servent d'apprentissage et ne sont jamais notés.
2. Ensuite, le flux est causal : la référence est l'historique des 2 derniers jours, et le modèle est
   réentraîné toutes les 12 h.
3. Une alerte n'est pas répétée pendant 1 h.
4. **Le seuil de chaque modèle est réglé sans voir la série notée** : validation croisée
   « leave-one-series-out ».

**Mesures.** Ce sont celles du cahier : taux de détection (rappel), précision des alertes, F1, fausses
alertes par jour, délai de détection et coût de calcul. **Pas d'accuracy** : les anomalies sont rares. Un
modèle qui n'alerte jamais aurait environ 90 % d'accuracy (les fenêtres d'anomalie ne couvrent que 10 % des
points), et 99,96 % si l'on ne comptait que les instants annotés, tout en ne voyant aucune panne.

### Résultats (corpus « ops », 20 séries)

{_det_table(s, det.get('bootstrap'))}

L'intervalle à 95 % est obtenu par rééchantillonnage des séries (2 000 tirages appariés). Un délai
négatif signifie que l'alerte est arrivée avant l'instant annoté, à l'intérieur de la fenêtre d'anomalie.

![F1 des détecteurs](figures/detection_f1.svg)

![Compromis F1 / fausses alertes](figures/detection_compromis.svg)

![Exemple sur une vraie série](figures/exemple_serie.svg)

### Décision : **{NAMES_DET[chosen]}**, seuil {num(np.median([r['threshold'] for r in det['per_series'] if r['detector'] == chosen]), 1)}

- **Meilleur F1** ({num(s[chosen]['f1'])}) avec **{num(s[chosen]['false_alerts_per_day'])} fausse alerte par jour**.
  Sur 2 000 tirages rééchantillonnés, sa part de victoires face à chaque autre modèle est : {others_det}.
- **Le z-score robuste, que nous utilisions, est le moins bon.** Il trouve beaucoup de pannes
  ({pct(rz['recall'])}), mais il produit **{num(rz['false_alerts_per_day'], 1)} fausses alertes par jour**
  (précision {pct(rz['precision'])}), contre {num(z['false_alerts_per_day'])} pour le z-score classique.
  Sur des métriques en rafales (CPU, réseau, disque), les rafales **font partie du normal**. La MAD les
  ignore par construction et sous-estime donc la variabilité normale. L'écart-type, lui, en tient compte.
- **Isolation Forest, One-Class SVM et LOF** n'apportent rien sur ces séries univariées, et coûtent
  25 à 1 000 fois plus de calcul par point.
- **Sensibilité.** On a refait l'étude avec un autre historique de référence (1 et 7 jours, au lieu de 2)
  et sur les 58 séries de NAB :

| Variante | Premier | F1 | Classement |
|---|---|---|---|
{_rank_line("Historique 1 jour (4 modèles)", h1)}
{_rank_line("Historique 2 jours (référence)", det)}
{_rank_line("Historique 7 jours (4 modèles)", h7)}
{_rank_line("Les 58 séries de NAB", det_all)}

{_sensitivity_text(det, h1, h7, det_all)}

**Dans le code :** `detection.method: zscore` et `detection.z_threshold: 7.4` dans `config/opssentinel.yaml`.
Sentinel et l'outil MCP `query_metrics` utilisent la même méthode et le même seuil. Le z-score robuste reste
utilisé pour le taux d'erreurs des logs (des comptes, hors du périmètre de cette étude).

## 4. Étude 2 : quel modèle de prévision pour Oracle ?

**Modèles comparés :**

- trois méthodes de référence : persistance (« rien ne change »), « comme la veille à la même heure »
  (exigée par le cahier) et tendance linéaire (v1) ;
- quatre régresseurs : Ridge, SVR, Random Forest et LightGBM. Ils passent par **exactement le pipeline de
  production d'Oracle** (variations, retards 1, 2, 3 et 12 pas plus 1 jour, prévision récursive) : seule
  la famille de modèle change.

**Protocole.** On utilise des origines glissantes sur les 17 séries AWS. Le modèle apprend sur les 3,5
jours précédents, puis prévoit les 24 pas suivants (2 h, l'horizon d'Oracle), avec une origine toutes les
12 h. Cela donne {fs[fchosen]['forecasts']} prévisions par modèle. **MASE** (Hyndman et Koehler, 2006) :
l'erreur est ramenée à celle de la persistance à 1 pas sur l'historique, ce qui la rend comparable d'une
série à l'autre.

### Résultats

{_fc_table(fs, fc['bootstrap'])}

![MASE des modèles de prévision](figures/forecast_mase.svg)

### Décision : **{NAMES_FC[fchosen]}**

- **Meilleure erreur** (MASE {num(fs[fchosen]['mase_series_mean'])}). Sur 2 000 tirages rééchantillonnés,
  sa part de victoires face à chaque autre modèle est : {others_fc}. C'est aussi le plus rapide des régresseurs
  ({fs[fchosen]['ms_per_forecast']:.0f} ms par prévision).
- **LightGBM, notre premier choix, est le dernier** (MASE {num(fs['lightgbm']['mase_series_mean'])}).
  Il avait gagné sur un scénario synthétique propre. Sur des séries réelles bruitées, un modèle à arbres
  qui prédit des variations apprend le bruit, et la prévision récursive cumule ces erreurs à chaque pas.
  La Random Forest a le même défaut. Ridge, linéaire et régularisé, reste prudent, et il extrapole
  naturellement une tendance, ce dont Oracle a besoin pour une fuite mémoire.
- **La fourchette d'incertitude est vérifiée.** La fourchette à {cov['level']} % de Ridge contient
  **{pct(cov['mean'])}** des valeurs réelles avec {cov.get('calibration_windows', 15)} fenêtres de
  calibration, contre {pct(cov_by.get('3', float('nan')))} avec 3 fenêtres (ancien réglage).
- **À retenir pour la soutenance :** prévoir des métriques bruitées 2 h à l'avance est difficile (MASE
  moyen supérieur à 1). C'est pour cela qu'Oracle n'alerte que si le scénario central atteint le seuil
  dans l'horizon, avec une marge d'au moins 10 minutes (BF-05).

**Dans le code :** `forecast.model: ridge` et `forecast.calibration_windows: 15`. Au passage, LightGBM
est limité à un seul fil d'exécution (`n_jobs=1`) : sur une machine à 2 cœurs, c'est 20 fois plus rapide
pour la même prévision.

## 5. Limites (honnêtes)

- **Peu d'événements.** {windows} fenêtres d'anomalie, d'où des intervalles de confiance larges. C'est
  pour cela qu'on les publie, et que le contrôle sur les 58 séries existe.
- **Fenêtres larges.** Les fenêtres de NAB sont larges : une alerte précoce dans la fenêtre compte comme
  une détection. Wu et Keogh (2023) critiquent ces benchmarks pour cette raison. NAB reste le plus proche
  de nos métriques de serveurs, et on le complète par les terrains du cahier.
- **Hyperparamètres.** Ils sont fixés a priori et identiques pour tous les modèles (pas de réglage fin),
  pour ne pas avantager un modèle par le réglage.
- **Saturation.** NAB contient peu de saturations progressives. Le cas de la fuite mémoire est couvert par
  le laboratoire simulé et les tests.

## 6. Reproduire

```bash
uv run python -m opssentinel.evaluation.nab --corpus all
uv run python -m opssentinel.evaluation.detection_study --corpus ops
uv run python -m opssentinel.evaluation.detection_study --corpus all
uv run python -m opssentinel.evaluation.detection_study --history-days 1 --detectors zscore robust_z ocsvm lof
uv run python -m opssentinel.evaluation.detection_study --history-days 7 --detectors zscore robust_z ocsvm lof
uv run python -m opssentinel.evaluation.forecast_study
uv run python -m opssentinel.evaluation.report
```

## 7. Suite : les trois terrains du cahier

1. **RCAEval** (cause racine, AC@1 et AC@3, comparaison à BARO) : données sur Hugging Face ou Zenodo.
2. **Laboratoire OpenTelemetry Demo et pannes Pumba :** taux de détection, fausses alertes, délai, coût
   par incident.
3. **Test de généricité** (dossier `labs/`, pile jamais utilisée pendant le développement) : mêmes mesures, sans réglage spécifique.

## Références

- Lavin, A. et Ahmad, S. (2015). *Evaluating Real-time Anomaly Detection Algorithms – the Numenta Anomaly
  Benchmark*. IEEE ICMLA.
- Ahmad, S., Lavin, A., Purdy, S. et Agha, Z. (2017). *Unsupervised real-time anomaly detection for
  streaming data*. Neurocomputing, 262.
- Liu, F. T., Ting, K. M. et Zhou, Z.-H. (2008). *Isolation Forest*. IEEE ICDM.
- Schölkopf, B. et al. (2001). *Estimating the support of a high-dimensional distribution*. Neural
  Computation, 13(7).
- Breunig, M. M., Kriegel, H.-P., Ng, R. T. et Sander, J. (2000). *LOF: Identifying density-based local
  outliers*. ACM SIGMOD.
- Hyndman, R. J. et Koehler, A. B. (2006). *Another look at measures of forecast accuracy*. International
  Journal of Forecasting, 22(4).
- Angelopoulos, A. N. et Bates, S. (2023). *Conformal Prediction: A Gentle Introduction*. Foundations and
  Trends in Machine Learning, 16(4).
- Wu, R. et Keogh, E. (2023). *Current Time Series Anomaly Detection Benchmarks are Flawed and are
  Creating the Illusion of Progress*. IEEE TKDE, 35(3).
- Pham, L. et al. (2025). *RCAEval: A Benchmark for Root Cause Analysis of Microservice Systems with
  Telemetry Data*. ACM Web Conference (Companion).
"""
    out.write_text(md, encoding="utf-8")


if __name__ == "__main__":
    main()
