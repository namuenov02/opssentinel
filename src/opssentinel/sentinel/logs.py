"""Structuration des logs avec Drain3 (gabarits) et signaux tirés des logs.

Drain3 transforme « timeout after 1203ms on 10.0.0.7 » et « timeout after 98ms on
10.0.0.9 » en UN gabarit « timeout after <DUR> on <IP> ». On passe ainsi de
milliers de lignes à quelques gabarits : lisible par un humain, et assez court
pour un LLM à budget de tokens limité.
"""

from __future__ import annotations

import re
from collections import Counter

from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

_MASKS = [
    (r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "ID"),
    (r"\b[0-9a-fA-F]{16,}\b", "HEX"),
    (r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "IP"),
    (r"\b\d+(?:\.\d+)?(?:ms|us|µs|s)\b", "DUR"),
    (r"\b\d{4,}\b|\b\d+\.\d+\b", "NUM"),  # les codes à 3 chiffres (200, 500) restent visibles
]


def _config() -> TemplateMinerConfig:
    cfg = TemplateMinerConfig()
    cfg.profiling_enabled = False
    cfg.drain_sim_th = 0.5
    cfg.masking_instructions = [MaskingInstruction(p, name) for p, name in _MASKS]
    return cfg


class LogTemplates:
    def __init__(self) -> None:
        self.miner = TemplateMiner(config=_config())

    def add(self, line: str) -> int:
        return self.miner.add_log_message(line.strip()[:2000])["cluster_id"]

    def template(self, cluster_id: int) -> str:
        cluster = next(c for c in self.miner.drain.clusters if c.cluster_id == cluster_id)
        return cluster.get_template()


def summarize(lines: list[str], top: int = 5, sample_chars: int = 160) -> list[dict]:
    """Les `top` gabarits les plus fréquents, avec un exemple tronqué."""
    miner = LogTemplates()
    ids = [miner.add(line) for line in lines]
    samples: dict[int, str] = {}
    for cid, line in zip(ids, lines, strict=True):
        samples.setdefault(cid, line[:sample_chars])
    return [
        {"template": miner.template(cid)[:200], "count": n, "sample": samples[cid]}
        for cid, n in Counter(ids).most_common(top)
    ]


def count_errors(lines: list[str], error_regex: str) -> int:
    pattern = re.compile(error_regex)
    return sum(1 for line in lines if pattern.search(line))


def new_patterns(baseline: list[str], recent: list[str]) -> int:
    """Nombre de lignes récentes dont le gabarit n'existait pas pendant la période normale."""
    miner = LogTemplates()
    known = {miner.add(line) for line in baseline}
    return sum(1 for line in recent if miner.add(line) not in known)
