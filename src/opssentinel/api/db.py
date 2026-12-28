import sqlite3
import threading
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    kind TEXT NOT NULL,
    id   TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE TABLE IF NOT EXISTS audit (
    seq  INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    last_login    TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username   TEXT NOT NULL,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""


class Database:
    """One SQLite connection shared by all requests, guarded by a lock."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # isolation_level=None: every statement is committed immediately.
        self._conn = sqlite3.connect(
            target, check_same_thread=False, isolation_level=None
        )
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class ModelMap[M: BaseModel](MutableMapping[str, M]):
    """A dict-like view of one kind of Pydantic object stored in SQLite."""

    def __init__(self, db: Database, kind: str, model: type[M]) -> None:
        self._db = db
        self._kind = kind
        self._model = model

    def __getitem__(self, key: str) -> M:
        row = self._db.query_one(
            "SELECT data FROM documents WHERE kind = ? AND id = ?",
            (self._kind, key),
        )
        if row is None:
            raise KeyError(key)
        return self._model.model_validate_json(row[0])

    def __setitem__(self, key: str, value: M) -> None:
        self._db.execute(
            "INSERT INTO documents (kind, id, data) VALUES (?, ?, ?) "
            "ON CONFLICT (kind, id) DO UPDATE SET data = excluded.data",
            (self._kind, key, value.model_dump_json()),
        )

    def __delitem__(self, key: str) -> None:
        deleted = self._db.execute(
            "DELETE FROM documents WHERE kind = ? AND id = ?",
            (self._kind, key),
        )
        if deleted == 0:
            raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        rows = self._db.query_all(
            "SELECT id FROM documents WHERE kind = ? ORDER BY rowid",
            (self._kind,),
        )
        return iter([row[0] for row in rows])

    def __len__(self) -> int:
        row = self._db.query_one(
            "SELECT COUNT(*) FROM documents WHERE kind = ?", (self._kind,)
        )
        return int(row[0]) if row else 0

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        row = self._db.query_one(
            "SELECT 1 FROM documents WHERE kind = ? AND id = ?",
            (self._kind, key),
        )
        return row is not None