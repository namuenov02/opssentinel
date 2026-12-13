from statistics import mean, stdev

from opssentinel.contracts import Incident, ProbableCause


def detecter(service, valeurs, limite=3):
    """Renvoie un incident si la derniere valeur est anormale, sinon None."""
    historique, actuelle = valeurs[:-1], valeurs[-1]
    ecart = (actuelle - mean(historique)) / max(stdev(historique), 1)
    if ecart <= limite:
        return None
    cause = ProbableCause(
        service=service,
        score=min(ecart / 10, 1),
        reason=f"valeur anormale : {actuelle} (moyenne {mean(historique):.0f})",
    )
    return Incident(services_affected=[service], probable_causes=[cause])


if __name__ == "__main__":
    # Donnees inventees : processeur en %, avec un pic a la fin
    print(detecter("mon-service", [20, 22, 21, 19, 23, 20, 85]))
