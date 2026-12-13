from statistics import linear_regression

from opssentinel.contracts import RiskAlert


def predire(service, minutes, valeurs, seuil):
    """Renvoie une alerte si la memoire monte vers le seuil, sinon None."""
    pente, _ = linear_regression(minutes, valeurs)
    if pente <= 0:
        return None
    actuelle = valeurs[-1]
    restant = max((seuil - actuelle) / pente, 0)
    return RiskAlert(
        service=service,
        resource="memory",
        current_value=actuelle,
        threshold=seuil,
        time_to_saturation_minutes=restant,
    )


if __name__ == "__main__":
    # Donnees inventees : memoire en % toutes les 10 minutes
    minutes = [0, 10, 20, 30, 40, 50]
    memoire = [40, 45, 49, 55, 60, 65]
    print(predire("mon-service", minutes, memoire, seuil=90))
