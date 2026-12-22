"""The web pages: plain HTML from the server, no script, readable without the pictures.

Everything shown came from an upload or a form, so nothing reaches a page
except through :func:`h` (escaping) or :func:`url` (percent-encoding). The
content security policy the server sends would also stop a script or an outside
resource that slipped through.
"""

from __future__ import annotations

import difflib
import hashlib
import secrets
from html import escape
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Iterable, Sequence
from urllib.parse import quote, urlencode

from crosslayer.core.artifacts.first_failure import first_failure, raw_lines
from crosslayer.service import audit, registry, runs
from crosslayer.service.auth import SESSION_HOURS, Denied, Principal, Role, check_token, close_session, open_session
from crosslayer.service.drawing import edges, graph_svg, timeline, timeline_svg
from crosslayer.service.notify import deliveries
from crosslayer.service.style import CSS
from crosslayer.service.view import ContractView, RunView, stored_view
from crosslayer.service.web import HttpError, Request, Response, Route, local_path, redirect, url

if TYPE_CHECKING:
    from crosslayer.service.server import Service

_STYLE_URL = "/style.css?" + hashlib.sha256(CSS.encode("utf-8")).hexdigest()[:12]  # so browsers fetch a changed sheet at once
SESSION_COOKIE = "crosslayer_session"
LOGIN_COOKIE = "crosslayer_login"
FINDINGS_SHOWN = 10
CONTEXT_LINES = 20
_SYMBOLS = {"pass": "✓", "fail": "✕", "error": "!", "inconclusive": "?", "skipped": "–"}
_NAV = (("/", "Overview", Role.VIEWER), ("/runs", "Runs", Role.VIEWER), ("/registry", "Contracts", Role.VIEWER),
        ("/audit", "Audit", Role.ADMIN), ("/notifications", "Notifications", Role.ADMIN))


def h(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


def link(href: str, text: Any) -> str:
    return f'<a href="{h(href)}">{h(text)}</a>'


def verdict(value: Any) -> str:
    text = str(value)
    return f'<span class="verdict v-{h(text)}"><span aria-hidden="true">{_SYMBOLS.get(text, "?")}</span> {h(text)}</span>'


def table(label: str, headers: Sequence[str], rows: Iterable[Sequence[str]], empty: str, ids: Sequence[str] = ()) -> str:
    """Cells are ready HTML; ``ids`` make rows link targets. The wrapper takes focus, so a wide table scrolls from the keyboard."""
    marks = [f' id="{h(i)}"' for i in ids]
    body = "".join(f"<tr{marks[n] if marks else ''}>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for n, row in enumerate(rows))
    if not body:
        return f'<p class="muted">{h(empty)}</p>'
    head = "".join(f'<th scope="col">{h(t)}</th>' for t in headers)
    return (f'<div class="scroll" tabindex="0" role="region" aria-label="{h(label)}"><table><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def page(title: str, body: str, who: Principal | None = None, csrf: str = "", here: str = "", status: int = 200) -> Response:
    nav = ""
    if who is not None:
        current = ' aria-current="page"'
        items = "".join(f'<li><a href="{path}"{current if path == here else ""}>{label}</a></li>'
                        for path, label, role in _NAV if who.role >= role)
        scope = f", team {h(who.team)}" if who.team else ""
        nav = (f'<nav aria-label="Main"><ul>{items}</ul></nav><form method="post" action="/logout" class="who">'
               f'<input type="hidden" name="csrf" value="{h(csrf)}"><span>{h(who.name)} ({who.role.name.lower()}{scope})</span> '
               '<button type="submit">Log out</button></form>')
    html = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{h(title)} · CrossLayer</title><link rel="stylesheet" href="{_STYLE_URL}"></head><body>'
            f'<a class="skip" href="#main">Skip to content</a><header><span class="brand">CrossLayer</span>{nav}</header>'
            f'<main id="main"><h1>{h(title)}</h1>{body}</main></body></html>\n')
    return Response(html.encode("utf-8", "replace"), status)


def _page(request: Request, title: str, body: str, here: str = "") -> Response:
    return page(title, body, request.who, request.csrf, here)


def error_page(status: int, message: str, who: Principal | None, csrf: str) -> Response:
    title = {400: "Bad request", 403: "Not allowed", 404: "Not found", 409: "Conflict"}.get(status, f"Error {status}")
    return page(title, f"<p>{h(message)}</p><p>{link('/', 'Back to the overview')}</p>", who, csrf, status=status)


def _when(text: str | None) -> str:
    return h(text[:19].replace("T", " ") + " UTC") if text else "–"


def _run_link(run_id: str) -> str:
    return link(url("runs", run_id), run_id)


def _contract_link(contract_id: str) -> str:
    return link(url("contracts", contract_id), contract_id)


def _seed(seed: Any) -> str:
    return "–" if seed is None else h(seed)


def _ms(ns: int | None, start: int = 0) -> str:
    return "–" if ns is None else f"{(ns - start) / 1e6:.3f}&nbsp;ms"


# -- login -----------------------------------------------------------------


def style(service: "Service", request: Request) -> Response:
    return Response(CSS.encode("utf-8"), content_type="text/css; charset=utf-8", headers=[("Cache-Control", "public, max-age=86400")])


def cookie(service: "Service", name: str, value: str, max_age: int) -> tuple[str, str]:
    # Lax, not Strict: a link to a run in a chat message must arrive with the session. Every POST also needs a CSRF token.
    secure = "; Secure" if service.public_url.startswith("https:") else ""
    return "Set-Cookie", f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"


def login_form(service: "Service", request: Request, message: str = "", status: int = 200) -> Response:
    """No session exists yet to hold a CSRF token, so the form repeats a cookie that another site cannot read."""
    token = secrets.token_urlsafe(32)
    target = local_path(request.form.get("next") or request.query.get("next") or "/")
    alert = f'<p class="alert" role="alert">{h(message)}</p>' if message else ""
    response = page("Log in", f'{alert}<form method="post" action="/login" class="stack">'
                    f'<input type="hidden" name="csrf" value="{token}"><input type="hidden" name="next" value="{h(target)}">'
                    '<label for="token">Access token</label>'
                    '<input id="token" name="token" type="password" autocomplete="current-password" required aria-describedby="hint">'
                    '<p id="hint" class="muted">An administrator makes one with <code>crosslayer token create</code>.</p>'
                    '<button type="submit">Log in</button></form>', status=status)
    response.headers.append(cookie(service, LOGIN_COOKIE, token, 3600))
    return response


def login(service: "Service", request: Request) -> Response:
    try:
        with service.store.write() as db:
            who = check_token(db, request.form.get("token", "").strip())
            value = open_session(db, who)
            audit.append(db, who.actor, "login", "web session")
    except Denied as exc:
        service.refused(exc, "login")
        return login_form(service, request, "That token is not valid. It may have expired or been revoked.", 401)
    response = redirect(local_path(request.form.get("next", "/")))
    response.headers += [cookie(service, SESSION_COOKIE, value, SESSION_HOURS * 3600), cookie(service, LOGIN_COOKIE, "", 0)]
    return response


def logout(service: "Service", request: Request) -> Response:
    with service.store.write() as db:
        close_session(db, request.cookies[SESSION_COOKIE])
        audit.append(db, request.who.actor, "logout", "web session")
    response = redirect("/login")
    response.headers.append(cookie(service, SESSION_COOKIE, "", 0))
    return response


# -- runs ------------------------------------------------------------------


def show_overview(service: "Service", request: Request) -> Response:
    data = runs.overview(service, request.who)
    series = data["experiments"]
    failing = sum(r["verdict"] in ("fail", "error") for r in series)
    parts = [f"<p>{len(series)} experiment series, {failing} failing in the latest run.</p><h2>Failing contracts by owner</h2>"]
    if not data["failing"]:
        parts.append('<p class="muted">No contract fails in the latest runs.</p>')
    for group in data["failing"]:
        parts.append(f"<h3>{h(group['owner'])}</h3>" + table(
            f"Failing contracts of {group['owner']}", ("Contract", "Verdict", "Severity", "Experiment", "Seed", "Failing since", "Runs", "Summary"),
            [(_contract_link(c["contract_id"]), verdict(c["verdict"]), h(c["severity"]), h(c["experiment"]), _seed(c["seed"]),
              f"{_when(c['since'])}<br>{_run_link(c['since_run'])}", str(c["runs_failing"]), h(c["summary"])) for c in group["contracts"]], ""))
    rows = []
    for r in series:
        diff = (link("/compare?" + urlencode({"base": r["previous_run"], "candidate": r["run_id"]}), "compare with the run before")
                if r["previous_run"] else "–")
        rows.append((link("/runs?" + urlencode({"experiment": r["experiment"]}), r["experiment"]), _seed(r["seed"]), verdict(r["verdict"]),
                     _when(r["started_at"]), _run_link(r["run_id"]), diff))
    parts.append("<h2>Latest run of each experiment</h2>" + table(
        "Latest run of each experiment", ("Experiment", "Seed", "Verdict", "Started", "Run", "Change"), rows,
        "No runs yet. Upload one with crosslayer push."))
    return _page(request, "Overview", "".join(parts), "/")


def show_runs(service: "Service", request: Request) -> Response:
    want = request.query.get("verdict", "")
    options = "".join(f'<option value="{v}"{" selected" if v == want else ""}>{v or "any"}</option>' for v in ("", *_SYMBOLS))
    form = ('<form method="get" action="/runs" class="filters"><label for="experiment">Experiment</label>'
            f'<input id="experiment" name="experiment" value="{h(request.query.get("experiment", ""))}">'
            f'<label for="verdict">Verdict</label><select id="verdict" name="verdict">{options}</select>'
            f'<label for="since">Since</label><input id="since" name="since" type="date" value="{h(request.query.get("since", ""))}">'
            '<button type="submit">Filter</button></form>')
    rows = [(_run_link(r["run_id"]), h(r["experiment"]), _seed(r["seed"]), verdict(r["verdict"]), _when(r["started_at"]), h(r["event_count"]))
            for r in runs.filtered(service, request)]
    compare = ('<h2>Compare two runs</h2><form method="get" action="/compare" class="filters"><label for="base">Base run</label>'
               '<input id="base" name="base" required><label for="candidate">Candidate run</label><input id="candidate" name="candidate" required>'
               '<button type="submit">Compare</button></form>')
    return _page(request, "Runs", form + table("Runs", ("Run", "Experiment", "Seed", "Verdict", "Started", "Events"), rows, "No runs match.")
                 + f'<p class="muted">Newest {len(rows)} shown.</p>' + compare, "/runs")


def _raw_link(run_id: str, view: RunView, ref: str | None) -> str:
    """A link to the raw line, if the reference names a file the bundle really has."""
    path, _, line = (ref or "").partition("#L")
    if path not in view.files:
        return f"<code>{h(ref)}</code>" if ref else "–"
    number = int(line) if line.isascii() and line.isdigit() and len(line) < 13 else 1
    return f'<a href="{h(raw_url(run_id, path, number))}#L{number}"><code>{h(ref)}</code></a>'


def raw_url(run_id: str, path: str, line: int) -> str:
    return f"{url('runs', run_id)}/raw/{quote(path)}?line={line}"


def _first_failure(run_id: str, view: RunView, failure: dict[str, Any] | None) -> str:
    if failure is None:
        return ""
    raw = f"<pre>{h(failure['raw_line'])}</pre>" if failure["raw_line"] is not None else ""
    pairs = table("Observed and reference values", ("Field", "Observed", "Reference", "Match"),
                  [(f"<code>{h(p['field'])}</code>", h(p["observed"]), h(p["reference"]), "yes" if p["match"] else "<strong>differs</strong>")
                   for p in failure["pairs"][:50]], "") if failure["pairs"] else ""
    return (f"<h2>First failure</h2><p>{_contract_link(failure['contract_id'])}: {h(failure['message'])}</p>"
            f"<p>Event <code>{h(failure['event_id'])}</code> ({h(failure['event_type'])}, {h(failure['subsystem'])}), "
            f"from {_raw_link(run_id, view, failure['raw_artifact_ref'])}</p>{raw}{pairs}")


def _suspects(view: RunView) -> str:
    status, reason = view.localization
    rows = [(str(i), f"<code>{h(s.subsystem)}</code>", h(s.interface or "–"), f"{s.probability:.0%}",
             "<br>".join(f'<a href="#{h(_anchor(cid))}">{h(cid)}</a>, {h(role)}' for cid, role in s.evidence[:FINDINGS_SHOWN]))
            for i, s in enumerate(view.suspects[:5], start=1)]
    if not rows:
        return ""
    return (f'<h2>Where the fault likely started</h2><p>Status: <strong>{h(status)}</strong>{": " + h(reason) if reason else ""}. '
            "A ranking to act on, not a proof.</p>"
            + table("Suspects", ("Rank", "Subsystem", "Interface", "Probability", "Failing contracts that point here"), rows, ""))


def _anchor(contract_id: str) -> str:
    return "contract-" + quote(contract_id, safe="")


def _timeline(view: RunView, bundle: Any) -> str:
    t = timeline(bundle)
    if t is None:
        return ""
    notes = "Darker means more events."
    if t.other_lanes:
        notes += f" {t.other_lanes} quieter subsystem(s) are not drawn."
    marks = table("Violations in time order", ("No.", "Time", "Subsystem", "Contract", "Violation", "Evidence"),
                  [(str(m.number), _ms(m.timestamp_ns, t.start_ns), f"<code>{h(m.subsystem)}</code>", _contract_link(m.contract_id),
                    h(m.message), _raw_link(view.run_id, view, m.ref)) for m in t.marks], "No violations.")
    if t.unshown_marks:
        marks += f'<p class="muted">{t.unshown_marks} later violation(s) are not listed; see contracts.json in the bundle.</p>'
    lanes = table("Events per subsystem", ("Subsystem", "Events"), [(f"<code>{h(lane)}</code>", str(n)) for lane, n in t.lanes], "")
    return (f"<h2>Timeline</h2><p class=\"muted\">Time since the first event. {h(notes)} ✕ marks a violation, numbered as in the table.</p>"
            f'<figure>{timeline_svg(t)}</figure><h3>Violations in time order</h3>{marks}'
            f"<details><summary>Events per subsystem</summary>{lanes}</details>")


def _graph(view: RunView) -> str:
    nodes, links, failing = edges(view)
    if not nodes:
        return ""
    svg = graph_svg(view)
    figure = f"<figure>{svg}</figure>" if svg else '<p class="muted">Too large to draw; the table has every boundary.</p>'
    rows = [(f"<code>{h(e.source)}</code>", f"<code>{h(e.destination)}</code>", h(e.name),
             ", ".join(_contract_link(c) for c in failing.get((e.source, e.destination), [])) or "–") for e in links[:500]]
    return ("<h2>System graph</h2><p class=\"muted\">Solid arrows are interfaces the adapter declares, dashed ones are boundaries only a "
            f"contract names, and thick red ones have a failing contract.</p>{figure}<details><summary>Boundaries</summary>"
            + table("Boundaries", ("From", "To", "Name", "Failing contracts"), rows, "None declared.") + "</details>")


def _contracts(view: RunView, differs: dict[str, str]) -> str:
    order = ["fail", "error", "inconclusive", "skipped", "pass"]
    contracts = sorted(view.contracts, key=lambda c: (order.index(c.verdict), c.id))
    rows = []
    for c in contracts:
        note = f'<br><strong>Differs from the approved contract:</strong> {h(differs[c.id])}' if c.id in differs else ""
        rows.append((f'{_contract_link(c.id)}<br><span class="muted">{h(c.title)}</span>{note}', verdict(c.verdict), h(c.owner), h(c.severity),
                     f"{h(c.source)} → {h(c.destination)}", h(c.summary) + (f"<br>{h(c.error)}" if c.error else "") + _findings(view, c)))
    return "<h2>Contracts</h2>" + table("Contracts", ("Contract", "Verdict", "Owner", "Severity", "Boundary", "Result"), rows,
                                        "This run evaluated no contract.", [_anchor(c.id) for c in contracts])


def _findings(view: RunView, c: ContractView) -> str:
    if not c.findings:
        return ""
    items = "".join(f"<li>{_ms(f.timestamp_ns)}: {h(f.message)}" + "".join(
        f"<br>{h(e.event_type)} in {h(e.subsystem)}: {_raw_link(view.run_id, view, e.ref)}" for e in f.evidence[:3]) + "</li>"
        for f in c.findings[:FINDINGS_SHOWN])
    more = f'<p class="muted">{len(c.findings) - FINDINGS_SHOWN} more in contracts.json.</p>' if len(c.findings) > FINDINGS_SHOWN else ""
    return f"<details><summary>{len(c.findings)} finding(s)</summary><ol>{items}</ol>{more}</details>"


def show_run(service: "Service", request: Request) -> Response:
    bundle, row = runs.find(service, request.who, request.params["run_id"])
    view = stored_view(bundle)
    with service.store.read() as db:
        differs = registry.drift(db, view)
    before = next((prev for r, prev in _pairs(runs.list_rows(service, request.who)) if r["run_id"] == view.run_id), None)
    facts = [("Verdict", verdict(view.verdict)), ("Started", _when(view.started_at)), ("Seed", _seed(view.seed)), ("Adapter", h(view.adapter)),
             ("Events", h(view.event_count)), ("Uploaded by", f"{h(row['uploaded_by'])}, {_when(row['uploaded_at'])}"),
             ("Config hash", f"<code>{h(view.config_hash[:16])}</code>"), ("Bundle", f"<code>sha256:{h(row['digest'][:16])}</code>, "
              + link(url("runs", view.run_id, "bundle.zip"), "download"))]
    if before:
        facts.append(("Run before", _run_link(before) + ", "
                      + link("/compare?" + urlencode({"base": before, "candidate": view.run_id}), "compare")))
    parts = [f'<p>Run <code>{h(view.run_id)}</code></p><dl>{"".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts)}</dl>']
    if differs:
        parts.append(f'<p class="alert"><strong>{len(differs)} contract(s) in this run are not the approved ones.</strong> '
                     "The verdict is for the contracts the run used; see the table below.</p>")
    parts += [f'<p class="alert">Error during {h(stage)}: {h(message)}</p>' for stage, message in view.errors[:5]]
    parts += [_first_failure(view.run_id, view, first_failure(bundle)), _suspects(view), _timeline(view, bundle), _graph(view),
              _contracts(view, differs)]
    return _page(request, view.experiment, "".join(parts))


def _pairs(rows: list[dict[str, Any]]) -> Iterable[tuple[dict[str, Any], str | None]]:
    """Each run (newest first) with the one before it in its series."""
    newer: dict[tuple[str, int | None], dict[str, Any]] = {}
    for row in rows:
        key = (row["experiment"], row["seed"])
        if key in newer:
            yield newer[key], row["run_id"]
        newer[key] = row


def show_raw(service: "Service", request: Request) -> Response:
    """Lines of one raw file around ``?line=``, always as escaped text: a bundle's own HTML is never served as HTML."""
    bundle, _ = runs.find(service, request.who, request.params["run_id"])
    view, path = stored_view(bundle), request.params["path"]
    if path not in view.files:  # only what the verified manifest lists, so no path of the caller's reaches the disk
        raise HttpError(404, "not_found", "the bundle has no such file")
    line = request.number("line", 1, 10**12)
    first = max(1, line - CONTEXT_LINES)
    lines = list(raw_lines(bundle.joinpath(*PurePosixPath(path).parts), first, first + 2 * CONTEXT_LINES))
    hit = ' class="hit"'
    rows = "".join(f'<tr id="L{n}"{hit if n == line else ""}><th scope="row">{n}</th>'
                   f"<td><code>{h(text[:4000])}</code>{' (cut)' if len(text) > 4000 else ''}</td></tr>" for n, text in lines)
    moves = [link(raw_url(view.run_id, path, max(1, line - 2 * CONTEXT_LINES)), "Earlier lines")] if first > 1 else []
    if len(lines) > 2 * CONTEXT_LINES:
        moves.append(link(raw_url(view.run_id, path, line + 2 * CONTEXT_LINES), "Later lines"))
    body = (f"<p>From run {_run_link(view.run_id)}, {view.files[path]} bytes.</p>"
            + (f'<div class="scroll" tabindex="0" role="region" aria-label="Lines of the file"><table class="raw"><tbody>{rows}</tbody></table></div>'
               if rows else '<p class="muted">The file has no such line.</p>')
            + f'<p>{" · ".join(moves)}</p>')
    return _page(request, path, body)


def show_compare(service: "Service", request: Request) -> Response:
    base, candidate = request.query.get("base", "").strip(), request.query.get("candidate", "").strip()
    c = runs.compare(service, request.who, base, candidate)

    def side(explanation: dict[str, Any] | None, which: str) -> str:
        found = (explanation or {}).get(which)
        if found is None:
            return ""
        first = found["first_finding"]
        text = f"<br>{h(found['summary'])}"
        if first is not None:
            text += f"<br>First: {h(first['message'])}" + "".join(
                f"<br><code>{h(e['raw_line'][:400])}</code>" for e in first["evidence"][:1] if e["raw_line"] is not None)
        return text

    rows = [(_contract_link(d.contract_id), (verdict(d.baseline) if d.baseline else "not in this run") + side(d.explanation, "baseline"),
             (verdict(d.candidate) if d.candidate else "not in this run") + side(d.explanation, "candidate"),
             ("<strong>" + h(d.change.replace("_", " ")) + "</strong>" if d.change != "unchanged" else "unchanged")
             + (f"<br>contract changed (v{h(d.baseline_version)} → v{h(d.candidate_version)})" if d.contract_changed else ""))
            for d in sorted(c.deltas, key=lambda d: (d.change == "unchanged", d.contract_id))]
    body = (f"<p>{len(c.regressions)} regression(s) from {_run_link(c.baseline_run)} ({verdict(c.baseline_verdict)}) to "
            f"{_run_link(c.candidate_run)} ({verdict(c.candidate_verdict)}).</p><ul><li>Configuration: {'the same' if c.same_config else 'different'}</li>"
            f"<li>Seed: {'the same' if c.same_seed else 'different'}</li><li>Event stream: {'identical' if c.fingerprint_match else 'different'}</li></ul>"
            "<h2>Contracts</h2>" + table("Contracts", ("Contract", "Base", "Candidate", "Change"), rows, "Neither run has contracts."))
    return _page(request, "Compare runs", body)


def show_contract(service: "Service", request: Request) -> Response:
    contract_id = request.params["contract_id"]
    rows = runs.history(service, request.who, contract_id, 200)
    body = f"<p>Owner: {h(rows[0]['owner'])}. {len(rows)} result(s), newest first.</p>" + table(
        "History", ("Run", "Started", "Experiment", "Seed", "Version", "Verdict", "First violation", "Summary"),
        [(_run_link(r["run_id"]), _when(r["started_at"]), h(r["experiment"]), _seed(r["seed"]), h(r["version"]), verdict(r["verdict"]),
          _ms(r["first_violation_ns"]), h(r["summary"])) for r in rows], "")
    return _page(request, contract_id, body)


# -- contracts registry ----------------------------------------------------


def show_registry(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        entries = registry.catalog(db)
        open_ones = [registry.proposal(db, str(n)) for e in entries for n in e["open_proposals"]]
    mine = request.who.team
    waiting = table("Open proposals", ("Proposal", "Contracts file", "By", "Made", "Waiting for"),
                    [(link(url("proposals", p["id"]), f"Proposal {p['id']}"), h(p["name"]), h(p["author"]), _when(p["created_at"]),
                      ", ".join(f"<strong>{h(t)} (your team)</strong>" if t == mine else h(t) for t in p["waiting_for"])) for p in open_ones],
                    "No open proposals.")
    active = table("Approved contracts", ("Contracts file", "Version", "Active since", "Owners"),
                   [(link(url("registry", e["name"], "active"), e["name"]) if e["version"] else h(e["name"]),
                     str(e["version"]) if e["version"] else "none approved yet", _when(e["activated_at"]), h(", ".join(e["owners"])))
                    for e in entries], "Nothing has been published yet.")
    return _page(request, "Contracts", f"<h2>Open proposals</h2>{waiting}<h2>Approved contracts</h2>{active}", "/registry")


def show_version(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        doc = registry.version_document(db, request.params["name"], request.params["version"])
    contracts = registry.parse_document(doc["name"], doc["document"])
    older = "".join(f"<li>{link(url('registry', doc['name'], n), f'Version {n}')}</li>" for n in range(doc["version"] - 1, max(0, doc["version"] - 50), -1))
    body = (f"<p>Version {doc['version']}, active since {_when(doc['activated_at'])}, from "
            f"{link(url('proposals', doc['proposal_id']), 'proposal ' + str(doc['proposal_id']))}. "
            f"<code>sha256:{h(doc['sha256'])}</code></p>"
            + table("Contracts", ("Contract", "Title", "Owner", "Version", "Severity", "Boundary"),
                    [(_contract_link(c.id), h(c.title), h(c.owner), str(c.version), h(c.severity), f"{h(c.source)} → {h(c.destination)}")
                     for c in contracts], "")
            + f'<h2>Document</h2><pre tabindex="0">{h(doc["document"])}</pre>' + (f"<h2>Earlier versions</h2><ul>{older}</ul>" if older else ""))
    return _page(request, doc["name"], body, "/registry")


def _text_change(old: str, new: str) -> str:
    whole = f'<pre tabindex="0">{h(new)}</pre>'
    before, after = old.splitlines(), new.splitlines()
    if not old or max(len(before), len(after)) > 3000:  # comparing far longer texts could hold the request for minutes
        return f"<h2>Proposed document</h2>{whole}"
    lines = "\n".join(list(difflib.unified_diff(before, after, "approved", "proposed", lineterm=""))[2:])
    return (f'<h2>Text difference</h2><p class="muted">Lines starting with - are removed, + are added.</p><pre tabindex="0">{h(lines)}</pre>'
            f"<details><summary>Whole proposed document</summary>{whole}</details>")


def show_proposal(service: "Service", request: Request) -> Response:
    number = request.params["id"]
    with service.store.read() as db:
        doc = registry.proposal(db, number)
        row = db.execute("SELECT document, author_token FROM proposals WHERE id = ?", (doc["id"],)).fetchone()
        base = registry.version_document(db, doc["name"], str(doc["base_version"]))["document"] if doc["base_version"] else ""
    reason = registry.why_not(doc, request.who, row["author_token"])
    changes = table("Changes", ("Contract", "Owner", "Change"),
                    [(f"<code>{h(c['contract_id'])}</code>", h(c["owner"]) + (f" (was {h(c['previous_owner'])})" if c["previous_owner"] else ""),
                      h(c["text"])) for c in doc["changes"]], "")
    approvals = table("Approvals", ("Team", "Approved by", "When"),
                      [(h(t), *next(((h(a["actor"]), _when(a["at"])) for a in doc["approvals"] if a["team"] == t), ("waiting", "–")))
                       for t in doc["required"]], "")
    if reason is None:
        hidden = f'<input type="hidden" name="csrf" value="{h(request.csrf)}">'
        action = (f'<form method="post" action="{h(url("proposals", doc["id"], "approve"))}" class="inline">{hidden}'
                  f'<button type="submit">Approve for {h(request.who.team)}</button></form> '
                  f'<form method="post" action="{h(url("proposals", doc["id"], "reject"))}" class="inline">{hidden}'
                  '<button type="submit" class="plain">Reject</button></form>')
    else:
        action = f'<p class="muted">You cannot decide on this: {h(reason)}.</p>'
    decided = f", {_when(doc['decided_at'])} by {h(doc['decided_by'])}" if doc["decided_at"] else ""
    body = (f"<p>A change to <strong>{h(doc['name'])}</strong> (from version {doc['base_version']}) by {h(doc['author'])}, {_when(doc['created_at'])}. "
            f"Status: <strong>{h(doc['status'])}</strong>{decided}.</p><h2>What changes</h2>{changes}<h2>Approvals</h2>{approvals}{action}"
            + _text_change(base, row["document"]))
    return _page(request, f"Proposal {doc['id']}", body, "/registry")


def approve(service: "Service", request: Request) -> Response:
    doc = registry.decide(service, request.params["id"], request.who, True)
    return redirect(url("proposals", doc["id"]))


def reject(service: "Service", request: Request) -> Response:
    doc = registry.decide(service, request.params["id"], request.who, False)
    return redirect(url("proposals", doc["id"]))


# -- administration --------------------------------------------------------


def show_audit(service: "Service", request: Request) -> Response:
    before = request.number("before", 2**62, 2**62)
    with service.store.read() as db:
        rows = audit.entries(db, before=before)
        newest = audit.entries(db, limit=1)
    head = f"{newest[0]['seq']}:{newest[0]['hash']}" if newest else "empty"
    more = f"<p>{link('/audit?before=' + str(rows[-1]['seq']), 'Older entries')}</p>" if len(rows) == 100 else ""
    body = (f"<p>Head: <code>{h(head)}</code></p><p class=\"muted\">Keep the head somewhere else, and check later that it is still part of "
            f"the log: <code>crosslayer audit verify --expect SEQ:HASH</code></p>"
            + table("Audit log", ("No.", "When", "Who", "Action", "Object", "Result"),
                    [(str(r["seq"]), _when(r["at"]), h(r["actor"]), h(r["action"]), h(r["object"]), h(r["result"])) for r in rows], "No entries.") + more)
    return _page(request, "Audit log", body, "/audit")


def show_notifications(service: "Service", request: Request) -> Response:
    rows = [(str(d["id"]), h(d["owner"]), h(d["event"]), _contract_link(d["contract_id"]), h(d["experiment"]), _run_link(d["run_id"]),
             h(d["status"].replace("_", " ")), str(d["attempts"]), h(d["last_error"] or "–")) for d in deliveries(service)]
    return _page(request, "Notifications", '<p class="muted">Newest 100. "No webhook" means the owner has none configured, so nobody was told.</p>'
                 + table("Notifications", ("No.", "Owner", "Event", "Contract", "Experiment", "Run", "Status", "Attempts", "Last error"), rows,
                         "Nothing has needed a notification yet."), "/notifications")


ROUTES = (
    Route("GET", "/style.css", None, style),
    Route("GET", "/login", None, login_form),
    Route("POST", "/login", None, login),
    Route("POST", "/logout", Role.VIEWER, logout),
    Route("GET", "/", Role.VIEWER, show_overview),
    Route("GET", "/runs", Role.VIEWER, show_runs),
    Route("GET", "/runs/{run_id}", Role.VIEWER, show_run),
    Route("GET", "/runs/{run_id}/bundle.zip", Role.VIEWER, runs.download),
    Route("GET", "/runs/{run_id}/raw/{path*}", Role.VIEWER, show_raw),
    Route("GET", "/compare", Role.VIEWER, show_compare),
    Route("GET", "/contracts/{contract_id}", Role.VIEWER, show_contract),
    Route("GET", "/registry", Role.VIEWER, show_registry),
    Route("GET", "/registry/{name}/{version}", Role.VIEWER, show_version),
    Route("GET", "/proposals/{id}", Role.VIEWER, show_proposal),
    Route("POST", "/proposals/{id}/approve", Role.REVIEWER, approve),
    Route("POST", "/proposals/{id}/reject", Role.REVIEWER, reject),
    Route("GET", "/audit", Role.ADMIN, show_audit),
    Route("GET", "/notifications", Role.ADMIN, show_notifications),
)
