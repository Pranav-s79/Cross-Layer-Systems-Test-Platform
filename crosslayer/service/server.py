"""The HTTP server: finds the route, checks who is asking, runs the handler.

Every access decision is made here, before a handler runs, from the role its
route declares. A handler cannot forget to check, and a module added later is
covered without doing anything.

TLS is not handled here; see docs/service.md for the reverse proxy it needs
when it is reachable from other machines.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import os
import pkgutil
import shutil
import socket
import sqlite3
import sys
import threading
import time
import traceback
from functools import lru_cache
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from typing import BinaryIO, cast
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import crosslayer.service
from crosslayer.core.errors import ConfigError
from crosslayer.service import audit, pages
from crosslayer.service.auth import Denied, check_session, check_token, usable_tokens
from crosslayer.service.metrics import Metrics
from crosslayer.service.notify import Sender, Webhook
from crosslayer.service.sso import Sso
from crosslayer.service.store import Store
from crosslayer.service.uploads import Limits
from crosslayer.service.web import FORM_LIMIT, HttpError, Request, Response, Route, compile_pattern, is_api, json_response, redirect

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8420
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@lru_cache(maxsize=1)
def collect_routes() -> tuple[Route, ...]:
    """The ``ROUTES`` of every module in this package, fixed paths before those with parameters."""
    routes: list[Route] = []
    for module in sorted(m.name for m in pkgutil.iter_modules(crosslayer.service.__path__)):
        routes += getattr(import_module(f"crosslayer.service.{module}"), "ROUTES", ())
    taken = [(r.method, r.pattern) for r in routes]
    if clash := {t for t in taken if taken.count(t) > 1}:
        raise RuntimeError(f"two modules serve the same route: {sorted(clash)}")
    return tuple(sorted(routes, key=lambda r: r.pattern.count("{")))


class Service:
    """What handlers work with: the store, the configuration and the background sender."""

    def __init__(self, data: Path, *, webhooks: dict[str, Webhook] | None = None, limits: Limits = Limits(),
                 retry_base_s: float = 5.0, signers: Path | None = None, sso: Sso | None = None) -> None:
        """``signers``: accept only bundles signed by one of them. ``sso``: trust a login proxy."""
        self.store = Store(data, create=True)
        self._lock = _take_lock(self.store.data)
        self.webhooks = webhooks or {}
        self.limits = limits
        self.signers = signers
        self.sso = sso
        self.retry_base_s = retry_base_s
        self.public_url = ""
        self.metrics = Metrics()
        self.upload_lock = threading.Lock()
        shutil.rmtree(self.store.staging, ignore_errors=True)
        self.store.staging.mkdir(exist_ok=True)
        self.store.sync_index()
        self.sender = Sender(self)

    def refused(self, denied: Denied, action: str) -> None:
        """Count every refused credential; record those that once were real (an unknown one could be anybody)."""
        self.metrics.count("auth_failures_total", reason=denied.reason)
        if denied.actor is not None:
            with self.store.write() as db:
                audit.append(db, denied.actor, action, "credential", f"denied: {denied.reason}")

    def close(self) -> None:
        if self.sender.is_alive():
            self.sender.stop()
        self._lock.close()


def _take_lock(data: Path) -> sqlite3.Connection:
    """Two services on one directory would send every notification twice. SQLite's
    file lock works on every platform and ends with the process, however it ends."""
    lock = sqlite3.connect(data / "serving.lock", timeout=0, isolation_level=None, check_same_thread=False)
    try:
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as exc:
        lock.close()
        raise ConfigError("another service is already using this data directory", location=str(data)) from exc
    return lock


class Server(ThreadingHTTPServer):
    """One thread per request. ponytail: no cap on threads; the reverse proxy limits connections."""

    daemon_threads = True
    request_queue_size = 128
    # On Windows this option would let a second process take the same port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, service: Service, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, public_url: str | None = None) -> None:
        self.service = service
        if ":" in host:
            self.address_family = socket.AF_INET6
        if not is_loopback(host):
            with service.store.read() as db:
                if not usable_tokens(db):
                    raise ConfigError("refusing to listen beyond this machine with no usable token; make one with "
                                      "`crosslayer token create`", location=f"--host {host}")
        super().__init__((host, port), _Handler)
        shown = f"[{host}]" if ":" in host else host
        self.local_url = f"http://{shown}:{self.server_address[1]}"
        service.public_url = (public_url or self.local_url).rstrip("/")

    def handle_error(self, request: object, client_address: object) -> None:
        """A client that hangs up mid-answer is not worth a stack trace."""
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            traceback.print_exc()

    def run(self) -> None:
        """Serve until :meth:`shutdown` is called from another thread, then stop cleanly."""
        self.service.sender.start()
        try:
            self.serve_forever(poll_interval=0.2)
        finally:
            self.server_close()
            self.service.close()


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "crosslayer"
    sys_version = ""
    timeout = 30  # seconds without a byte before a connection is dropped
    server: Server

    def do_GET(self) -> None:
        self._answer()

    do_HEAD = do_POST = do_GET

    def _answer(self) -> None:
        started = time.perf_counter()
        self.close_connection = True  # one request per connection: no body can be mistaken for a second request
        service, label = self.server.service, "unmatched"
        self.headers = self.headers or HTTPMessage()  # Python 3.13 leaves a plain dict if a request names no HTTP version
        request = Request(self.command, self.path, self.headers, cast(BinaryIO, self.rfile), 0)
        try:
            try:
                self._parse(request)
                route = self._route(request)
                label = route.pattern
                self._authorize(service, route, request)
                response = route.handler(service, request)
            except HttpError as exc:
                response = self._error(request, exc)
            except Denied as exc:
                service.refused(exc, "access")
                response = self._login_first(request, exc)
        except ConnectionError:
            return
        except Exception:  # noqa: BLE001 - the client gets no detail; the log gets all of it
            traceback.print_exc()
            response = self._error(request, HttpError(500, "internal", "the service failed; its log has the details"))
        try:
            self._send(request, response)
        finally:
            seconds = time.perf_counter() - started
            service.metrics.count("requests_total", method=self.command, route=label, status=str(response.status))
            service.metrics.observe("request_seconds", seconds, route=label)
            who = request.principal.actor if request.principal else "-"
            path = request.path.encode("ascii", "backslashreplace").decode("ascii")  # never the query: it may hold anything
            print(f"{self.log_date_time_string()} {self.command} {path!r} {response.status} {seconds * 1000:.0f}ms {who}", file=sys.stderr)

    # -- before the handler ------------------------------------------------

    def _parse(self, request: Request) -> None:
        lengths = self.headers.get_all("Content-Length") or []
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
            raise HttpError(400, "bad_length", "send one Content-Length and no Transfer-Encoding")
        if lengths:
            if not (lengths[0].isascii() and lengths[0].isdigit() and len(lengths[0]) < 19):
                raise HttpError(400, "bad_length", "Content-Length is not a number")
            request.length = int(lengths[0])
        try:
            parts = urlsplit(self.path)
            request.path = unquote(parts.path, errors="strict")
            request.query = dict(parse_qsl(parts.query, keep_blank_values=True, errors="strict", max_num_fields=20))
        except ValueError:
            raise HttpError(400, "bad_path", "the address is not valid") from None
        if not self.path.startswith("/") or not request.path.isprintable():
            raise HttpError(400, "bad_path", "the address is not valid")
        for part in ";".join(self.headers.get_all("Cookie") or []).split(";"):
            name, _, value = part.strip().partition("=")
            request.cookies.setdefault(name, value)

    def _route(self, request: Request) -> Route:
        method = "GET" if self.command == "HEAD" else self.command
        raw = urlsplit(self.path).path  # matched before decoding, so an encoded slash stays inside its segment
        others = set()
        for route in collect_routes():
            if (match := compile_pattern(route.pattern).fullmatch(raw)) is None:
                continue
            if route.method == method:
                request.params = {k: unquote(v, errors="strict") for k, v in match.groupdict().items()}
                return route
            others.add(route.method)
        if others:
            raise HttpError(405, "bad_method", f"use {' or '.join(sorted(others))} here")
        raise HttpError(404, "not_found", "there is nothing at this address")

    def _authorize(self, service: Service, route: Route, request: Request) -> None:
        if route.is_api:
            if route.role is not None:
                scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
                if scheme.lower() != "bearer":
                    raise Denied("missing")
                with service.store.read() as db:
                    request.principal = check_token(db, token.strip())
        else:
            if route.role is not None:
                if service.sso is not None and (known := service.sso.person(self.headers)) is not None:
                    request.principal, request.csrf = known
                elif (value := request.cookies.get(pages.SESSION_COOKIE)) is None:
                    raise Denied("missing")
                else:
                    with service.store.read() as db:
                        request.principal, request.csrf = check_session(db, value)
            if route.method != "GET":
                self._check_form(request, request.csrf if route.role is not None else request.cookies.get(pages.LOGIN_COOKIE, ""))
        if route.role is not None and request.who.role < route.role:
            with service.store.write() as db:
                audit.append(db, request.who.actor, "access", f"{route.method} {route.pattern}",
                             f"denied: needs {route.role.name.lower()}")
            raise HttpError(403, "forbidden", f"this needs the {route.role.name.lower()} role; yours is {request.who.role.name.lower()}")

    @staticmethod
    def _check_form(request: Request, expected: str) -> None:
        """Read the form and prove it came from our own page, which alone knows the CSRF token."""
        try:
            text = request.body(FORM_LIMIT).decode("utf-8")
            request.form = dict(parse_qsl(text, keep_blank_values=True, errors="strict", max_num_fields=20))
        except ValueError:
            raise HttpError(400, "bad_form", "the form is not valid") from None
        if not expected or not hmac.compare_digest(request.form.get("csrf", "").encode("utf-8"), expected.encode("utf-8")):
            raise HttpError(403, "csrf", "this form is out of date; go back, reload the page and send it again")

    # -- answers -----------------------------------------------------------

    def _login_first(self, request: Request, denied: Denied) -> Response:
        if is_api(request.path):
            response = json_response({"error": {"code": "unauthorized", "message": "send a valid token as `Authorization: Bearer TOKEN`"}}, 401)
            response.headers.append(("WWW-Authenticate", "Bearer"))
            return response
        # Only addresses that can be opened again are worth returning to.
        return redirect("/login" + (f"?next={quote(self.path, safe='')}" if self.command == "GET" and len(self.path) < 1000 else ""))

    @staticmethod
    def _error(request: Request, exc: HttpError) -> Response:
        if is_api(request.path):
            return json_response({"error": {"code": exc.code, "message": exc.message}}, exc.status)
        return pages.error_page(exc.status, exc.message, request.principal, request.csrf)

    def _send(self, request: Request, response: Response) -> None:
        size = response.file.stat().st_size if response.file else len(response.body)
        headers = {**_HEADERS, "Content-Type": response.content_type, "Content-Length": str(size), "Connection": "close"}
        self.send_response(response.status)
        for name, value in [*((k, v) for k, v in headers.items() if k not in dict(response.headers)), *response.headers]:
            if "\r" in value or "\n" in value:
                raise ValueError(f"line break in header {name}")
            self.send_header(name, value)
        self.end_headers()
        try:
            if self.command != "HEAD":
                if response.file is not None:
                    with response.file.open("rb") as source:
                        shutil.copyfileobj(source, self.wfile)
                else:
                    self.wfile.write(response.body)
        finally:
            if response.file is not None:
                response.file.unlink(missing_ok=True)
        if request.length:
            self._discard(request.length)

    def _discard(self, length: int) -> None:
        """Read on for a moment after refusing a body. Closing with unread data resets
        the connection, and the client would see that instead of the answer."""
        deadline = time.monotonic() + 5
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(2)
            while length > 0 and time.monotonic() < deadline and (chunk := self.rfile.read1(1 << 16)):
                length -= len(chunk)

    def send_response(self, code: int, message: str | None = None) -> None:
        """The base class leaves out the status line and every header if it could not read the
        request's version (it assumes HTTP/0.9). Nothing leaves here without the security headers."""
        self.request_version = "HTTP/1.1"
        super().send_response(code, message)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """What the base class sends for a request it cannot read: same headers as everything else, no echo of the input."""
        self.close_connection = True
        self.server.service.metrics.count("requests_total", method="invalid", route="unmatched", status=str(int(code)))
        body = f"{int(code)} {self.responses.get(code, ('Error',))[0]}\n".encode("ascii")
        self.send_response(code)
        for name, value in {**_HEADERS, "Content-Type": "text/plain; charset=utf-8", "Content-Length": str(len(body)),
                            "Connection": "close"}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """The access line is printed in :meth:`_answer`, with who it was."""
