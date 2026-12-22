"""The contract registry: nothing becomes active until every team it affects agrees.

A contract file is published under a name. Its first version and every change
to it is a *proposal*: the difference from the active version, as
``diff_contracts`` reports it. The teams that must approve are the owners of
the changed contracts, including the previous owner of one that changes hands
(otherwise a team could take over a contract and then approve that itself).
When the last approval arrives the document becomes the next version. Versions
never change, and a proposal made against an older version cannot be approved,
because its reviewers saw a different comparison.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import yaml

from crosslayer.core.contracts.loader import ensure_unique_ids, parse_contracts_document
from crosslayer.core.contracts.model import BoundaryContract
from crosslayer.core.contracts.versioning import METADATA_FIELDS, SEMANTIC_FIELDS, changed_fields, diff_contracts
from crosslayer.core.errors import ConfigError
from crosslayer.core.yamlio import SAFE_LOADER, load_yaml
from crosslayer.service import audit
from crosslayer.service.auth import Principal, Role
from crosslayer.service.store import timestamp
from crosslayer.core.artifacts.view import RunView
from crosslayer.service.web import HttpError, Request, Response, Route, json_response

if TYPE_CHECKING:
    from crosslayer.service.server import Service

DOCUMENT_LIMIT = 1024 * 1024
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MAX_NODES = 200_000
_MAX_DEPTH = 50


def _check_depth(text: str) -> None:
    """Refuse deep nesting before building anything: libyaml's composer recurses in
    C, so ``[`` a few thousand times would end the whole process, not the request."""
    depth = 0
    for event in yaml.parse(text, Loader=SAFE_LOADER):
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
        if depth > _MAX_DEPTH:
            raise HttpError(422, "bad_contracts", f"the document nests deeper than {_MAX_DEPTH} levels")


def _check_size(doc: Any) -> None:
    """Refuse a document that is small as text but vast once its YAML aliases are followed."""
    waiting, seen = [doc], 0
    while waiting:
        node = waiting.pop()
        seen += 1
        if seen > _MAX_NODES:
            raise HttpError(422, "bad_contracts", f"the document expands to more than {_MAX_NODES} values")
        if isinstance(node, dict):
            waiting.extend(node.keys())
            waiting.extend(node.values())
        elif isinstance(node, list):
            waiting.extend(node)
        elif not isinstance(node, (str, int, float, type(None))):
            raise HttpError(422, "bad_contracts", f"quote {str(node)[:40]!r}: YAML reads it as a {type(node).__name__}")


@lru_cache(maxsize=64)
def parse_document(name: str, text: str) -> list[BoundaryContract]:
    try:
        _check_depth(text)
        doc = load_yaml(text)
        _check_size(doc)
        contracts = parse_contracts_document(doc, name)
        ensure_unique_ids(contracts)
        return contracts
    except (ConfigError, yaml.YAMLError, RecursionError, ValueError) as exc:
        raise HttpError(422, "bad_contracts", str(exc) or type(exc).__name__) from exc


def _active(db: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM contract_versions WHERE name = ? ORDER BY version DESC LIMIT 1", (name,)).fetchone()
    return row


def _all_active(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(db.execute("SELECT v.* FROM contract_versions v WHERE version = "
                           "(SELECT max(version) FROM contract_versions w WHERE w.name = v.name) ORDER BY name"))


def _refuse_foreign_ids(db: sqlite3.Connection, name: str, contracts: list[BoundaryContract]) -> None:
    """One id must mean one contract across the registry, or histories and approvals would mix two."""
    ids = {c.id for c in contracts}
    for row in _all_active(db):
        if row["name"] != name and (taken := sorted(ids & {c.id for c in parse_document(row["name"], row["document"])})):
            raise HttpError(409, "id_taken", f"contract ids already active in {row['name']!r}: {', '.join(taken[:5])}")


def propose(service: "Service", request: Request) -> Response:
    name, who = request.params["name"], request.who
    if not _NAME.match(name):
        raise HttpError(422, "bad_name", "a registry name is 1 to 64 lowercase letters, digits, '.', '_' or '-'")
    try:
        text = request.body(DOCUMENT_LIMIT).decode("utf-8")
    except UnicodeDecodeError:
        raise HttpError(422, "bad_contracts", "the document is not UTF-8") from None
    contracts = parse_document(name, text)
    with service.store.write() as db:
        active = _active(db, name)
        changes = diff_contracts(parse_document(name, active["document"]) if active else [], contracts)
        if not changes:
            raise HttpError(409, "no_change", "the document has the same contracts as the active version")
        if problems := [f"{c.contract_id}: {c.problem}" for c in changes if c.problem]:
            raise HttpError(422, "unversioned_change", "; ".join(problems))
        _refuse_foreign_ids(db, name, contracts)
        again = db.execute("SELECT id FROM proposals WHERE name = ? AND status = 'open' AND author = ? AND document = ? AND base_version = ?",
                           (name, who.name, text, active["version"] if active else 0)).fetchone()
        if again is not None:  # a client that lost the first answer asks again
            return json_response(proposal(db, str(again["id"])))
        required = sorted({t for c in changes for t in (c.owner, c.previous_owner) if t})
        summary = [{"contract_id": c.contract_id, "owner": c.owner, "previous_owner": c.previous_owner, "kind": c.kind,
                    "text": c.describe()} for c in changes]
        number = db.execute(
            "INSERT INTO proposals (name, document, base_version, author, author_token, created_at, status, changes, required) "
            "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (name, text, active["version"] if active else 0, who.name, who.token_id, timestamp(),
             json.dumps(summary), json.dumps(required))).lastrowid
        audit.append(db, who.actor, "contracts.propose", f"{name} proposal {number}", f"needs {', '.join(required)}")
        doc = proposal(db, str(number))
    return json_response(doc, 201)


def proposal(db: sqlite3.Connection, number: str) -> dict[str, Any]:
    row = db.execute("SELECT * FROM proposals WHERE CAST(id AS TEXT) = ?", (number,)).fetchone()
    if row is None:
        raise HttpError(404, "not_found", "no such proposal")
    approvals = [dict(a) for a in db.execute("SELECT team, actor, at FROM approvals WHERE proposal_id = ? ORDER BY at", (row["id"],))]
    doc = {k: row[k] for k in ("id", "name", "base_version", "author", "created_at", "status", "decided_at", "decided_by")}
    doc["changes"], doc["required"] = json.loads(row["changes"]), json.loads(row["required"])
    doc["approvals"] = approvals
    doc["waiting_for"] = sorted(set(doc["required"]) - {a["team"] for a in approvals}) if row["status"] == "open" else []
    return doc


def why_not(doc: dict[str, Any], who: Principal, author_token: str) -> str | None:
    """Why this person cannot decide on this proposal, or None if they can."""
    if doc["status"] != "open":
        return f"the proposal is {doc['status']}, not open"
    if who.role < Role.REVIEWER:
        return "approving needs the reviewer role"
    if who.team is None:
        return "approving needs a token of one of the teams it affects; this one has no team"
    if who.team not in doc["required"]:
        return f"no contract of team {who.team!r} is affected"
    if who.name == doc["author"] or who.token_id == author_token:
        return "nobody approves their own proposal"
    if who.team not in doc["waiting_for"]:
        return f"team {who.team!r} has already approved"
    return None


def decide(service: "Service", number: str, who: Principal, approve: bool) -> dict[str, Any]:
    """Approve for the caller's team (activating the document if that was the last one), or reject."""
    with service.store.write() as db:
        doc = proposal(db, number)
        row = db.execute("SELECT document, author_token FROM proposals WHERE id = ?", (doc["id"],)).fetchone()
        if reason := why_not(doc, who, row["author_token"]):
            raise HttpError(403 if doc["status"] == "open" else 409, "cannot_decide", reason)
        label = f"{doc['name']} proposal {doc['id']}"
        if not approve:
            _close(db, doc["id"], "rejected", who.actor)
            audit.append(db, who.actor, "contracts.reject", label, f"for {who.team}")
        else:
            db.execute("INSERT INTO approvals (proposal_id, team, actor, at) VALUES (?, ?, ?, ?)",
                       (doc["id"], who.team, who.actor, timestamp()))
            audit.append(db, who.actor, "contracts.approve", label, f"for {who.team}")
            if doc["waiting_for"] == [who.team]:
                _activate(db, doc, row["document"], who.actor)
        return proposal(db, number)


def _close(db: sqlite3.Connection, number: int, status: str, actor: str) -> None:
    db.execute("UPDATE proposals SET status = ?, decided_at = ?, decided_by = ? WHERE id = ?",
               (status, timestamp(), actor, number))


def _activate(db: sqlite3.Connection, doc: dict[str, Any], text: str, actor: str) -> None:
    contracts = parse_document(doc["name"], text)
    _refuse_foreign_ids(db, doc["name"], contracts)  # another name may have taken an id since it was proposed
    version = doc["base_version"] + 1  # still the newest: other open proposals are closed below, in this transaction
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    db.execute("INSERT INTO contract_versions (name, version, document, sha256, proposal_id, activated_at) VALUES (?, ?, ?, ?, ?, ?)",
               (doc["name"], version, text, digest, doc["id"], timestamp()))
    _close(db, doc["id"], "active", actor)
    audit.append(db, "service", "contracts.activate", f"{doc['name']} version {version} sha256:{digest}", f"proposal {doc['id']}")
    for other in db.execute("SELECT id FROM proposals WHERE name = ? AND status = 'open'", (doc["name"],)).fetchall():
        _close(db, other["id"], "outdated", "service")
        audit.append(db, "service", "contracts.outdate", f"{doc['name']} proposal {other['id']}", f"version {version} is active")


def drift(db: sqlite3.Connection, view: RunView) -> dict[str, str]:
    """Contracts this run checked that differ from the approved ones: contract id -> what differs.

    Without this, anyone could loosen a contract in their own checkout and pass.
    """
    approved = {c.id: c for row in _all_active(db) for c in parse_document(row["name"], row["document"])}
    differs = {}
    for c in view.contracts:
        if (active := approved.get(c.id)) is None:
            continue
        fields = ["unreadable definition"] if c.parsed is None else [
            *changed_fields(active, c.parsed, (*SEMANTIC_FIELDS, *METADATA_FIELDS)), *(["owner"] if active.owner != c.owner else [])]
        if fields:
            differs[c.id] = f"{', '.join(fields)} (run v{c.version}, approved v{active.version})"
    return differs


# -- reading ---------------------------------------------------------------


def catalog(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every name with its active version (None before the first approval) and its open proposals."""
    names: dict[str, dict[str, Any]] = {
        row["name"]: {"name": row["name"], "version": row["version"], "activated_at": row["activated_at"],
                      "sha256": row["sha256"], "owners": sorted({c.owner for c in parse_document(row["name"], row["document"])}),
                      "open_proposals": []}
        for row in _all_active(db)}
    for row in db.execute("SELECT id, name FROM proposals WHERE status = 'open' ORDER BY id"):
        entry = names.setdefault(row["name"], {"name": row["name"], "version": None, "activated_at": None, "sha256": None,
                                               "owners": [], "open_proposals": []})
        entry["open_proposals"].append(row["id"])
    return [names[n] for n in sorted(names)]


def version_document(db: sqlite3.Connection, name: str, version: str) -> dict[str, Any]:
    row = _active(db, name) if version == "active" else db.execute(
        "SELECT * FROM contract_versions WHERE name = ? AND CAST(version AS TEXT) = ?", (name, version)).fetchone()
    if row is None:
        raise HttpError(404, "not_found", f"{name!r} has no such approved version")
    return {k: row[k] for k in ("name", "version", "sha256", "proposal_id", "activated_at", "document")}


def list_registry(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        return json_response({"registry": catalog(db)})


def show_version(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        return json_response(version_document(db, request.params["name"], request.params["version"]))


def show_proposal(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        return json_response(proposal(db, request.params["id"]))


def approve(service: "Service", request: Request) -> Response:
    return json_response(decide(service, request.params["id"], request.who, True))


def reject(service: "Service", request: Request) -> Response:
    return json_response(decide(service, request.params["id"], request.who, False))


ROUTES = (
    Route("GET", "/api/v1/registry", Role.VIEWER, list_registry),
    Route("GET", "/api/v1/registry/{name}/versions/{version}", Role.VIEWER, show_version),
    Route("POST", "/api/v1/registry/{name}/proposals", Role.UPLOADER, propose),
    Route("GET", "/api/v1/proposals/{id}", Role.VIEWER, show_proposal),
    Route("POST", "/api/v1/proposals/{id}/approve", Role.REVIEWER, approve),
    Route("POST", "/api/v1/proposals/{id}/reject", Role.REVIEWER, reject),
)
