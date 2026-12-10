from __future__ import annotations

import contextlib
import contextvars
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Callable, Iterator

from market_agent.core import resolve_facade_attr
from market_agent.core.constants import DEFAULT_DB_PATH, DEFAULT_USER_ID

_CURRENT_USER_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "market_agent_user_id",
    default=DEFAULT_USER_ID,
)
_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS: dict[str, threading.RLock] = {}
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: set[tuple[str, int, int]] = set()


def get_db_path() -> Path:
    default_path = resolve_facade_attr("market_agent.db", "DEFAULT_DB_PATH", DEFAULT_DB_PATH)
    return Path(os.getenv("AGENT_DB_PATH", str(default_path)))


def get_current_user_id() -> str:
    return _CURRENT_USER_ID.get() or DEFAULT_USER_ID


def normalize_user_id(user_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (user_id or "").strip().lower()).strip("-")
    return cleaned or DEFAULT_USER_ID


@contextlib.contextmanager
def use_user_context(user_id: str) -> Iterator[str]:
    clean = normalize_user_id(user_id)
    token = _CURRENT_USER_ID.set(clean)
    try:
        yield clean
    finally:
        _CURRENT_USER_ID.reset(token)


def get_user_lock(user_id: str) -> threading.RLock:
    key = normalize_user_id(user_id)
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _USER_LOCKS[key] = lock
        return lock


def _db_file_key(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_dev, st.st_ino)


def connect_db(db_path: Path | None = None, *, isolation_level: str | None = "") -> sqlite3.Connection:
    path = (db_path or get_db_path()).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, isolation_level=isolation_level)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 15000;")
        conn.execute("PRAGMA foreign_keys = ON;")
    except BaseException:
        conn.close()
        raise
    return conn


def resolve_connect_db(*facades: str) -> Callable[..., sqlite3.Connection]:
    for mod_name in facades:
        candidate = resolve_facade_attr(mod_name, "connect_db", connect_db)
        if candidate is not connect_db:
            return candidate
    return connect_db


@contextlib.contextmanager
def open_db(
    db_path: Path | None = None,
    *,
    isolation_level: str | None = "",
    facades: tuple[str, ...] = ("market_agent.db",),
) -> Iterator[sqlite3.Connection]:
    connector = resolve_connect_db(*facades)
    with contextlib.closing(connector(db_path, isolation_level=isolation_level)) as conn:
        yield conn


def _finish_immediate_tx(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        conn.execute("COMMIT")


def _rollback_immediate_tx(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        conn.execute("ROLLBACK")


@contextlib.contextmanager
def immediate_transaction(
    db_path: Path | None = None,
    *,
    facades: tuple[str, ...] = ("market_agent.db",),
) -> Iterator[sqlite3.Connection]:
    with open_db(db_path, isolation_level=None, facades=facades) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            _finish_immediate_tx(conn)
        except BaseException:
            _rollback_immediate_tx(conn)
            raise


__all__ = [
    "DEFAULT_DB_PATH",
    "DEFAULT_USER_ID",
    "_CURRENT_USER_ID",
    "_INITIALIZED_DBS",
    "_INIT_LOCK",
    "_USER_LOCKS",
    "_USER_LOCKS_GUARD",
    "_db_file_key",
    "connect_db",
    "get_current_user_id",
    "get_db_path",
    "get_user_lock",
    "immediate_transaction",
    "normalize_user_id",
    "open_db",
    "resolve_connect_db",
    "use_user_context",
]
