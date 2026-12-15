"""Regroupement des alertes en incidents et classement des causes probables.

Idée clé : quand un service tombe, ses APPELANTS deviennent anormaux aussi.
La vraie cause est souvent « au fond » de la chaîne des dépendances.
PageRank personnalisé sur le graphe appelant -> appelé fait « couler » le score
d'anomalie vers les dépendances anormales : la cause accumule le plus de masse.
"""

from __future__ import annotations

import networkx as nx


def group_services(anomalous: set[str], graph: nx.DiGraph | None, max_hops: int = 2) -> list[set[str]]:
    """Deux services anormaux à ≤ max_hops sauts (sens ignoré) appartiennent au même incident."""
    if not anomalous:
        return []
    links = nx.Graph()
    links.add_nodes_from(anomalous)
    if graph is not None and graph.number_of_edges():
        undirected = graph.to_undirected()
        for a in anomalous:
            if a not in undirected:
                continue
            near = nx.single_source_shortest_path_length(undirected, a, cutoff=max_hops)
            links.add_edges_from((a, b) for b in near if b in anomalous and b != a)
    return [set(c) for c in nx.connected_components(links)]


def rank_causes(
    scores: dict[str, float],
    graph: nx.DiGraph | None = None,
    changes: dict[str, int] | None = None,
    alpha: float = 0.85,
    change_boost: float = 0.5,
) -> list[tuple[str, float, str]]:
    """Classe les services candidats -> [(service, score, pourquoi)], du plus au moins probable.

    scores  : force d'anomalie par service (> 0)
    graph   : dépendances appelant -> appelé (facultatif : sans graphe, on classe par score)
    changes : nombre de changements récents par service (redémarrage, OOM, nouvelle image...)
    """
    changes = changes or {}
    candidates = {s for s, v in scores.items() if v > 0} | {s for s, n in changes.items() if n > 0}
    if not candidates:
        return []
    raw = {s: max(scores.get(s, 0.0), 0.0) + 1e-6 for s in candidates}
    total = sum(raw.values())
    personalization = {s: v / total for s, v in raw.items()}
    sub = graph.subgraph(candidates).copy() if graph is not None else nx.DiGraph()
    sub.add_nodes_from(candidates)
    if sub.number_of_edges():
        # Restreint aux services anormaux : un service sain dont tout le monde dépend
        # (ex. un collecteur) n'absorbe pas toute la masse.
        rank = nx.pagerank(sub, alpha=alpha, personalization=personalization)
    else:
        rank = personalization
    final = {s: rank[s] * (1 + change_boost * min(changes.get(s, 0), 2)) for s in candidates}
    ordered = sorted(final.items(), key=lambda kv: kv[1], reverse=True)
    out = []
    for service, value in ordered:
        why = [f"anomalie={scores.get(service, 0.0):.1f}"]
        callers = [c for c in sub.predecessors(service)] if sub.number_of_edges() else []
        if callers:
            why.append(f"appelé par {len(callers)} service(s) anormal(aux)")
        if changes.get(service):
            why.append(f"{changes[service]} changement(s) récent(s)")
        out.append((service, round(value, 4), ", ".join(why)))
    return out
