"""The command-line side of the service: push bundles, publish and fetch contract files."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from crosslayer.core.artifacts.export import export_bundle
from crosslayer.core.errors import ConfigError, CrossLayerError
from crosslayer.core.results.index import find_bundles
from crosslayer.service.notify import NoRedirect
from crosslayer.service.server import is_loopback
from crosslayer.service.web import url

TOKEN_ENV = "CROSSLAYER_TOKEN"
SERVER_ENV = "CROSSLAYER_SERVER"
RETRY_WAITS_S = (1.0, 4.0)


class Refused(CrossLayerError):
    """The service answered, and said no."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(message)


class Unreachable(CrossLayerError):
    """No usable answer, after retrying."""


def read_token(file: Path | None) -> str:
    """From a file or the environment; never an argument, which any user of the machine can list."""
    if file is not None:
        try:
            token = file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"cannot read the token: {exc}", location=str(file)) from exc
    else:
        token = os.environ.get(TOKEN_ENV, "").strip()
    if not token or not token.isascii() or not token.isprintable():
        raise ConfigError(f"no usable token; set {TOKEN_ENV} or give --token-file")
    return token


class Client:
    def __init__(self, server: str | None, token: str) -> None:
        self.server = (server or os.environ.get(SERVER_ENV, "")).rstrip("/")
        parts = urlsplit(self.server)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError(f"give the service's address, such as https://crosslayer.example.com, with --server or {SERVER_ENV}")
        if parts.scheme == "http" and not is_loopback(parts.hostname):
            print(f"warning: sending the token to {parts.hostname} without TLS", file=sys.stderr)
        self._token = token
        self._opener = urllib.request.build_opener(NoRedirect)

    def call(self, method: str, path: str, body: bytes | Path | None = None, content_type: str = "application/octet-stream") -> dict[str, Any]:
        """One API call, repeated after a dropped connection or a 5xx answer. Every call this client makes is safe to repeat."""
        problem = ""
        for wait in (*RETRY_WAITS_S, None):
            try:
                return self._once(method, path, body, content_type)
            except Refused as exc:
                if exc.status < 500:
                    raise
                problem = str(exc)
            except (OSError, http.client.HTTPException) as exc:
                problem = f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"
            if wait is not None:
                time.sleep(wait)
        raise Unreachable(f"no answer from {self.server}: {problem}")

    def _once(self, method: str, path: str, body: bytes | Path | None, content_type: str) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token}", "User-Agent": "crosslayer"}
        if body is not None:
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(body.stat().st_size if isinstance(body, Path) else len(body))
        stream = body.open("rb") if isinstance(body, Path) else None
        request = urllib.request.Request(self.server + path, method=method, headers=headers, data=stream or body)  # type: ignore[arg-type]
        try:
            with self._opener.open(request, timeout=300) as answer:
                doc = json.loads(answer.read())
        except urllib.error.HTTPError as exc:
            with exc:
                raise Refused(exc.code, _reason(exc)) from exc
        except ValueError as exc:
            raise Refused(502, "the answer is not JSON; is this the address of a CrossLayer service?") from exc
        finally:
            if stream is not None:
                stream.close()
        if not isinstance(doc, dict):
            raise Refused(502, "the answer is not a JSON object; is this the address of a CrossLayer service?")
        return doc

    def push(self, bundle: Path) -> dict[str, Any]:
        """Upload one bundle directory or exported ``.zip``. Pushing the same bundle again changes nothing."""
        if bundle.is_file():
            return self.call("POST", "/api/v1/bundles", bundle, "application/zip")
        with tempfile.TemporaryDirectory(prefix="crosslayer-push-") as tmp:
            # The service verifies every hash itself, so the archive is not re-read here.
            return self.call("POST", "/api/v1/bundles", export_bundle(bundle, Path(tmp) / "bundle.zip", verify=False), "application/zip")

    def propose(self, name: str, document: bytes) -> dict[str, Any]:
        return self.call("POST", url("api", "v1", "registry", name, "proposals"), document, "application/yaml")

    def pull(self, name: str, version: str = "active") -> dict[str, Any]:
        return self.call("GET", url("api", "v1", "registry", name, "versions", version))


def _reason(exc: urllib.error.HTTPError) -> str:
    if 300 <= exc.code < 400:
        return f"HTTP {exc.code}: the address redirects; give the final one (redirects are not followed)"
    try:
        return f"HTTP {exc.code}: {json.loads(exc.read(65536))['error']['message']}"
    except (OSError, ValueError, KeyError, TypeError):
        return f"HTTP {exc.code}"


def targets(paths: list[Path]) -> list[Path]:
    """Bundles and archives named by ``paths``; a directory of bundles stands for all of them."""
    found: list[Path] = []
    for path in paths:
        bundles = [path] if path.is_file() else find_bundles(path)
        if not bundles:
            raise ConfigError("no run bundles found", location=str(path))
        found += bundles
    return found
