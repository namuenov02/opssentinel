"""Aides de test : se connecter comme un humain (session + jeton CSRF) ou comme un agent (jeton de service)."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from opssentinel.api.auth import CSRF_HEADER

AGENT_TOKEN = "test-agent-token-0123456789abcdefghijklmnop"
PASSWORD = "correct horse battery staple"


def login(client: TestClient, username: str = "amine", role: str = "admin", password: str = PASSWORD) -> TestClient:
    users = client.app.state.auth.users
    if users.get(username) is None:
        users.create(username, password, role)
    response = client.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    client.headers[CSRF_HEADER] = response.json()["csrf_token"]
    return client


def admin_client(app: FastAPI, username: str = "amine") -> TestClient:
    return login(TestClient(app), username, "admin")


def user_client(app: FastAPI, username: str, role: str) -> TestClient:
    return login(TestClient(app), username, role)


def agent_client(app: FastAPI, token: str = AGENT_TOKEN) -> TestClient:
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {token}"
    return client
