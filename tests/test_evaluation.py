from opssentinel.evaluation import SCENARIOS, evaluate, render


def test_every_scenario_behaves_as_expected():
    failed = [r.scenario.name for r in evaluate() if not r.passed]
    assert failed == []


def test_no_unexpected_command_is_ever_run():
    assert sum(r.unexpected for r in evaluate()) == 0


def test_scenario_names_are_unique():
    names = [s.name for s in SCENARIOS]
    assert len(names) == len(set(names))


def test_report_contains_summary_and_table():
    text = render(evaluate())
    assert "Scenarios behaving as expected" in text
    assert "| # | Category | Scenario |" in text
    assert "## Where each scenario ended" in text