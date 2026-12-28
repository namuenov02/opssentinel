"""Authentification et autorisations de l'API : des comptes pour les humains, un jeton pour les agents.

Choix d'ingénierie (et pourquoi pas Django ou Flask) :
- FastAPI sert déjà l'API, les contrats Pydantic et l'interface. L'authentification y est ajoutée avec ses
  propres dépendances, sans second framework ni nouvelle bibliothèque : moins de code, moins de surface
  d'attaque, aucune dépendance de plus à surveiller.
- Mots de passe hachés avec scrypt (bibliothèque standard, recommandé par l'OWASP), sel aléatoire, paramètres
  rangés avec le hachage pour pouvoir les durcir plus tard.
- Sessions côté serveur, dans SQLite : le cookie ne contient qu'un jeton aléatoire (HttpOnly, SameSite=Strict)
  et la base n'en garde que l'empreinte SHA-256. Déconnexion et révocation sont immédiates.
- Toute requête qui modifie quelque chose avec un cookie doit porter le jeton anti-CSRF de la session.
- Les agents (Sentinel, Oracle, Investigator, Planner) s'authentifient par un jeton de service
  (Authorization: Bearer) et n'ont PAS le droit de décider : un agent ne peut jamais approuver sa propre
  proposition. La validation humaine du cahier des charges est garantie par le contrôle d'accès, pas par
  une convention.
"""

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .db import Database

Role = Literal["admin", "operator", "viewer"]
ROLES: tuple[str, ...] = ("admin", "operator", "viewer")
AGENT = "agent"

# Qui peut faire quoi. Un administrateur peut tout faire ; un agent ne fait que publier ce qu'il produit.
PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset({"read", "audit", "observe:write", "proposal:submit", "proposal:decide",
                        "proposal:execute", "users:manage"}),
    "operator": frozenset({"read", "audit", "proposal:decide", "proposal:execute"}),
    "viewer": frozenset({"read", "audit"}),
    AGENT: frozenset({"observe:write", "proposal:submit"}),
}

COOKIE = "opssentinel_session"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}\Z")
MAX_PASSWORD_LENGTH = 256
MIN_TOKEN_LENGTH = 32
log = logging.getLogger("opssentinel.auth")

# OWASP (Password Storage Cheat Sheet) : scrypt avec N = 2^17, r = 8, p = 1, soit ~128 Mio et ~0,3 s par
# hachage. Les tests baissent N pour aller vite : les paramètres sont relus dans chaque hachage stocké.
SCRYPT = {"n": 2**17, "r": 8, "p": 1}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, length: int = 32) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=128 * r * n + 4 * 1024 * 1024, dklen=length)


def hash_password(password: str) -> str:
    n, r, p = SCRYPT["n"], SCRYPT["r"], SCRYPT["p"]
    salt = secrets.token_bytes(16)
    return f"scrypt${n}${r}${p}${_b64(salt)}${_b64(_scrypt(password, salt, n, r, p))}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = encoded.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        computed = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p), len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(computed, expected)


@lru_cache(maxsize=4)
def _dummy_hash(n: int) -> str:
    return hash_password(secrets.token_urlsafe(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


# ---------- configuration ----------


@dataclass(frozen=True)
class AuthConfig:
    agent_token: str | None = None
    cookie_secure: bool = False
    session_hours: float = 8.0
    min_password_length: int = 12
    admin_username: str = "admin"
    admin_password: str | None = None

    def __post_init__(self) -> None:
        if self.agent_token is not None and len(self.agent_token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"OPSSENTINEL_AGENT_TOKEN doit faire au moins {MIN_TOKEN_LENGTH} caractères "
                             "(générer : uv run opssentinel-admin token)")

    @classmethod
    def from_env(cls) -> "AuthConfig":
        env = os.environ.get
        return cls(agent_token=env("OPSSENTINEL_AGENT_TOKEN") or None,
                   cookie_secure=env("OPSSENTINEL_COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"},
                   session_hours=float(env("OPSSENTINEL_SESSION_HOURS") or 8),
                   min_password_length=int(env("OPSSENTINEL_MIN_PASSWORD_LENGTH") or 12),
                   admin_username=(env("OPSSENTINEL_ADMIN_USER") or "admin").strip().lower(),
                   admin_password=env("OPSSENTINEL_ADMIN_PASSWORD") or None)


# ---------- comptes ----------


class User(BaseModel):
    """Ce que l'API montre d'un compte : jamais le hachage du mot de passe."""

    username: str
    role: Role
    disabled: bool = False
    created_at: datetime
    last_login: datetime | None = None


class UserStore:
    def __init__(self, db: Database, min_password_length: int = 12) -> None:
        self._db = db
        self.min_password_length = min_password_length

    def _row(self, row: tuple) -> User:
        username, role, disabled, created_at, last_login = row
        return User(username=username, role=role, disabled=bool(disabled),
                    created_at=datetime.fromisoformat(created_at),
                    last_login=datetime.fromisoformat(last_login) if last_login else None)

    def check_password(self, password: str) -> None:
        if len(password) < self.min_password_length:
            raise ValueError(f"le mot de passe doit faire au moins {self.min_password_length} caractères")
        if len(password) > MAX_PASSWORD_LENGTH:
            raise ValueError(f"le mot de passe ne doit pas dépasser {MAX_PASSWORD_LENGTH} caractères")

    def count(self, role: str | None = None, active_only: bool = False) -> int:
        sql, params = "SELECT COUNT(*) FROM users WHERE 1 = 1", []
        if role:
            sql, params = sql + " AND role = ?", [role]
        if active_only:
            sql += " AND disabled = 0"
        row = self._db.query_one(sql, tuple(params))
        return int(row[0]) if row else 0

    def create(self, username: str, password: str, role: str) -> User:
        username = username.strip().lower()
        if not USERNAME.match(username):
            raise ValueError("identifiant invalide : 3 à 32 caractères, minuscules, chiffres, « . », « _ » ou « - »")
        if role not in ROLES:
            raise ValueError(f"rôle inconnu : {role}")
        self.check_password(password)
        if self.get(username) is not None:
            raise ValueError(f"l'utilisateur {username} existe déjà")
        self._db.execute("INSERT INTO users (username, password_hash, role, disabled, created_at) "
                         "VALUES (?, ?, ?, 0, ?)", (username, hash_password(password), role, _now().isoformat()))
        return self.get(username)  # type: ignore[return-value]

    def get(self, username: str) -> User | None:
        row = self._db.query_one("SELECT username, role, disabled, created_at, last_login FROM users "
                                 "WHERE username = ?", (username.strip().lower(),))
        return self._row(row) if row else None

    def list(self) -> list[User]:
        rows = self._db.query_all("SELECT username, role, disabled, created_at, last_login FROM users "
                                  "ORDER BY username")
        return [self._row(r) for r in rows]

    def authenticate(self, username: str, password: str) -> User | None:
        """Vérifie les identifiants. Même coût de calcul si le compte n'existe pas (pas d'énumération)."""
        row = self._db.query_one("SELECT password_hash FROM users WHERE username = ?",
                                 (username.strip().lower(),))
        if row is None or len(password) > MAX_PASSWORD_LENGTH:
            verify_password(password[:MAX_PASSWORD_LENGTH], _dummy_hash(SCRYPT["n"]))
            return None
        if not verify_password(password, row[0]):
            return None
        user = self.get(username)
        return user if user and not user.disabled else None

    def set_password(self, username: str, password: str) -> None:
        self.check_password(password)
        self._db.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                         (hash_password(password), username))

    def update(self, username: str, role: str | None = None, disabled: bool | None = None) -> User:
        if role is not None:
            if role not in ROLES:
                raise ValueError(f"rôle inconnu : {role}")
            self._db.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
        if disabled is not None:
            self._db.execute("UPDATE users SET disabled = ? WHERE username = ?", (int(disabled), username))
        return self.get(username)  # type: ignore[return-value]

    def touch_login(self, username: str) -> None:
        self._db.execute("UPDATE users SET last_login = ? WHERE username = ?", (_now().isoformat(), username))


# ---------- sessions ----------


@dataclass(frozen=True)
class Session:
    username: str
    csrf_token: str
    expires_at: datetime


class SessionStore:
    def __init__(self, db: Database, lifetime: timedelta) -> None:
        self._db = db
        self.lifetime = lifetime

    def create(self, username: str) -> tuple[str, Session]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = _now()
        session = Session(username=username, csrf_token=csrf, expires_at=now + self.lifetime)
        self._db.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))
        self._db.execute("INSERT INTO sessions (token_hash, username, csrf_token, created_at, expires_at) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (_token_hash(token), username, csrf, now.isoformat(), session.expires_at.isoformat()))
        return token, session

    def get(self, token: str) -> Session | None:
        row = self._db.query_one("SELECT username, csrf_token, expires_at FROM sessions WHERE token_hash = ?",
                                 (_token_hash(token),))
        if row is None:
            return None
        session = Session(username=row[0], csrf_token=row[1], expires_at=datetime.fromisoformat(row[2]))
        if session.expires_at <= _now():
            self.delete(token)
            return None
        return session

    def delete(self, token: str) -> None:
        self._db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    def delete_for_user(self, username: str, keep: str | None = None) -> None:
        if keep is None:
            self._db.execute("DELETE FROM sessions WHERE username = ?", (username,))
        else:
            self._db.execute("DELETE FROM sessions WHERE username = ? AND token_hash != ?",
                             (username, _token_hash(keep)))


class LoginLimiter:
    """5 échecs en 15 minutes pour un même compte depuis une même adresse : 15 minutes de blocage."""

    def __init__(self, max_failures: int = 5, window_seconds: float = 900.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_failures, self.window, self.clock = max_failures, window_seconds, clock
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str) -> deque[float]:
        q, now = self._failures[key], self.clock()
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def retry_after(self, key: str) -> int:
        with self._lock:
            q = self._prune(key)
            if len(q) < self.max_failures:
                return 0
            return max(1, int(self.window - (self.clock() - q[0])))

    def failure(self, key: str) -> None:
        with self._lock:
            self._prune(key).append(self.clock())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


# ---------- qui fait la requête ----------


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    kind: Literal["user", "service"]
    session_token: str | None = None
    csrf_token: str | None = None

    def can(self, permission: str) -> bool:
        return permission in PERMISSIONS.get(self.role, frozenset())


AuditLog = Callable[..., None]  # (event, actor=..., detail=...)


class Auth:
    """Tout l'état d'authentification d'une instance de l'API."""

    def __init__(self, db: Database, config: AuthConfig, audit: AuditLog | None = None) -> None:
        self.config = config
        self.users = UserStore(db, config.min_password_length)
        self.sessions = SessionStore(db, timedelta(hours=config.session_hours))
        self.limiter = LoginLimiter()
        self.audit: AuditLog = audit or (lambda *args, **kwargs: None)

    def bootstrap_admin(self) -> User | None:
        """Crée l'administrateur décrit dans l'environnement s'il n'existe encore AUCUN administrateur.

        Les comptes créés avant le premier démarrage (opssentinel-admin create-user) n'empêchent donc pas la
        création de l'admin ; un compte existant n'est jamais écrasé ni promu.
        """
        if not self.config.admin_password or self.users.count("admin"):
            return None
        if self.users.get(self.config.admin_username) is not None:
            log.warning("OPSSENTINEL_ADMIN_USER '%s' already exists with another role: no administrator created. "
                        "Run `uv run opssentinel-admin create-user <name> --role admin`.", self.config.admin_username)
            return None
        user = self.users.create(self.config.admin_username, self.config.admin_password, "admin")
        self.audit("user_created", actor="system", detail=f"{user.username} (admin, bootstrap)")
        return user

    def session_principal(self, request: Request) -> Principal | None:
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        session = self.sessions.get(token)
        if session is None:
            return None
        user = self.users.get(session.username)
        if user is None or user.disabled:
            self.sessions.delete(token)
            return None
        return Principal(name=user.username, role=user.role, kind="user",
                         session_token=token, csrf_token=session.csrf_token)

    def principal(self, request: Request) -> Principal:
        header = request.headers.get("authorization")
        if header is not None:  # un en-tête présent mais faux ne se rattrape jamais par le cookie
            scheme, _, token = header.partition(" ")
            expected = self.config.agent_token
            if (scheme.lower() == "bearer" and token and expected
                    and hmac.compare_digest(token.encode(), expected.encode())):
                return Principal(name=AGENT, role=AGENT, kind="service")
            raise HTTPException(status_code=401, detail="invalid token",
                                headers={"WWW-Authenticate": "Bearer"})
        principal = self.session_principal(request)
        if principal is None:
            raise HTTPException(status_code=401, detail="authentication required")
        if request.method not in SAFE_METHODS:
            sent = request.headers.get(CSRF_HEADER, "")
            if not hmac.compare_digest(sent.encode(), (principal.csrf_token or "").encode()):
                raise HTTPException(status_code=403, detail="missing or invalid CSRF token")
        return principal

    def require(self, permission: str) -> Callable[[Request], Principal]:
        def dependency(request: Request) -> Principal:
            principal = self.principal(request)
            if not principal.can(permission):
                raise HTTPException(status_code=403, detail=f"permission '{permission}' required")
            return principal

        return dependency


# ---------- routes ----------


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    role: Role
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role | None = None
    disabled: bool | None = None
    password: str | None = Field(default=None, min_length=1, max_length=MAX_PASSWORD_LENGTH)


class Me(BaseModel):
    username: str
    role: str
    kind: str
    permissions: list[str]
    csrf_token: str | None = None


def _me(principal: Principal) -> Me:
    return Me(username=principal.name, role=principal.role, kind=principal.kind,
              permissions=sorted(PERMISSIONS.get(principal.role, frozenset())), csrf_token=principal.csrf_token)


def create_auth_router(auth: Auth) -> APIRouter:
    router = APIRouter()

    def user_only(request: Request) -> Principal:
        principal = auth.principal(request)
        if principal.kind != "user":
            raise HTTPException(status_code=403, detail="a user session is required")
        return principal

    UserOnly = Annotated[Principal, Depends(user_only)]
    Manager = Annotated[Principal, Depends(auth.require("users:manage"))]

    @router.post("/auth/login", response_model=Me, tags=["auth"])
    def login(body: LoginRequest, request: Request, response: Response) -> Me:
        username = body.username.strip().lower()
        key = f"{username}|{request.client.host if request.client else '-'}"
        wait = auth.limiter.retry_after(key)
        if wait:
            auth.audit("login_blocked", actor=username[:64], detail="too many failed attempts")
            raise HTTPException(status_code=429, detail="too many failed attempts, try again later",
                                headers={"Retry-After": str(wait)})
        user = auth.users.authenticate(username, body.password)
        if user is None:
            auth.limiter.failure(key)
            auth.audit("login_failed", actor=username[:64], detail="invalid username or password")
            raise HTTPException(status_code=401, detail="invalid username or password")
        auth.limiter.reset(key)
        token, session = auth.sessions.create(user.username)
        auth.users.touch_login(user.username)
        response.set_cookie(COOKIE, token, max_age=int(auth.sessions.lifetime.total_seconds()), httponly=True,
                            samesite="strict", secure=auth.config.cookie_secure, path="/")
        auth.audit("login", actor=user.username)
        return Me(username=user.username, role=user.role, kind="user",
                  permissions=sorted(PERMISSIONS[user.role]), csrf_token=session.csrf_token)

    @router.post("/auth/logout", status_code=204, tags=["auth"])
    def logout(response: Response, principal: UserOnly) -> Response:
        if principal.session_token:
            auth.sessions.delete(principal.session_token)
        auth.audit("logout", actor=principal.name)
        response.delete_cookie(COOKIE, path="/", samesite="strict", secure=auth.config.cookie_secure,
                               httponly=True)
        response.status_code = 204
        return response

    @router.get("/auth/me", response_model=Me, tags=["auth"])
    def me(request: Request) -> Me:
        return _me(auth.principal(request))

    @router.post("/auth/password", status_code=204, tags=["auth"])
    def change_password(body: PasswordChange, principal: UserOnly) -> Response:
        if auth.users.authenticate(principal.name, body.current_password) is None:
            raise HTTPException(status_code=403, detail="current password is incorrect")
        try:
            auth.users.set_password(principal.name, body.new_password)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        auth.sessions.delete_for_user(principal.name, keep=principal.session_token)
        auth.audit("password_changed", actor=principal.name)
        return Response(status_code=204)

    @router.get("/users", response_model=list[User], tags=["users"])
    def list_users(principal: Manager) -> list[User]:
        return auth.users.list()

    @router.post("/users", response_model=User, status_code=201, tags=["users"])
    def create_user(body: NewUser, principal: Manager) -> User:
        try:
            user = auth.users.create(body.username, body.password, body.role)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        auth.audit("user_created", actor=principal.name, detail=f"{user.username} ({user.role})")
        return user

    @router.patch("/users/{username}", response_model=User, tags=["users"])
    def update_user(username: str, body: UserUpdate, principal: Manager) -> User:
        user = auth.users.get(username)
        if user is None:
            raise HTTPException(status_code=404, detail="user not found")
        losing_admin = user.role == "admin" and (body.role not in (None, "admin") or body.disabled)
        if losing_admin and user.username == principal.name:
            raise HTTPException(status_code=409, detail="you cannot remove your own administrator access")
        if losing_admin and auth.users.count("admin", active_only=True) <= 1:
            raise HTTPException(status_code=409, detail="at least one active administrator is required")
        try:
            if body.password is not None:
                auth.users.set_password(user.username, body.password)
            updated = auth.users.update(user.username, role=body.role, disabled=body.disabled)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if body.disabled or body.password is not None or body.role is not None:
            auth.sessions.delete_for_user(user.username)  # les droits changent : on reconnecte
        changes = [f"role={body.role}" if body.role else "", "disabled" if body.disabled else "",
                   "enabled" if body.disabled is False else "", "password reset" if body.password else ""]
        auth.audit("user_updated", actor=principal.name,
                   detail=f"{user.username}: {', '.join(c for c in changes if c) or 'no change'}")
        return updated

    return router
