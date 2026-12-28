"""La commande opssentinel-admin : .env, comptes, remise à zéro des données de démonstration."""

import io

import pytest

from opssentinel import admin
from opssentinel.api.auth import UserStore
from opssentinel.api.db import Database

PASSWORD = "a long admin password"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.example").write_text("GROQ_API_KEY=\nOPSSENTINEL_AGENT_TOKEN=\n# commentaire\n")
    monkeypatch.setenv("OPSSENTINEL_DB", str(tmp_path / "ops.db"))
    return tmp_path


def run(monkeypatch, *argv: str, stdin: str = "") -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    admin.main(list(argv))


def test_init_creates_env_with_tokens_and_never_overwrites(workdir, monkeypatch):
    run(monkeypatch, "init", "--password-stdin", stdin=PASSWORD + "\n")
    env = admin.read_env(workdir / ".env")
    assert len(env["OPSSENTINEL_AGENT_TOKEN"]) >= 32 and len(env["OPSSENTINEL_ACTUATOR_TOKEN"]) >= 32
    assert env["OPSSENTINEL_ADMIN_PASSWORD"] == PASSWORD and env["OPSSENTINEL_DB"] == "data/opssentinel.db"
    assert "# commentaire" in (workdir / ".env").read_text()
    run(monkeypatch, "init", "--password-stdin", stdin="ignored\n")
    assert admin.read_env(workdir / ".env") == env  # rien n'est régénéré


def test_init_refuses_a_weak_admin_password(workdir, monkeypatch):
    with pytest.raises(ValueError):
        run(monkeypatch, "init", "--password-stdin", stdin="short\n")


def test_accounts_from_the_command_line(workdir, monkeypatch, capsys):
    run(monkeypatch, "create-user", "Alice", "--role", "operator", "--password-stdin", stdin=PASSWORD + "\n")
    run(monkeypatch, "list-users")
    assert "alice" in capsys.readouterr().out
    run(monkeypatch, "set-password", "alice", "--password-stdin", stdin="another long password\n")
    store = UserStore(Database(str(workdir / "ops.db")))
    assert store.authenticate("alice", "another long password") is not None


def test_reset_demo_data_keeps_accounts(workdir, monkeypatch):
    run(monkeypatch, "create-user", "alice", "--role", "viewer", "--password-stdin", stdin=PASSWORD + "\n")
    db = Database(str(workdir / "ops.db"))
    db.execute("INSERT INTO documents (kind, id, data) VALUES ('incident', 'i1', '{}')")
    with pytest.raises(SystemExit):
        run(monkeypatch, "reset-demo-data")
    run(monkeypatch, "reset-demo-data", "--yes")
    assert db.query_one("SELECT COUNT(*) FROM documents")[0] == 0
    assert UserStore(db).get("alice") is not None


def test_account_commands_need_a_database_file(workdir, monkeypatch):
    monkeypatch.delenv("OPSSENTINEL_DB")
    with pytest.raises(SystemExit):
        run(monkeypatch, "list-users")
