"""Telling the owner of a contract, once, that it started failing or recovered.

What is failing is kept per experiment, contract, owner and seed. The owner
hears when the first seed of an experiment starts to fail and when the last one
passes again, never once per run. Only a ``pass`` counts as recovery: an
inconclusive or skipped result is not evidence that anything was fixed.

The change of state and the notification it causes are written in one
transaction, and one background thread sends what is waiting. A receiver may
still see a notification twice: if it answers too late, or this process dies
between its answer and our record of it. Every attempt therefore carries the
same ``X-CrossLayer-Delivery`` number.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from crosslayer.core.contracts.loader import read_document
from crosslayer.core.errors import ConfigError
from crosslayer.core.results.regressions import BAD
from crosslayer.core.verdict import Verdict
from crosslayer.service import audit
from crosslayer.service.auth import Role
from crosslayer.service.store import timestamp
from crosslayer.core.artifacts.view import RunView
from crosslayer.service.web import HttpError, Request, Response, Route, json_response, url

if TYPE_CHECKING:
    from crosslayer.service.server import Service

MAX_ATTEMPTS = 10
MAX_DELAY_S = 6 * 3600.0
TIMEOUT_S = 10.0
_WEBHOOK_KEYS = {"url", "secret_env", "secret_file"}


@dataclass(frozen=True)
class Webhook:
    url: str
    secret: bytes


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer, not an instruction: following one would hand the
    payload (or, for the client, the token) to an address nobody configured."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def load_webhooks(path: Path) -> dict[str, Webhook]:
    """``{schema_version: 1, owners: {OWNER: {url, secret_env | secret_file}}}``. Secrets are never in this file."""
    doc = read_document(path)
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or doc.keys() - {"schema_version", "owners"}:
        raise ConfigError("expected schema_version: 1 and owners:", location=str(path))
    owners = doc.get("owners")
    if not isinstance(owners, dict) or not owners:
        raise ConfigError("must map each owner to a webhook", location=f"{path}: owners")
    hooks: dict[str, Webhook] = {}
    for owner, raw in owners.items():
        where = f"{path}: owners.{owner}"
        if not isinstance(owner, str) or not isinstance(raw, dict) or raw.keys() - _WEBHOOK_KEYS:
            raise ConfigError(f"must be a mapping with the keys {sorted(_WEBHOOK_KEYS)}", location=where)
        target = raw.get("url")
        target = target if isinstance(target, str) else ""
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise ConfigError("must be an http or https URL without a user name", location=f"{where}.url")
        hooks[owner] = Webhook(target, _secret(raw, path, where))
    return hooks


def _secret(raw: dict[str, Any], path: Path, where: str) -> bytes:
    env, file = raw.get("secret_env"), raw.get("secret_file")
    if (env is None) == (file is None) or not isinstance(env or file, str):
        raise ConfigError("needs exactly one of secret_env and secret_file", location=where)
    if env is not None:
        text = os.environ.get(env, "")
        source = f"environment variable {env}"
    else:
        source = f"file {file}"
        try:
            text = (path.parent / str(file)).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"cannot read the secret: {exc}", location=f"{where}.secret_file") from exc
    if len(text) < 16:
        raise ConfigError(f"the secret in {source} is missing or shorter than 16 characters", location=where)
    return text.encode("utf-8")


# -- what changed ----------------------------------------------------------


def record(db: sqlite3.Connection, service: "Service", view: RunView) -> None:
    """Update what is failing from the newest run of a series, and queue a notification for each change."""
    seed = "" if view.seed is None else str(view.seed)
    for c in view.contracts:
        if str(c.verdict) in BAD:
            known = _failing(db, view.experiment, c.id, c.owner)
            db.execute("INSERT OR IGNORE INTO failing (experiment, contract_id, owner, seed, run_id) VALUES (?, ?, ?, ?, ?)",
                       (view.experiment, c.id, c.owner, seed, view.run_id))
            if not known:
                _queue(db, service, "contract.failing", c.owner, view, c.id)
        elif c.verdict is Verdict.PASS:
            owners = [r["owner"] for r in db.execute(
                "SELECT owner FROM failing WHERE experiment = ? AND contract_id = ? AND seed = ?",
                (view.experiment, c.id, seed))]
            db.execute("DELETE FROM failing WHERE experiment = ? AND contract_id = ? AND seed = ?",
                       (view.experiment, c.id, seed))
            for owner in owners:
                if not _failing(db, view.experiment, c.id, owner):
                    _queue(db, service, "contract.recovered", owner, view, c.id)


def _failing(db: sqlite3.Connection, experiment: str, contract_id: str, owner: str) -> bool:
    return db.execute("SELECT 1 FROM failing WHERE experiment = ? AND contract_id = ? AND owner = ?",
                      (experiment, contract_id, owner)).fetchone() is not None


def _queue(db: sqlite3.Connection, service: "Service", event: str, owner: str, view: RunView, contract_id: str) -> None:
    c = next(c for c in view.contracts if c.id == contract_id)
    text = f"{c.id} {'started failing' if event == 'contract.failing' else 'passes again'} in {view.experiment}: {c.summary}"
    payload = json.dumps({
        "event": event, "text": text, "owner": owner, "contract_id": c.id, "severity": c.severity,
        "verdict": str(c.verdict), "summary": c.summary, "first_violation_ns": c.first_violation_ns,
        "experiment": view.experiment, "seed": view.seed, "run_id": view.run_id, "started_at": view.started_at,
        "url": service.public_url + url("runs", view.run_id)}, sort_keys=True)
    now = time.time()
    # An owner without a webhook still gets a row, so "nobody was told" is visible.
    db.execute("INSERT INTO deliveries (owner, event, experiment, contract_id, run_id, payload, status, due, created) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (owner, event, view.experiment, c.id, view.run_id, payload,
                "pending" if owner in service.webhooks else "no_webhook", now, now))


# -- sending ---------------------------------------------------------------

# The oldest waiting notification of each owner and contract: "failing" must not arrive after "recovered".
_NEXT = """
SELECT * FROM deliveries d WHERE status = 'pending' AND NOT EXISTS (
    SELECT 1 FROM deliveries e WHERE e.status = 'pending' AND e.id < d.id AND e.owner = d.owner
    AND e.experiment = d.experiment AND e.contract_id = d.contract_id)
ORDER BY due, id LIMIT 1
"""


def signature(secret: bytes, sent_at: str, body: bytes) -> str:
    """What a receiver recomputes. The time is signed too, so an old request cannot be replayed as new."""
    return "sha256=" + hmac.new(secret, sent_at.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()


class Sender(threading.Thread):
    """Sends waiting notifications, one at a time.

    ponytail: one thread, so a receiver that hangs delays the others by TIMEOUT_S
    per attempt; use a thread per owner if webhook_oldest_pending_seconds grows.
    """

    def __init__(self, service: "Service") -> None:
        super().__init__(name="crosslayer-webhooks", daemon=True)
        self._service = service
        self._wake = threading.Event()
        self._stopping = False
        self._opener = urllib.request.build_opener(NoRedirect)

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        """Finish the attempt in progress, so that its result is recorded, then end."""
        self._stopping = True
        self._wake.set()
        self.join(TIMEOUT_S + 5)

    def run(self) -> None:
        while not self._stopping:
            try:
                delay = self._step()
            except Exception as exc:  # noqa: BLE001 - this thread must outlive a locked database or a full disk
                print(f"webhooks: {type(exc).__name__}: {exc}", file=sys.stderr)
                delay = 5.0
            if delay > 0:
                self._wake.wait(min(delay, 60.0))
                self._wake.clear()

    def _step(self) -> float:
        """Send the next notification if it is due. Returns how long to wait before looking again."""
        with self._service.store.read() as db:
            job = db.execute(_NEXT).fetchone()
        if job is None:
            return 60.0
        if job["due"] > time.time():
            return float(job["due"]) - time.time()
        hook = self._service.webhooks.get(job["owner"])
        if hook is None:  # its webhook was removed from the configuration since
            self._finish(job, "no_webhook", None)
            return 0.0
        error = self._post(hook, job)
        attempts = job["attempts"] + 1
        if error is None:
            self._service.metrics.observe("webhook_delivery_seconds", time.time() - job["created"])
            self._finish(job, "delivered", None)
        elif attempts >= MAX_ATTEMPTS:
            self._finish(job, "dead", error)
        else:
            delay = min(self._service.retry_base_s * 3 ** (attempts - 1), MAX_DELAY_S)
            with self._service.store.write() as db:
                db.execute("UPDATE deliveries SET attempts = ?, due = ?, last_error = ? WHERE id = ?",
                           (attempts, time.time() + delay, error, job["id"]))
        self._service.metrics.count("webhook_attempts_total",
                                    outcome="delivered" if error is None else "dead" if attempts >= MAX_ATTEMPTS else "retry")
        return 0.0

    def _finish(self, job: sqlite3.Row, status: str, error: str | None) -> None:
        with self._service.store.write() as db:
            db.execute("UPDATE deliveries SET status = ?, attempts = attempts + ?, finished_at = ?, last_error = ? WHERE id = ?",
                       (status, status != "no_webhook", timestamp(), error, job["id"]))
            audit.append(db, "service", "notify", f"{job['event']} {job['contract_id']} in {job['experiment']} to {job['owner']}",
                         status + (f": {error}" if error else ""))

    def _post(self, hook: Webhook, job: sqlite3.Row) -> str | None:
        """One attempt. None if the receiver answered 2xx, else what went wrong, without the URL (it may be a secret)."""
        body = job["payload"].encode("utf-8")
        sent_at = str(int(time.time()))
        request = urllib.request.Request(hook.url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "crosslayer", "X-CrossLayer-Event": job["event"],
            "X-CrossLayer-Delivery": str(job["id"]), "X-CrossLayer-Timestamp": sent_at,
            "X-CrossLayer-Signature": signature(hook.secret, sent_at, body)})
        try:
            with self._opener.open(request, timeout=TIMEOUT_S):
                return None
        except urllib.error.HTTPError as exc:
            exc.close()
            return f"HTTP {exc.code}" + (" (redirects are not followed)" if 300 <= exc.code < 400 else "")
        except (OSError, ValueError) as exc:  # URLError, timeouts and TLS failures are OSErrors
            reason = getattr(exc, "reason", exc)
            return type(reason).__name__
        except Exception as exc:  # noqa: BLE001 - http.client raises its own family for a garbled answer
            return type(exc).__name__


# -- API -------------------------------------------------------------------


def deliveries(service: "Service", status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    with service.store.read() as db:
        rows = db.execute("SELECT id, owner, event, experiment, contract_id, run_id, status, attempts, finished_at, last_error "
                          "FROM deliveries WHERE ? IS NULL OR status = ? ORDER BY id DESC LIMIT ?", (status, status, limit))
        return [dict(r) for r in rows]


def list_deliveries(service: "Service", request: Request) -> Response:
    return json_response({"deliveries": deliveries(service, request.query.get("status"), request.number("limit", 100, 1000))})


def retry_delivery(service: "Service", request: Request) -> Response:
    number = request.params["id"]
    with service.store.write() as db:
        done = db.execute("UPDATE deliveries SET status = 'pending', attempts = 0, due = ?, finished_at = NULL "
                          "WHERE CAST(id AS TEXT) = ? AND status IN ('dead', 'no_webhook')", (time.time(), number)).rowcount
        if done:
            audit.append(db, request.who.actor, "notify.retry", f"delivery {number}")
    if not done:
        raise HttpError(404, "not_found", "no dead or unsent notification has that number")
    service.sender.wake()
    return json_response({"id": int(number), "status": "pending"})


ROUTES = (
    Route("GET", "/api/v1/deliveries", Role.ADMIN, list_deliveries),
    Route("POST", "/api/v1/deliveries/{id}/retry", Role.ADMIN, retry_delivery),
)
