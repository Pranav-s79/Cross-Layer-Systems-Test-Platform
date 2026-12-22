"""Counters and latencies of the service itself, as Prometheus text, plus ``/healthz``.

The values live in memory and start at zero with the process, as Prometheus
counters do. ``docs/service.md`` states the objectives they are checked against.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import TYPE_CHECKING

from crosslayer.core.artifacts.metrics import format_sample
from crosslayer.service.auth import Role
from crosslayer.service.web import Request, Response, Route, json_response

if TYPE_CHECKING:
    from crosslayer.service.server import Service

BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 300.0, 3600.0)
_PREFIX = "crosslayer_service_"
_HELP = {
    "requests_total": ("counter", "Requests by route and status."),
    "request_seconds": ("histogram", "Seconds from the request line to the last byte sent."),
    "uploads_total": ("counter", "Bundle uploads: stored, duplicate, rejected (the bundle's fault), failed (ours)."),
    "auth_failures_total": ("counter", "Refused credentials by reason."),
    "webhook_attempts_total": ("counter", "Notification attempts: delivered, retry, dead."),
    "webhook_delivery_seconds": ("histogram", "Seconds from a contract's change to its delivered notification."),
    "webhook_queue_depth": ("gauge", "Notifications waiting to be sent."),
    "webhook_dead": ("gauge", "Notifications given up on; an admin can retry them."),
    "webhook_oldest_pending_seconds": ("gauge", "Age of the oldest waiting notification."),
    "runs_stored": ("gauge", "Bundles stored."),
    "start_time_seconds": ("gauge", "Unix time the service started."),
}
Labels = tuple[tuple[str, str], ...]


class Metrics:
    def __init__(self) -> None:
        self.started = time.time()
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, Labels], int] = defaultdict(int)
        self._times: dict[tuple[str, Labels], list[float]] = defaultdict(lambda: [0.0] * (len(BUCKETS) + 2))

    def count(self, name: str, **labels: str) -> None:
        with self._lock:
            self._counts[name, tuple(labels.items())] += 1

    def observe(self, name: str, seconds: float, **labels: str) -> None:
        with self._lock:
            row = self._times[name, tuple(labels.items())]
            for i, bound in enumerate(BUCKETS):
                row[i] += seconds <= bound
            row[-2] += 1
            row[-1] += seconds

    def render(self, gauges: dict[str, float]) -> str:
        with self._lock:
            counts = dict(self._counts)
            times = {key: list(row) for key, row in self._times.items()}
        samples: dict[str, list[str]] = {name: [] for name in _HELP}
        for (name, labels), value in sorted(counts.items()):
            samples[name].append(format_sample(_PREFIX + name, dict(labels), value))
        for (name, labels), row in sorted(times.items()):
            for bound, hits in zip((*map(str, BUCKETS), "+Inf"), row):
                samples[name].append(format_sample(f"{_PREFIX}{name}_bucket", {**dict(labels), "le": bound}, int(hits)))
            samples[name].append(format_sample(f"{_PREFIX}{name}_sum", dict(labels), row[-1]))
            samples[name].append(format_sample(f"{_PREFIX}{name}_count", dict(labels), int(row[-2])))
        for name, number in {**gauges, "start_time_seconds": self.started}.items():
            samples[name].append(format_sample(_PREFIX + name, {}, number))
        lines: list[str] = []
        for name, (kind, text) in _HELP.items():
            lines += [f"# HELP {_PREFIX}{name} {text}", f"# TYPE {_PREFIX}{name} {kind}", *samples[name]]
        return "\n".join(lines) + "\n"


def show_metrics(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        waiting, oldest = db.execute("SELECT count(*), min(created) FROM deliveries WHERE status = 'pending'").fetchone()
        dead = db.execute("SELECT count(*) FROM deliveries WHERE status = 'dead'").fetchone()[0]
        runs = db.execute("SELECT count(*) FROM bundles").fetchone()[0]
    text = service.metrics.render({
        "webhook_queue_depth": waiting, "webhook_dead": dead, "runs_stored": runs,
        "webhook_oldest_pending_seconds": max(0.0, time.time() - oldest) if waiting else 0})
    return Response(text.encode("utf-8"), content_type="text/plain; version=0.0.4; charset=utf-8")


def healthz(service: "Service", request: Request) -> Response:
    """200 while requests can be answered and notifications sent; names of failed checks only, since it is public."""
    failed = []
    try:
        with service.store.read() as db, service.store.index() as index:
            db.execute("SELECT count(*) FROM tokens").fetchone()
            index.query("SELECT 1 FROM runs LIMIT 1")
    except Exception:  # noqa: BLE001 - any failure here is the answer
        failed.append("storage")
    if not service.sender.is_alive():
        failed.append("notifications")
    return json_response({"status": "failing" if failed else "ok", "failed": failed}, 503 if failed else 200)


ROUTES = (
    Route("GET", "/healthz", None, healthz),
    Route("GET", "/metrics", Role.VIEWER, show_metrics),
)
