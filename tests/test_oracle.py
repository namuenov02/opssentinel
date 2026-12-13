from opssentinel.oracle.forecast import predire


def test_memoire_qui_monte():
    alerte = predire("wordpress", [0, 10, 20], [40, 50, 60], seuil=90)
    assert round(alerte.time_to_saturation_minutes) == 30


def test_memoire_stable():
    assert predire("wordpress", [0, 10, 20], [50, 50, 50], seuil=90) is None


def test_seuil_depasse():
    alerte = predire("wordpress", [0, 10, 20], [80, 88, 95], seuil=90)
    assert alerte.time_to_saturation_minutes == 0
