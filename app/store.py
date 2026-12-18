"""SQLite store: users (scrypt password hashes) and OAuth state (clients, codes, tokens; tokens stored as SHA-256)."""

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

USERNAME_RE: re.Pattern[str] = re.compile(r"^[a-z0-9_-]{1,32}$")
_SCRYPT: dict[str, int] = {"n": 2**15, "r": 8, "p": 1}

_SCHEMA: str = """
CREATE TABLE IF NOT EXISTS users (name TEXT PRIMARY KEY, password TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS clients (client_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens (
    hash TEXT PRIMARY KEY, kind TEXT NOT NULL, subject TEXT NOT NULL, client_id TEXT NOT NULL,
    data TEXT NOT NULL, expires_at INTEGER, pair TEXT
);
CREATE INDEX IF NOT EXISTS tokens_subject ON tokens (subject);
"""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest: bytes = hashlib.scrypt(password.encode(), salt=salt, maxmem=2**26, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str | None) -> bool:
    """Constant cost: without a stored hash (unknown user) it still hashes, so timing does not reveal usernames."""
    if stored is None:
        hash_password(password)
        return False
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), f"scrypt${salt}${digest}")


def validate_username(name: str) -> str:
    if not USERNAME_RE.fullmatch(name):
        raise ValueError("username: 1-32 chars of a-z, 0-9, _ or -")
    return name


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        path.touch(mode=0o600, exist_ok=True)
        os.chmod(path, 0o600)
        self.db: sqlite3.Connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.executescript(_SCHEMA)

    # --- users ---

    def set_user(self, name: str, password: str) -> None:
        self.db.execute("INSERT INTO users VALUES (?, ?, ?) "
                        "ON CONFLICT (name) DO UPDATE SET password = excluded.password",
                        (validate_username(name), hash_password(password), int(time.time())))

    def delete_user(self, name: str) -> bool:
        self.revoke_user(name)
        return self.db.execute("DELETE FROM users WHERE name = ?", (name,)).rowcount > 0

    def list_users(self) -> list[tuple[str, int]]:
        return self.db.execute("SELECT name, created_at FROM users ORDER BY name").fetchall()

    def password_hash(self, name: str) -> str | None:
        row: tuple[str] | None = self.db.execute("SELECT password FROM users WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def user_exists(self, name: str) -> bool:
        return self.db.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone() is not None

    def revoke_user(self, name: str) -> int:
        return self.db.execute("DELETE FROM tokens WHERE subject = ?", (name,)).rowcount

    # --- OAuth clients ---

    def get_client(self, client_id: str) -> str | None:
        row: tuple[str] | None = self.db.execute("SELECT data FROM clients WHERE client_id = ?",
                                                 (client_id,)).fetchone()
        return row[0] if row else None

    def put_client(self, client_id: str, data: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO clients VALUES (?, ?)", (client_id, data))

    # --- codes and tokens ---

    def put_token(self, token: str, kind: str, subject: str, client_id: str, data: str, expires_at: int | None,
                  pair: str | None = None) -> None:
        self.db.execute("INSERT INTO tokens VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (token_hash(token), kind, subject, client_id, data, expires_at,
                         token_hash(pair) if pair else None))

    def get_token(self, token: str, kind: str) -> str | None:
        """Data of a live token of this kind; expired ones are deleted on the way."""
        self.db.execute("DELETE FROM tokens WHERE expires_at IS NOT NULL AND expires_at < ?", (int(time.time()),))
        row: tuple[str] | None = self.db.execute("SELECT data FROM tokens WHERE hash = ? AND kind = ?",
                                                 (token_hash(token), kind)).fetchone()
        return row[0] if row else None

    def delete_token(self, token: str) -> bool:
        """Delete the token and its access/refresh pair; True if it existed (single use of codes)."""
        h: str = token_hash(token)
        row: tuple[Any] | None = self.db.execute("SELECT pair FROM tokens WHERE hash = ?", (h,)).fetchone()
        self.db.execute("DELETE FROM tokens WHERE hash = ? OR pair = ? OR hash = ?", (h, h, row[0] if row else None))
        return row is not None
