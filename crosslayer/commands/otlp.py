"""``crosslayer metrics ... --otlp URL``: send metrics to an OpenTelemetry Collector (OTLP over HTTP, JSON)."""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import unquote, urlsplit

from crosslayer.core.errors import ConfigError, CrossLayerError

HEADERS_ENV = "OTEL_EXPORTER_OTLP_HEADERS"


class Undelivered(CrossLayerError):
    """The receiver did not answer, or did not take every point."""


def _headers() -> dict[str, str]:
    """``name=value,name2=value2`` with percent-encoded values, as every OpenTelemetry exporter reads it.
    From the environment only: the headers hold credentials, and any user of the machine can list arguments."""
    headers = {}
    for item in filter(None, (part.strip() for part in os.environ.get(HEADERS_ENV, "").split(","))):
        name, equals, value = item.partition("=")
        value = unquote(value.strip())
        if not equals or not name.strip().replace("-", "").isalnum() or not value.isascii() or not value.isprintable():
            raise ConfigError("must be name=value pairs separated by commas", location=HEADERS_ENV)
        headers[name.strip()] = value
    return headers


def send(endpoint: str, document: dict[str, Any]) -> int:
    """Post to ``endpoint``/v1/metrics and return how many points were accepted."""
    from crosslayer.service.notify import NoRedirect

    parts = urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("must be an address such as http://localhost:4318", location="--otlp")
    points = sum(len(m["gauge"]["dataPoints"]) for m in document["resourceMetrics"][0]["scopeMetrics"][0]["metrics"])
    request = urllib.request.Request(endpoint.rstrip("/") + "/v1/metrics", json.dumps(document).encode(), {
        **_headers(), "Content-Type": "application/json", "User-Agent": "crosslayer"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as answer:
            partial = json.loads(answer.read() or b"{}").get("partialSuccess") or {}
        rejected, reason = int(partial.get("rejectedDataPoints") or 0), str(partial.get("errorMessage") or "no reason given")
    except urllib.error.HTTPError as exc:
        with exc:
            raise Undelivered(f"{endpoint} answered HTTP {exc.code}: {exc.read(300).decode('utf-8', 'replace')}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Undelivered(f"no answer from {endpoint}: {getattr(exc, 'reason', exc)}") from exc
    except (ValueError, AttributeError) as exc:
        raise Undelivered(f"{endpoint} did not answer like an OTLP receiver") from exc
    if rejected:
        raise Undelivered(f"{endpoint} rejected {rejected} of {points} points: {reason}")
    return points
