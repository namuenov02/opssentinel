"""Authentification et autorisations : sessions, rôles, jeton des agents, CSRF, limitation des tentatives."""

from pathlib import Path

import pytest
from authhelp import (
    AGENT_TOKEN,
    PASSWORD,
    admin_client,
    agent_client,
    login,
    user_client,
)
from fastapi.testclient import TestClient

from opssentinel.api import create_app
from opssentinel.api.auth import (
    COOKIE,
    CSRF_HEADER,
    AuthConfig,
    UserStore,
    hash_password,
    verify_password,
)
from opssentinel.api.db import Database
from opssentinel.guardrail import Guardrail, load_allowed_actions

CONFIG = Path(__file__).parent.parent / "config" / "allowed_actions.yaml"
PROPOSAL = {"source_type": "incident", "source_id": "inc-1", "action": "restart_service", "target": "api",
            "params": {}, "justification": "test", "evidence_ids": ["ev-1"]}


@pytest.fixture
def app():
    return create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)))


def submit(app) -> str:
    response = agent_client(app).post("/proposals", json=PROPOSAL)
    assert response.status_code == 201
    return response.json()["proposal"]["id"]


# ---------- mots de passe ----------


def test_password_hash_is_salted_and_verifiable():
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)
    assert first != second and PASSWORD not in first and first.startswith("scrypt$")
    assert verify_password(PASSWORD, first) and not verify_password("wrong password!", first)
    assert not verify_password(PASSWORD, "md5$abc") and not verify_password(PASSWORD, "garbage")


def test_session_token_is_never_stored_in_clear():
    db = Database()
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)), db=db)
    client = admin_client(app)
    token = client.cookies.get(COOKIE)
    rows = db.query_all("SELECT token_hash FROM sessions")
    assert token and rows and all(token not in row[0] for row in rows)


# ---------- connexion ----------


def test_login_sets_a_strict_http_only_cookie(app):
    client = TestClient(app)
    app.state.auth.users.create("alice", PASSWORD, "operator")
    response = client.post("/auth/login", json={"username": "Alice", "password": PASSWORD})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    me = client.get("/auth/me").json()
    assert me["username"] == "alice" and me["role"] == "operator" and me["csrf_token"]
    assert "proposal:decide" in me["permissions"] and "users:manage" not in me["permissions"]


def test_wrong_password_and_unknown_user_look_the_same(app):
    app.state.auth.users.create("alice", PASSWORD, "operator")
    client = TestClient(app)
    wrong = client.post("/auth/login", json={"username": "alice", "password": "not the password"})
    unknown = client.post("/auth/login", json={"username": "nobody", "password": "not the password"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_repeated_failures_lock_the_account_for_a_while(app):
    app.state.auth.users.create("alice", PASSWORD, "operator")
    client = TestClient(app)
    for _ in range(5):
        assert client.post("/auth/login", json={"username": "alice", "password": "bad guess 1234"}).status_code == 401
    locked = client.post("/auth/login", json={"username": "alice", "password": PASSWORD})
    assert locked.status_code == 429 and int(locked.headers["retry-after"]) > 0


def test_disabled_account_cannot_log_in(app):
    admin = admin_client(app)
    app.state.auth.users.create("bob", PASSWORD, "viewer")
    bob = TestClient(app)
    login(bob, "bob", "viewer")
    assert admin.patch("/users/bob", json={"disabled": True}).status_code == 200
    assert bob.get("/auth/me").status_code == 401  # sa session est révoquée
    assert TestClient(app).post("/auth/login", json={"username": "bob", "password": PASSWORD}).status_code == 401


def test_logout_ends_the_session(app):
    client = admin_client(app)
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/auth/me").status_code == 401


def test_expired_session_is_refused(app):
    client = admin_client(app)
    db_sessions = app.state.auth.sessions
    db_sessions._db.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    assert client.get("/proposals").status_code == 401


# ---------- autorisations ----------


def test_every_data_route_requires_authentication(app):
    anonymous = TestClient(app)
    for path in ("/proposals", "/audit", "/incidents", "/alerts", "/diagnoses", "/users", "/info"):
        assert anonymous.get(path).status_code == 401, path
    assert anonymous.post("/proposals", json=PROPOSAL).status_code == 401
    assert anonymous.get("/health").status_code == 200  # la sonde de santé reste publique


def test_changes_with_a_cookie_need_the_csrf_token(app):
    pid = submit(app)
    client = admin_client(app)
    token = client.headers.pop(CSRF_HEADER)
    assert client.post(f"/proposals/{pid}/approve").status_code == 403
    assert client.post(f"/proposals/{pid}/approve", headers={CSRF_HEADER: "forged"}).status_code == 403
    assert client.post(f"/proposals/{pid}/approve", headers={CSRF_HEADER: token}).status_code == 200


def test_viewer_reads_but_cannot_decide_or_execute(app):
    pid = submit(app)
    viewer = user_client(app, "vera", "viewer")
    assert viewer.get("/proposals").status_code == 200
    assert viewer.post(f"/proposals/{pid}/approve").status_code == 403
    assert viewer.post(f"/proposals/{pid}/reject", json={"reason": "no"}).status_code == 403
    assert viewer.post(f"/proposals/{pid}/execute").status_code == 403


def test_operator_decides_but_cannot_manage_accounts(app):
    pid = submit(app)
    operator = user_client(app, "omar", "operator")
    approved = operator.post(f"/proposals/{pid}/approve")
    assert approved.status_code == 200 and approved.json()["decided_by"] == "omar"
    assert operator.post(f"/proposals/{pid}/execute").json()["result"]["approved_by"] == "omar"
    assert operator.get("/users").status_code == 403
    assert operator.post("/users", json={"username": "eve", "role": "admin", "password": PASSWORD}).status_code == 403


def test_agent_publishes_but_can_never_approve_its_own_proposal(app):
    agent = agent_client(app)
    incident = agent.post("/incidents", json={"services_affected": ["api"],
                                              "probable_causes": [{"service": "db", "score": 0.9, "reason": "x"}]})
    assert incident.status_code == 201
    pid = submit(app)
    assert agent.post(f"/proposals/{pid}/approve").status_code == 403
    assert agent.post(f"/proposals/{pid}/execute").status_code == 403
    assert agent.get("/proposals").status_code == 403  # moindre privilège : il publie, il ne relit pas
    assert agent.get("/audit").status_code == 403


def test_bad_bearer_token_is_never_rescued_by_a_cookie(app):
    client = admin_client(app)
    assert client.get("/proposals").status_code == 200
    assert client.get("/proposals", headers={"Authorization": "Bearer " + "x" * 40}).status_code == 401
    assert agent_client(app, token="y" * 40).post("/proposals", json=PROPOSAL).status_code == 401


def test_agent_token_must_be_long_enough():
    with pytest.raises(ValueError):
        AuthConfig(agent_token="short")


def test_without_agent_token_configured_agents_are_refused(monkeypatch):
    monkeypatch.delenv("OPSSENTINEL_AGENT_TOKEN", raising=False)
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)))
    assert agent_client(app, token=AGENT_TOKEN).post("/proposals", json=PROPOSAL).status_code == 401


# ---------- comptes ----------


def test_admin_creates_and_updates_accounts(app):
    admin = admin_client(app)
    created = admin.post("/users", json={"username": "Nadia", "role": "viewer", "password": PASSWORD})
    assert created.status_code == 201 and created.json()["username"] == "nadia"
    assert "password" not in created.text and "scrypt" not in created.text
    assert admin.post("/users", json={"username": "nadia", "role": "viewer", "password": PASSWORD}).status_code == 422
    assert admin.post("/users", json={"username": "x", "role": "viewer", "password": "short"}).status_code == 422
    assert admin.patch("/users/nadia", json={"role": "operator"}).json()["role"] == "operator"
    assert admin.patch("/users/ghost", json={"role": "viewer"}).status_code == 404


def test_admin_cannot_lock_everyone_out(app):
    admin = admin_client(app)
    assert admin.patch("/users/amine", json={"disabled": True}).status_code == 409
    assert admin.patch("/users/amine", json={"role": "viewer"}).status_code == 409


def test_password_change_revokes_other_sessions(app):
    first = admin_client(app)
    second = TestClient(app)
    login(second, "amine", "admin")
    bad = first.post("/auth/password", json={"current_password": "wrong", "new_password": "another long password"})
    assert bad.status_code == 403
    ok = first.post("/auth/password", json={"current_password": PASSWORD, "new_password": "another long password"})
    assert ok.status_code == 204
    assert first.get("/auth/me").status_code == 200 and second.get("/auth/me").status_code == 401
    fresh = TestClient(app).post("/auth/login", json={"username": "amine", "password": "another long password"})
    assert fresh.status_code == 200


def test_first_admin_comes_from_the_environment_only_once():
    db = Database()
    config = AuthConfig(admin_username="root", admin_password=PASSWORD)
    create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)), db=db, auth_config=config)
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)), db=db,
                     auth_config=AuthConfig(admin_username="other", admin_password=PASSWORD))
    assert [u.username for u in app.state.auth.users.list()] == ["root"]


def test_admin_is_created_even_if_other_accounts_came_first():
    db = Database()
    UserStore(db).create("operateur", PASSWORD, "operator")  # opssentinel-admin create-user avant le 1er démarrage
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)), db=db,
                     auth_config=AuthConfig(admin_username="root", admin_password=PASSWORD))
    roles = {u.username: u.role for u in app.state.auth.users.list()}
    assert roles == {"operateur": "operator", "root": "admin"}


def test_bootstrap_never_promotes_an_existing_account():
    db = Database()
    UserStore(db).create("root", PASSWORD, "viewer")
    app = create_app(guardrail=Guardrail(load_allowed_actions(CONFIG)), db=db,
                     auth_config=AuthConfig(admin_username="root", admin_password="another long password"))
    assert [(u.username, u.role) for u in app.state.auth.users.list()] == [("root", "viewer")]


def test_security_events_are_audited_with_the_real_identity(app):
    TestClient(app).post("/auth/login", json={"username": "ghost", "password": "nope nope nope"})
    admin = admin_client(app)
    pid = submit(app)
    admin.post(f"/proposals/{pid}/approve")
    events = {(e["event"], e["actor"]) for e in admin.get("/audit").json()}
    assert {("login_failed", "ghost"), ("login", "amine"), ("submitted", "agent"), ("approved", "amine")} <= events


# ---------- interface ----------


def test_ui_requires_a_session_and_pages_carry_a_strict_csp(app):
    anonymous = TestClient(app)
    redirect = anonymous.get("/ui", follow_redirects=False)
    assert redirect.status_code in (302, 307) and redirect.headers["location"] == "/login"
    page = anonymous.get("/login")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    client = admin_client(app)
    assert client.get("/ui").status_code == 200
    assert client.get("/login", follow_redirects=False).headers["location"] == "/ui"
