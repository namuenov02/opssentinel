"""Terrain 1 (RCAEval) : données figées et vérifiées, protocole RCAEval, méthodes comparées.

Aucun téléchargement ici : des données synthétiques suffisent à vérifier la mécanique.
"""

import hashlib

import httpx
import numpy as np
import pandas as pd
import pytest
from sklearn.preprocessing import RobustScaler

from opssentinel.evaluation import rca_study, rcaeval


def test_dataset_is_pinned_and_complete():
    assert len(rcaeval.REVISION) == 40
    assert len(rcaeval.CASES) == 735  # 375 (RE1) + 270 (RE2) + 90 (RE3)
    per_suite = {s: sum(rcaeval.suite_of(c) == s for c in rcaeval.CASES) for s in rcaeval.SUITES}
    assert per_suite == {"RE1": 375, "RE2": 270, "RE3": 90}
    assert len(rcaeval.MANIFEST) == 1 + 2 * 735  # l'index + métriques et instant d'injection de chaque panne
    assert all(len(h) == 64 for h in rcaeval.MANIFEST.values())


def _client(files: dict[str, bytes]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        rel = request.url.path.split(f"/resolve/{rcaeval.REVISION}/", 1)[1]
        return httpx.Response(200, content=files[rel])

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_verifies_checksums_and_skips_intact_files(tmp_path, monkeypatch):
    files = {"cases.parquet": b"index", "re9xx_api_cpu_1/inject_time.txt": b"1700000000"}
    monkeypatch.setattr(rcaeval, "MANIFEST", {k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
    assert rcaeval.download(tmp_path, suites=("RE9",), client=_client(files), workers=1) == 2
    assert rcaeval.download(tmp_path, suites=("RE9",), client=_client(files), workers=1) == 0  # déjà là, intact
    altered = files | {"cases.parquet": b"autre chose"}
    (tmp_path / "cases.parquet").unlink()
    with pytest.raises(ValueError, match="empreinte inattendue"):
        rcaeval.download(tmp_path, suites=("RE9",), client=_client(altered), workers=1)


def synthetic_case(culprit: str = "orders", jump: float = 10.0, seed: int = 0) -> tuple[pd.DataFrame, int]:
    """20 minutes à 1 point par seconde, panne injectée au milieu sur le CPU de `culprit`."""
    rng = np.random.default_rng(seed)
    t = np.arange(1_700_000_000, 1_700_000_000 + 1200)
    inject = int(t[600])
    data = {"time": t}
    for service in ("frontend", "orders", "carts", "payment"):
        cpu = 0.5 + 0.05 * rng.standard_normal(t.size)
        if service == culprit:
            cpu[600:] += jump * 0.05
        data[f"{service}_cpu"] = cpu
        data[f"{service}_mem"] = 2e8 + 1e6 * rng.standard_normal(t.size)
        data[f"{service}_latency-90"] = 0.02 + 0.002 * rng.standard_normal(t.size)
        data[f"{service}_latency-50"] = 0.01 + 0.001 * rng.standard_normal(t.size)
    return pd.DataFrame(data), inject


def test_prepare_follows_the_rcaeval_protocol():
    data, inject = synthetic_case()
    data["carts-db_cpu"] = 0.3 + 0.01 * np.random.default_rng(1).standard_normal(len(data))
    data["payment_error"] = 0.0  # constante : écartée
    data["time.1"] = data["time"]
    normal, anomal = rca_study.prepare(data, inject, "RE1-SS", points=300)
    assert len(normal) == 300 and len(anomal) == 300  # fenêtres de part et d'autre de l'injection
    assert "orders_latency" in normal and not any(c.endswith(("latency-50", "latency-90")) for c in normal)
    assert "payment_error" not in normal and "time.1" not in normal and "time" not in normal
    assert normal["orders_mem"].mean() == pytest.approx(200, rel=0.05)  # mémoire convertie en Mo
    assert rca_study.to_service("carts-db_cpu") == "carts"  # la base est rattachée à son service


def test_every_method_finds_an_obvious_root_cause():
    data, inject = synthetic_case(culprit="orders", jump=12)
    normal, anomal = rca_study.prepare(data, inject, "RE1-OB")
    for method, order in rca_study.rankings(normal, anomal).items():
        assert order[0] == "orders", method


def test_vectorised_baro_matches_the_reference_loop():
    data, inject = synthetic_case(culprit="carts", jump=3, seed=4)
    normal, anomal = rca_study.prepare(data, inject, "RE1-OB")
    reference = []  # code de RCAEval (baro.py) : une normalisation par métrique, score = écart maximal
    for col in normal.columns:
        scaler = RobustScaler().fit(normal[col].to_numpy().reshape(-1, 1))
        reference.append((col, max(scaler.transform(anomal[col].to_numpy().reshape(-1, 1))[:, 0])))
    reference = sorted(reference, key=lambda kv: kv[1], reverse=True)
    expected = list(dict.fromkeys(rca_study.to_service(c) for c, _ in reference))
    assert rca_study.rank_scaler(normal, anomal, robust=True) == expected


def test_scores_ac_at_k_and_chance_level():
    frame = pd.DataFrame({"n_services": [4, 4, 4, 4], **{m: [1, 2, 4, 0] for m in rca_study.METHODS}})
    s = rca_study.scores(frame)["baro"]
    assert s["ac1"] == 0.25 and s["ac3"] == 0.5
    assert s["avg5"] == pytest.approx((0.25 + 0.5 + 0.5 + 0.75 + 0.75) / 5)
    chance = rca_study.scores(frame)["chance"]
    assert chance["ac1"] == 0.25 and chance["avg5"] == pytest.approx((0.25 + 0.5 + 0.75 + 1 + 1) / 5)


def test_published_reference_is_recorded():
    assert rca_study.PUBLISHED_RE2_TT["BARO (métriques)"] == (0.67, 0.82, 0.80)
    assert set(rca_study.PUBLISHED_BARO_RE2_TT_AVG5) == {"cpu", "mem", "disk", "socket", "delay", "loss"}
