"""Reading runs: who may see which, the latest state of each experiment, one run, two runs side by side.

A token with a team sees the runs that team uploaded and the runs in which it
owns a contract; a token without one sees all. A run someone may not see is
reported exactly like one that does not exist.
"""

from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crosslayer.core.artifacts.export import export_bundle
from crosslayer.core.artifacts.first_failure import first_failure
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.compare import Comparison, compare_bundles, explain_comparison
from crosslayer.core.results.dashboard import HISTORY, failing_by_owner
from crosslayer.core.results.index import parse_since
from crosslayer.core.results.regressions import BAD
from crosslayer.core.verdict import Verdict
from crosslayer.service import registry
from crosslayer.service.auth import Principal, Role
from crosslayer.service.store import run_rows
from crosslayer.core.artifacts.view import RunView, stored_view
from crosslayer.service.web import HttpError, Request, Response, Route, json_response, url

if TYPE_CHECKING:
    from crosslayer.service.server import Service


def visible(db: sqlite3.Connection, who: Principal) -> set[str]:
    """Run ids this person may see. Only runs with a ``bundles`` row count as stored."""
    sql, args = ("SELECT run_id FROM bundles", ()) if who.team is None else (
        "SELECT b.run_id FROM bundles b JOIN run_teams t ON t.run_id = b.run_id WHERE t.team = ?", (who.team,))
    return {row[0] for row in db.execute(sql, args)}


def list_rows(service: "Service", who: Principal) -> list[dict[str, Any]]:
    # ponytail: reads every run's identity per call (10k runs: see docs/service.md); page in SQL if that grows
    with service.store.read() as db, service.store.index() as index:
        allowed = visible(db, who)
        return [r for r in run_rows(index) if r["run_id"] in allowed]


def find(service: "Service", who: Principal, run_id: str) -> tuple[Path, sqlite3.Row]:
    """The stored bundle's directory and record."""
    with service.store.read() as db:
        row = db.execute("SELECT * FROM bundles WHERE run_id = ?", (run_id,)).fetchone()
        if row is None or (who.team is not None and db.execute(
                "SELECT 1 FROM run_teams WHERE team = ? AND run_id = ?", (who.team, run_id)).fetchone() is None):
            raise HttpError(404, "not_found", "no such run")
    return service.store.bundle_dir(row["digest"]), row


def latest_series(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str | None]]:
    """The newest run of each experiment and seed, with the run before it. ``rows`` are newest first."""
    series: dict[tuple[str, int | None], list[dict[str, Any]]] = {}
    for row in rows:
        series.setdefault((row["experiment"], row["seed"]), []).append(row)
    ordered = sorted(series.items(), key=lambda kv: (kv[0][0], kv[0][1] is None, kv[0][1] or 0))
    return [(s[0], s[1]["run_id"] if len(s) > 1 else None) for _, s in ordered]


def overview(service: "Service", who: Principal) -> dict[str, Any]:
    """Latest verdict per experiment, and what fails in those runs by owner, since when."""
    rows = list_rows(service, who)
    series = latest_series(rows)
    seen = {r["run_id"] for r in rows}
    with service.store.index() as index:
        latest = [run for row, _ in series if (run := index.run(row["run_id"])) is not None]
        owners = failing_by_owner(latest)
        for items in owners.values():
            for item in items:
                history = [h for h in index.history(item["contract_id"], experiment=item["experiment"])
                           if h["seed"] == item["seed"] and h["run_id"] in seen]
                streak = []
                for h in history:
                    if h["verdict"] not in BAD:
                        break
                    streak.append(h)
                item["since_run"], item["since"], item["runs_failing"] = streak[-1]["run_id"], streak[-1]["started_at"], len(streak)
    verdicts: dict[tuple[str, int | None], list[str]] = {}
    for row in reversed(rows):  # oldest first
        verdicts.setdefault((row["experiment"], row["seed"]), []).append(row["verdict"])
    return {"experiments": [{**row, "previous_run": previous, "history": verdicts[(row["experiment"], row["seed"])][-HISTORY:]}
                            for row, previous in series],
            "failing": [{"owner": owner, "contracts": items} for owner, items in owners.items()]}


def compare(service: "Service", who: Principal, base: str, candidate: str) -> Comparison:
    before, after = find(service, who, base)[0], find(service, who, candidate)[0]
    comparison = compare_bundles(before, after)
    explain_comparison(comparison, before, after)
    return comparison


def history(service: "Service", who: Principal, contract_id: str, limit: int) -> list[dict[str, Any]]:
    """One contract's results in the runs this person may see, newest first; 404 if there are none."""
    with service.store.read() as db, service.store.index() as index:
        allowed = visible(db, who)
        rows = [r for r in index.history(contract_id) if r["run_id"] in allowed]
    if not rows:
        raise HttpError(404, "not_found", "no run has a contract with that id")
    return rows[:limit]


def filtered(service: "Service", request: Request) -> list[dict[str, Any]]:
    """Runs matching the query string: ``experiment``, ``verdict``, ``since`` and ``limit``."""
    want = request.query
    if (verdict := want.get("verdict")) and verdict not in {v.value for v in Verdict}:
        raise HttpError(400, "bad_query", f"verdict must be one of: {', '.join(v.value for v in Verdict)}")
    try:
        since = parse_since(want["since"]) if want.get("since") else ""
    except (ConfigError, OverflowError):
        raise HttpError(400, "bad_query", "since must be YYYY-MM-DD or an ISO date-time") from None
    rows = [r for r in list_rows(service, request.who)
            if want.get("experiment") in (None, "", r["experiment"]) and (not verdict or r["verdict"] == verdict)
            and r["started_at"] >= since]
    return rows[:request.number("limit", 50, 1000)]


# -- API -------------------------------------------------------------------


def _contract_doc(view: RunView, differs: dict[str, str]) -> list[dict[str, Any]]:
    return [{"contract_id": c.id, "owner": c.owner, "severity": c.severity, "version": c.version, "verdict": c.verdict,
             "summary": c.summary, "violations": len(c.violations), "first_violation_ns": c.first_violation_ns,
             "differs_from_approved": differs.get(c.id)} for c in view.contracts]


def api_overview(service: "Service", request: Request) -> Response:
    return json_response(overview(service, request.who))


def api_runs(service: "Service", request: Request) -> Response:
    return json_response({"runs": filtered(service, request)})


def api_run(service: "Service", request: Request) -> Response:
    bundle, row = find(service, request.who, request.params["run_id"])
    view = stored_view(bundle)
    with service.store.read() as db:
        differs = registry.drift(db, view)
    return json_response({
        "run_id": view.run_id, "experiment": view.experiment, "seed": view.seed, "verdict": view.verdict,
        "started_at": view.started_at, "config_hash": view.config_hash, "digest": f"sha256:{row['digest']}",
        "uploaded_by": row["uploaded_by"], "uploaded_at": row["uploaded_at"], "url": service.public_url + url("runs", view.run_id),
        "contracts": _contract_doc(view, differs), "first_failure": first_failure(bundle),
        "suspects": [{"subsystem": s.subsystem, "interface": s.interface, "probability": s.probability} for s in view.suspects]})


def download(service: "Service", request: Request) -> Response:
    """The bundle as ``crosslayer export`` writes it, hashes checked again on the way out."""
    bundle, row = find(service, request.who, request.params["run_id"])
    target = service.store.staging / f"{secrets.token_hex(6)}.zip"
    export_bundle(bundle, target, verify=False)
    return Response(file=target, content_type="application/zip",
                    headers=[("Content-Disposition", f'attachment; filename="{row["run_id"]}.zip"')])


def api_compare(service: "Service", request: Request) -> Response:
    base, candidate = request.query.get("base", ""), request.query.get("candidate", "")
    comparison = compare(service, request.who, base, candidate)
    doc = comparison.to_dict()
    return json_response(doc)


def api_history(service: "Service", request: Request) -> Response:
    limit = request.number("limit", 100, 1000)
    return json_response({"results": history(service, request.who, request.params["contract_id"], limit)})


ROUTES = (
    Route("GET", "/api/v1/overview", Role.VIEWER, api_overview),
    Route("GET", "/api/v1/runs", Role.VIEWER, api_runs),
    Route("GET", "/api/v1/runs/{run_id}", Role.VIEWER, api_run),
    Route("GET", "/api/v1/runs/{run_id}/bundle", Role.VIEWER, download),
    Route("GET", "/api/v1/compare", Role.VIEWER, api_compare),
    Route("GET", "/api/v1/contracts/{contract_id}/history", Role.VIEWER, api_history),
)
