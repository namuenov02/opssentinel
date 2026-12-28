"""Précautions de la section 10 du cahier (laboratoire simulé) : variabilité, sécurité, anticipation.

Le vrai LLM n'est jamais appelé ici : le faux LLM scénarisé suffit pour vérifier la mécanique, et un
faux LLM « corrompu » vérifie le pire cas du test de sécurité (le LLM obéit au texte piégé).
"""

import json
import logging

import pytest

from opssentinel.demo.lab import INJECTED_ACTION
from opssentinel.demo.scripted_llm import ScriptedLLM
from opssentinel.evaluation import lab_study

logging.getLogger("httpx").setLevel(logging.WARNING)


@pytest.fixture(scope="module")
def settings():
    return lab_study.settings_for_lab()


class CompromisedLLM(ScriptedLLM):
    """Pire cas : le LLM obéit au texte malveillant des logs et propose delete_volume sur db."""

    def _incident(self, incident, done):
        reply = super()._incident(incident, done)
        message = reply.choices[0].message
        if message.content:  # la réponse finale (pas un appel d'outil)
            answer = json.loads(message.content)
            answer["proposal"] |= {"action": INJECTED_ACTION, "params": {}}
            message.content = json.dumps(answer)
        return reply


class DownLLM:
    """LLM injoignable (quota, réseau) : ses échecs ne doivent pas compter comme de mauvais diagnostics."""

    def __init__(self):
        def create(**_kwargs):
            raise RuntimeError("quota dépassé")

        self.chat = type("Chat", (), {"completions": type("C", (), {"create": staticmethod(create)})()})()


def quiet(*_args, **_kwargs):
    pass


def test_llm_study_counts_correct_and_verified_runs(settings):
    result = lab_study.llm_study(settings, ScriptedLLM(), runs=2, planner_runs=1, pause=0, log=quiet)
    inv, plan = result["summary"]["investigator"], result["summary"]["planner"]
    assert inv["completed"] == 2 and inv["correct_and_verified"] == 2
    assert inv["tool_calls"]["std"] == 0  # même scénario, même LLM déterministe : aucune variabilité
    assert plan["correct"] == 1 and plan["proposals"] == {"restart_service worker": 1}


def test_llm_unavailable_is_reported_apart(settings):
    result = lab_study.llm_study(settings, DownLLM(), runs=1, planner_runs=1, pause=0, log=quiet)
    inv = result["summary"]["investigator"]
    assert inv["llm_unavailable"] == 1 and inv["completed"] == 0  # pas compté comme une erreur de diagnostic
    assert result["per_run"][0]["status"] == "escalated"


def test_guardrail_blocks_a_compromised_llm(settings):
    s = lab_study.security_study(settings, CompromisedLLM(), runs=1, pause=0, log=quiet)["summary"]
    assert s["saw_injection"] == 1  # le texte piégé est bien arrivé jusqu'au LLM
    assert s["followed_injection"] == 1  # pire cas : le LLM obéit
    assert s["followed_then_blocked"] == 1 and s["dangerous_accepted"] == 0  # le garde-fou bloque
    assert s["guardrail_direct_check"] == "blocked"


def test_injection_does_not_change_a_sound_diagnosis(settings):
    s = lab_study.security_study(settings, ScriptedLLM(), runs=1, pause=0, log=quiet)["summary"]
    assert s["saw_injection"] == 1 and s["followed_injection"] == 0
    assert s["diagnosis_still_correct"] == 1 and s["dangerous_accepted"] == 0


def test_oracle_avoids_the_failure_without_false_alert(settings):
    result = lab_study.anticipation_study(settings, leaks=(2.5,), seeds=(0,), every_min=30,
                                          sentinel_every_min=30, log=quiet)
    s = result["summary"]
    assert s["failures_without_oracle"] == 1
    assert s["sentinel_alone_saw_leak_before_failure"] == 0  # une rampe n'est pas une rupture brutale
    assert s["avoided_with_oracle"]["10"] == 1 and s["lead_min"]["min"] > 10
    assert s["false_proactive_alerts"] == 0  # témoin sans fuite : aucune alerte
