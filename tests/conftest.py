import pytest
from authhelp import AGENT_TOKEN

from opssentinel.api import auth


@pytest.fixture(autouse=True)
def _isolated_environment(monkeypatch):
    """Tests never write to a real database file, never read a developer's secrets, and hash fast."""
    monkeypatch.delenv("OPSSENTINEL_DB", raising=False)
    for name in ("OPSSENTINEL_ADMIN_PASSWORD", "OPSSENTINEL_ADMIN_USER", "OPSSENTINEL_ACTUATOR_URL",
                 "OPSSENTINEL_ACTUATOR_TOKEN", "ACTUATOR_DRY_RUN", "OPSSENTINEL_COOKIE_SECURE",
                 "OPSSENTINEL_MIN_PASSWORD_LENGTH", "OPSSENTINEL_SESSION_HOURS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPSSENTINEL_AGENT_TOKEN", AGENT_TOKEN)
    monkeypatch.setitem(auth.SCRYPT, "n", 2**10)  # la production garde N = 2^17 (OWASP)
