"""Requests, responses and routes: what a module needs to serve something.

A module adds pages or API calls by defining::

    ROUTES = (
        Route("GET", "/api/v1/things/{thing}", Role.VIEWER, show_thing),
    )

``{name}`` matches one path segment, ``{name*}`` the rest of the path. ``role``
is the least role allowed; ``None`` makes a route public. Paths under ``/api/``
and ``/metrics`` take an ``Authorization: Bearer`` token; all others are pages,
which take a session cookie and, for anything but GET, a CSRF token. The server
checks all of that before the handler runs.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from email.message import Message
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, NamedTuple
from urllib.parse import quote

from crosslayer.service.auth import Principal, Role

if TYPE_CHECKING:
    from crosslayer.service.server import Service

FORM_LIMIT = 64 * 1024
_LOCAL_PATH = re.compile(r"^/(?![/\\])[\x21-\x7e]*$")


class HttpError(Exception):
    """Ends a request with a status, a stable code for programs and a sentence for people."""

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass
class Request:
    method: str
    path: str
    headers: Message
    stream: BinaryIO
    length: int
    """Body bytes the client declared and this request has not read yet."""
    query: dict[str, str] = field(default_factory=dict)
    params: dict[str, str] = field(default_factory=dict)
    form: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    principal: Principal | None = None
    csrf: str = ""

    @property
    def who(self) -> Principal:
        """The caller. The server never runs a handler with a role and no principal."""
        assert self.principal is not None
        return self.principal

    def copy_body(self, write: Callable[[bytes], object], limit: int) -> None:
        """Pass the body to ``write`` in chunks; too much, or less than declared, is an error."""
        if self.length > limit:
            raise HttpError(413, "too_large", f"the body is {self.length} bytes; the limit is {limit}")
        while self.length:
            chunk = self.stream.read(min(self.length, 1 << 16))
            if not chunk:
                raise HttpError(400, "incomplete_body", "the body ended before its Content-Length")
            self.length -= len(chunk)
            write(chunk)

    def body(self, limit: int) -> bytes:
        parts: list[bytes] = []
        self.copy_body(parts.append, limit)
        return b"".join(parts)

    def number(self, name: str, default: int, maximum: int) -> int:
        """A positive whole number from the query string."""
        text = self.query.get(name)
        if text is None:
            return default
        if not (text.isascii() and text.isdigit() and len(text) < 20 and 1 <= int(text) <= maximum):
            raise HttpError(400, "bad_query", f"{name} must be a whole number from 1 to {maximum}")
        return int(text)


@dataclass
class Response:
    body: bytes = b""
    status: int = 200
    content_type: str = "text/html; charset=utf-8"
    headers: list[tuple[str, str]] = field(default_factory=list)
    file: Path | None = None
    """Sent instead of ``body``, then deleted."""


class Route(NamedTuple):
    method: str
    pattern: str
    role: Role | None
    handler: "Callable[[Service, Request], Response]"

    @property
    def is_api(self) -> bool:
        return is_api(self.pattern)


def is_api(path: str) -> bool:
    return path.startswith("/api/") or path == "/metrics"


@lru_cache(maxsize=None)
def compile_pattern(pattern: str) -> re.Pattern[str]:
    parts = re.split(r"(\{\w+\*?\})", pattern)
    return re.compile("".join(
        (f"(?P<{p[1:-2]}>.+)" if p.endswith("*}") else f"(?P<{p[1:-1]}>[^/]+)") if p.startswith("{") else re.escape(p)
        for p in parts), re.DOTALL)


def url(*segments: object) -> str:
    """A path from parts, each percent-encoded, so no value can add a segment or a query."""
    return "/" + "/".join(quote(str(s), safe="") for s in segments)


def json_response(doc: Any, status: int = 200) -> Response:
    return Response((json.dumps(doc, indent=2) + "\n").encode("ascii"), status, "application/json")


def redirect(location: str) -> Response:
    return Response(status=303, headers=[("Location", location)])


def local_path(text: str) -> str:
    """``text`` if it is a path on this server, else the front page (no open redirects)."""
    return text if _LOCAL_PATH.match(text) else "/"
