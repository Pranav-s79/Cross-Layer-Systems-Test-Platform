"""Single sign-on through a login proxy that sits in front of the service.

The proxy (oauth2-proxy, Caddy, nginx and others) talks to the identity provider
and passes on who the person is in request headers. Anyone who can reach the
service directly could send the same headers, so they count only next to a secret
that the proxy adds and nobody else knows.

Nothing is stored: the person, role and team are read from every request, so
somebody removed from a group loses access as soon as the proxy says so.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import Any

from crosslayer.core.contracts.loader import read_document
from crosslayer.core.errors import ConfigError
from crosslayer.service.auth import _NAME, Denied, Principal, Role
from crosslayer.service.web import HttpError

SECRET_HEADER = "X-CrossLayer-Proxy-Secret"
_KEYS = {"schema_version", "secret_env", "user_header", "groups_header", "roles", "logout_url"}
_HEADER = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")


@dataclass(frozen=True)
class Rule:
    group: str
    """A group of the identity provider, or ``*`` for everyone it lets in."""
    role: Role
    team: str | None


@dataclass(frozen=True)
class Sso:
    secret: bytes
    user_header: str
    groups_header: str
    rules: tuple[Rule, ...]
    logout_url: str | None = None

    def person(self, headers: Message) -> tuple[Principal, str] | None:
        """Who the proxy says is asking, with the CSRF token of their forms; None if the request did not come through it."""
        secrets = headers.get_all(SECRET_HEADER) or []
        if not secrets:
            return None
        if len(secrets) > 1 or not hmac.compare_digest(secrets[0].encode("utf-8", "replace"), self.secret):
            raise Denied("proxy")
        users, groups = headers.get_all(self.user_header) or [], headers.get_all(self.groups_header) or []
        # A second copy may have come from the browser, if the proxy adds headers instead of replacing them.
        if len(users) != 1 or len(groups) > 1 or not _NAME.match(users[0]):
            raise Denied("proxy")
        name, member = users[0], {g.strip() for g in ",".join(groups).split(",")}
        for rule in self.rules:
            if rule.group == "*" or rule.group in member:
                csrf = hmac.new(self.secret, b"csrf:" + name.encode(), hashlib.sha256).hexdigest()
                return Principal(f"sso:{name}", name, rule.role, rule.team), csrf
        raise HttpError(403, "no_role", f"{name} is in no group that may use this service")


def load_sso(path: Path) -> Sso:
    doc = read_document(path)
    if not isinstance(doc, Mapping) or set(doc) - _KEYS or doc.get("schema_version") != 1:
        raise ConfigError(f"must be a mapping with schema_version 1 and only the keys {sorted(_KEYS)}", location=str(path))
    secret = os.environ.get(str(doc.get("secret_env")), "")
    if not 32 <= len(secret) <= 512 or not secret.isascii() or not secret.isprintable() or secret != secret.strip():
        raise ConfigError("must name an environment variable that holds at least 32 printable characters", location=f"{path}: secret_env")
    names = {key: doc.get(key, default) for key, default in (("user_header", "X-Forwarded-Email"), ("groups_header", "X-Forwarded-Groups"))}
    for key, value in names.items():
        if not isinstance(value, str) or not _HEADER.match(value):
            raise ConfigError("must be the name of a header", location=f"{path}: {key}")
    logout = doc.get("logout_url")
    if logout is not None and not (isinstance(logout, str) and re.match(r"^(https://|/(?!/))[^\s\\]*$", logout)):
        raise ConfigError("must be a path or an https address", location=f"{path}: logout_url")
    rules = doc.get("roles")
    if not isinstance(rules, list) or not rules:
        raise ConfigError("must list at least one {group, role}", location=f"{path}: roles")
    return Sso(secret.encode(), names["user_header"], names["groups_header"],
               tuple(_rule(raw, f"{path}: roles[{i}]") for i, raw in enumerate(rules)), logout)


def _rule(raw: Any, loc: str) -> Rule:
    if not isinstance(raw, Mapping) or set(raw) - {"group", "role", "team"}:
        raise ConfigError("must be a mapping with group, role and optionally team", location=loc)
    group, role, team = raw.get("group"), raw.get("role"), raw.get("team")
    if not isinstance(group, str) or not group.strip() or "," in group:
        raise ConfigError("must be the name of a group, or '*'", location=f"{loc}.group")
    if not isinstance(role, str) or role.upper() not in Role.__members__:
        raise ConfigError(f"must be one of {[r.name.lower() for r in Role]}", location=f"{loc}.role")
    if team is not None and (not isinstance(team, str) or not team.strip()):
        raise ConfigError("must be a contract owner's name", location=f"{loc}.team")
    if role.upper() == "ADMIN" and team is not None:
        raise ConfigError("an admin cannot be limited to a team: admins read the whole audit log", location=f"{loc}.team")
    return Rule(group, Role[role.upper()], team)
