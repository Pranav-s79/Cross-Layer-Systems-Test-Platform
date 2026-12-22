"""Tokens, roles and browser sessions.

A token is ``clt_<id>_<secret>``. The secret is 256 random bits, so a plain
SHA-256 is stored (a slow hash protects guessable passwords, not these), and
compared in constant time. A session cookie is another random value, stored the
same way, and is only as good as the token behind it: revoking the token ends
its sessions.

Who someone *is* is the token's ``name``: one person or job may hold several
tokens under one name, and nobody approves a change proposed under their own.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass
from enum import IntEnum

from crosslayer.core.errors import ConfigError
from crosslayer.service import audit
from crosslayer.service.store import timestamp

SESSION_HOURS = 12
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@+-]{0,63}$")
_TOKEN = re.compile(r"^clt_([0-9a-f]{8})_([A-Za-z0-9_-]{43})$")


class Role(IntEnum):
    """Each role may do everything the ones before it may."""

    VIEWER = 1
    UPLOADER = 2
    REVIEWER = 3
    ADMIN = 4


@dataclass(frozen=True)
class Principal:
    token_id: str
    name: str
    role: Role
    team: str | None

    @property
    def actor(self) -> str:
        return f"{self.name} ({self.token_id})"


class Denied(Exception):
    """A credential that is not accepted. ``actor`` is set when it once was a real token."""

    def __init__(self, reason: str, actor: str | None = None) -> None:
        self.reason = reason
        self.actor = actor
        super().__init__(reason)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def create_token(db: sqlite3.Connection, name: str, role: Role, *, team: str | None = None,
                 expires_at: str | None = None, actor: str) -> str:
    """Store a new token and return it; this is the only time its text exists here."""
    if not _NAME.match(name):
        raise ConfigError("a token name is 1 to 64 letters, digits, spaces or . _ @ + -, starting with a letter or digit")
    if team is not None and not team.strip():
        raise ConfigError("the team must not be empty")
    if role is Role.ADMIN and team is not None:
        raise ConfigError("an admin token cannot be limited to a team: admins read the whole audit log")
    token_id, secret = secrets.token_hex(4), secrets.token_urlsafe(32)
    db.execute("INSERT INTO tokens (id, name, role, team, hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (token_id, name, int(role), team, _hash(secret), timestamp(), expires_at))
    scope = f", team {team}" if team else ""
    audit.append(db, actor, "token.create", f"{name} ({token_id})", f"{role.name.lower()}{scope}")
    return f"clt_{token_id}_{secret}"


def revoke_token(db: sqlite3.Connection, token_id: str, *, actor: str) -> None:
    row = db.execute("SELECT name, revoked_at FROM tokens WHERE id = ?", (token_id,)).fetchone()
    if row is None:
        raise ConfigError(f"no token with id {token_id!r} (see `crosslayer token list`)")
    if row["revoked_at"] is not None:
        raise ConfigError(f"token {token_id} was already revoked at {row['revoked_at']}")
    db.execute("UPDATE tokens SET revoked_at = ? WHERE id = ?", (timestamp(), token_id))
    db.execute("DELETE FROM sessions WHERE token_id = ?", (token_id,))
    audit.append(db, actor, "token.revoke", f"{row['name']} ({token_id})")


def usable_tokens(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT count(*) FROM tokens WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)",
                          (timestamp(),)).fetchone()[0])


def _principal(row: sqlite3.Row) -> Principal:
    who = Principal(row["id"], row["name"], Role(row["role"]), row["team"])
    if row["revoked_at"] is not None:
        raise Denied("revoked", who.actor)
    if row["expires_at"] is not None and row["expires_at"] <= timestamp():
        raise Denied("expired", who.actor)
    return who


def check_token(db: sqlite3.Connection, token: str) -> Principal:
    match = _TOKEN.match(token)
    row = db.execute("SELECT * FROM tokens WHERE id = ?", (match[1],)).fetchone() if match else None
    stored = row["hash"] if row is not None else "0" * 64
    if not hmac.compare_digest(_hash(match[2] if match else ""), stored) or row is None:
        raise Denied("unknown")
    return _principal(row)


def open_session(db: sqlite3.Connection, who: Principal) -> str:
    """A new cookie value for ``who``; expired sessions are cleared on the way."""
    value = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires_at <= ?", (timestamp(),))
    db.execute("INSERT INTO sessions (hash, token_id, csrf, expires_at) VALUES (?, ?, ?, ?)",
               (_hash(value), who.token_id, secrets.token_urlsafe(32), timestamp(dt.timedelta(hours=SESSION_HOURS))))
    return value


def check_session(db: sqlite3.Connection, value: str) -> tuple[Principal, str]:
    """The person behind a cookie and the CSRF token their forms must carry."""
    row = db.execute("SELECT t.*, s.csrf FROM sessions s JOIN tokens t ON t.id = s.token_id "
                     "WHERE s.hash = ? AND s.expires_at > ?", (_hash(value), timestamp())).fetchone()
    if row is None:
        raise Denied("session")
    return _principal(row), row["csrf"]


def close_session(db: sqlite3.Connection, value: str) -> None:
    db.execute("DELETE FROM sessions WHERE hash = ?", (_hash(value),))
