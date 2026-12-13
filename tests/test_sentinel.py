from opssentinel.sentinel.detector import detecter


def test_pic_detecte():
    incident = detecter("mon-service", [20, 22, 21, 19, 85])
    assert incident.services_affected == ["mon-service"]


def test_valeurs_normales():
    assert detecter("mon-service", [20, 22, 21, 19, 22]) is None
