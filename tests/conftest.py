import pytest


@pytest.fixture(autouse=True)
def _in_memory_database(monkeypatch):
    """Tests never write to a real database file."""
    monkeypatch.delenv("OPSSENTINEL_DB", raising=False)