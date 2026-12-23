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
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Iterable, Sequence
from urllib.parse import quote, urlencode

from crosslayer.core.artifacts import run_page
from crosslayer.core.artifacts.drawing import Timeline, read_event_times, timeline
from crosslayer.core.artifacts.first_failure import first_failure, raw_lines
from crosslayer.core.artifacts.view import RunView, stored_view
from crosslayer.core.artifacts.web import BRAND, CSS, ICONS, badge, facts, frame, h, plural, section, strip, table, tiles, when
from crosslayer.service import audit, registry, runs
from crosslayer.service.auth import SESSION_HOURS, Denied, Principal, Role, check_token, close_session, open_session
from crosslayer.service.notify import deliveries
from crosslayer.service.web import HttpError, Request, Response, Route, local_path, redirect, url

if TYPE_CHECKING:
    from crosslayer.service.server import Service

_STYLE_URL = "/style.css?" + hashlib.sha256(CSS.encode("utf-8")).hexdigest()[:12]  # so browsers fetch a changed sheet at once
SESSION_COOKIE = "crosslayer_session"
LOGIN_COOKIE = "crosslayer_login"
CONTEXT_LINES = 20
_NAV = (("/", "Overview", Role.VIEWER), ("/runs", "Runs", Role.VIEWER), ("/registry", "Contracts", Role.VIEWER),
        ("/audit", "Audit", Role.ADMIN), ("/notifications", "Notifications", Role.ADMIN))


def link(href: str, text: Any) -> str:
    return f'<a href="{h(href)}">{h(text)}</a>'


def page(title: str, body: str, who: Principal | None = None, csrf: str = "", here: str = "", status: int = 200) -> Response:
    """``body`` starts with the page's ``h1``."""
    bar = f'<a class="brand" href="/">{BRAND}</a>'
    if who is not None:
        current = ' aria-current="page"'
        items = "".join(f'<li><a href="{path}"{current if path == here else ""}>{label}</a></li>'
                        for path, label, role in _NAV if who.role >= role)
        scope = f", team {h(who.team)}" if who.team else ""
        bar += (f'<nav aria-label="Main"><ul>{items}</ul></nav><form method="post" action="/logout" class="who">'
                f'<input type="hidden" name="csrf" value="{h(csrf)}"><span>{h(who.name)} ({who.role.name.lower()}{scope})</span>'
                '<button type="submit">Log out</button></form>')
    html = frame(f"{title} · CrossLayer", bar, body, f'<link rel="stylesheet" href="{_STYLE_URL}">')
    return Response(html.encode("utf-8", "replace"), status)


def _page(request: Request, title: str, body: str, here: str = "", intro: str = "") -> Response:
    """A page headed by its title, with ``intro`` (ready HTML) below it."""
    return page(title, _head(title, intro) + body, request.who, request.csrf, here)


def _head(title: str, intro: str = "", tone: str = "") -> str:
    return f'<div class="{f"banner t-{tone}" if tone else "head"}"><h1>{h(title)}</h1>{intro}</div>'


def error_page(status: int, message: str, who: Principal | None, csrf: str) -> Response:
    title = {400: "Bad request", 403: "Not allowed", 404: "Not found", 409: "Conflict"}.get(status, f"Error {status}")
    return page(title, _head(title, f'<p class="answer">{h(message)}</p><p>{link("/", "Back to the overview")}</p>'), who, csrf, status=status)


def _at(text: str | None) -> str:
    return f'<span class="nowrap">{h(when(text))}</span>'


def _run_link(run_id: str) -> str:
    return link(url("runs", run_id), run_id)


def _contract_link(contract_id: str) -> str:
    return link(url("contracts", contract_id), contract_id)


def _seed(seed: Any) -> str:
    return "–" if seed is None else h(seed)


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
    alert = f'<p class="alert t-bad" role="alert">{h(message)}</p>' if message else ""
    response = page("Log in", f'<section class="login" aria-labelledby="title"><h1 id="title">Log in</h1>{alert}<form method="post" action="/login" class="stack">'
                    f'<input type="hidden" name="csrf" value="{token}"><input type="hidden" name="next" value="{h(target)}">'
                    '<label for="token">Access token</label>'
                    '<input id="token" name="token" type="password" autocomplete="current-password" required aria-describedby="hint">'
                    '<p id="hint" class="muted">An administrator makes one with <code>crosslayer token create</code>.</p>'
                    '<button type="submit">Log in</button></form></section>', status=status)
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
        close_session(db, request.cookies.get(SESSION_COOKIE, ""))
        audit.append(db, request.who.actor, "logout", "web session")
    response = redirect((service.sso and service.sso.logout_url) or "/login")
    response.headers.append(cookie(service, SESSION_COOKIE, "", 0))
    return response


# -- runs ------------------------------------------------------------------


def _experiment(name: str, seed: Any) -> str:
    return link("/runs?" + urlencode({"experiment": name}), name) + ("" if seed is None else f' <span class="muted nowrap">seed {h(seed)}</span>')


def _compare_link(base: str, candidate: str, text: str) -> str:
    return link("/compare?" + urlencode({"base": base, "candidate": candidate}), text)


def show_overview(service: "Service", request: Request) -> Response:
    data = runs.overview(service, request.who)
    series = sorted(data["experiments"], key=lambda r: r["verdict"] not in ("fail", "error"))  # stable: names stay in order
    failing = sum(r["verdict"] in ("fail", "error") for r in series)
    broken = sum(len(group["contracts"]) for group in data["failing"])
    rows: list[Sequence[str]] = []
    for group in data["failing"]:
        rows.append(f"{h(group['owner'])}: {len(group['contracts'])} failing")
        rows += [(_contract_link(c["contract_id"]), badge(c["verdict"]), _experiment(c["experiment"], c["seed"]), h(c["severity"]),
                  f"{_run_link(c['since_run'])}<span class=\"sub\">{h(when(c['since']))}, {plural(c['runs_failing'], 'run')}</span>", h(c["summary"]))
                 for c in group["contracts"]]
    latest = [(_experiment(r["experiment"], r["seed"]), badge(r["verdict"]), strip(r["history"]), h(when(r["started_at"])), _run_link(r["run_id"]),
               _compare_link(r["previous_run"], r["run_id"], "what changed") if r["previous_run"] else "–") for r in series]
    if not series:
        answer, tone = "No runs yet. Upload one with crosslayer push.", ""
    elif failing:
        answer, tone = f"{failing} of {plural(len(series), 'experiment')} failed in the latest run.", "bad"
    else:
        answer = f"No failure in the latest run of {plural(len(series), 'experiment')}."
        tone = "good" if all(r["verdict"] == "pass" for r in series) else ""  # an inconclusive run is not a pass
    body = tiles([("Experiments", len(series), "counted per seed"), ("Failing now", failing, ""), ("Failing contracts", broken, ""),
                  ("Owners with failures", len(data["failing"]), "")])
    body += section("failing", "Failing contracts by owner", table(
        "Failing contracts by owner", ("Contract", "Verdict", "Experiment", "Severity", "Failing since", "Summary"), rows,
        "No contract fails in the latest runs."), "From the latest run of each experiment.")
    body += section("experiments", "Experiments", table(
        "Experiments", ("Experiment", "Latest", "Recent runs", "Last run at", "Last run", "Change"), latest, "No runs yet."),
        f"Failing ones first. Recent runs read from left to right, the last {runs.HISTORY} at most.")
    return page("Overview", _head("Overview", f'<p class="answer">{h(answer)}</p>', tone) + body, request.who, request.csrf, "/")


def show_runs(service: "Service", request: Request) -> Response:
    want = request.query.get("verdict", "")
    options = "".join(f'<option value="{v}"{" selected" if v == want else ""}>{v.capitalize() or "Any"}</option>' for v in ("", *ICONS))
    form = ('<form method="get" action="/runs" class="filters"><label class="field">Experiment'
            f'<input type="search" name="experiment" value="{h(request.query.get("experiment", ""))}"></label>'
            f'<label class="field">Verdict<select name="verdict">{options}</select></label>'
            f'<label class="field">Since<input name="since" type="date" value="{h(request.query.get("since", ""))}"></label>'
            '<button type="submit">Filter</button></form>')

    def pick(which: str, run_id: str) -> str:
        return f'<input type="radio" name="{which}" value="{h(run_id)}" aria-label="{h(run_id)} as the {which} run" required>'

    rows = [(_run_link(r["run_id"]), badge(r["verdict"]), _experiment(r["experiment"], r["seed"]), h(when(r["started_at"])), f"{r['event_count']:,}",
             pick("base", r["run_id"]), pick("candidate", r["run_id"])) for r in runs.filtered(service, request)]
    listed = table("Runs", ("Run", "Verdict", "Experiment", "Started", "#Events", "Base", "Candidate"), rows, "No runs match.")
    if len(rows) > 1:
        listed = (f'<form method="get" action="/compare">{listed}<p class="actions sticky"><button type="submit">Compare base and candidate</button>'
                  '<span class="muted">Choose one run in each column.</span></p></form>')
    return _page(request, "Runs", section("runs", f"{plural(len(rows), 'run')}, newest first", form + listed), "/runs")


def _raw_link(run_id: str, view: RunView, ref: str) -> str:
    """A link to the raw line, if the reference names a file the bundle really has."""
    path, _, line = ref.partition("#L")
    if path not in view.files:
        return f"<code>{h(ref)}</code>"
    number = int(line) if line.isascii() and line.isdigit() and len(line) < 13 else 1
    return f'<a href="{h(raw_url(run_id, path, number))}#L{number}"><code>{h(ref)}</code></a>'


def raw_url(run_id: str, path: str, line: int) -> str:
    return f"{url('runs', run_id)}/raw/{quote(path)}?line={line}"


@lru_cache(maxsize=16)
def _timeline(bundle: Path) -> Timeline | None:
    return timeline(read_event_times(bundle / "normalized_events.jsonl"), stored_view(bundle).contracts)


def show_run(service: "Service", request: Request) -> Response:
    bundle, row = runs.find(service, request.who, request.params["run_id"])
    view = stored_view(bundle)
    with service.store.read() as db:
        differs = registry.drift(db, view)
    before = next((prev for r, prev in _pairs(runs.list_rows(service, request.who)) if r["run_id"] == view.run_id), None)
    extra = [_compare_link(before, view.run_id, "What changed since the run before")] if before else []
    extra.append(link(url("runs", view.run_id, "bundle.zip"), "Download the bundle"))
    alerts = (f'<p class="alert t-warn"><strong>{plural(len(differs), "contract")} in this run {"is" if len(differs) == 1 else "are"} not the approved '
              "version.</strong> The verdict is for the contracts the run used; the list of contracts says which differ.</p>") if differs else ""
    details = [("Uploaded by", h(row["uploaded_by"])), ("Uploaded", h(when(row["uploaded_at"]))), ("Bundle", f"<code>sha256:{h(row['digest'][:16])}</code>")]
    body = run_page.render(view, bundle, _timeline(bundle), first_failure(bundle),
                           run_page.Links(contract=_contract_link, raw=lambda ref: _raw_link(view.run_id, view, ref)), extra=extra, alerts=alerts,
                           details=details, notes={cid: f'<span class="sub"><strong>Differs from the approved contract:</strong> {h(text)}</span>'
                                                   for cid, text in differs.items()})
    return page(view.experiment, body, request.who, request.csrf)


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
            + (f'<div class="wrap" tabindex="0" role="group" aria-label="Lines of the file"><table class="raw"><tbody>{rows}</tbody></table></div>'
               if rows else '<p class="empty">The file has no such line.</p>')
            + (f'<p class="actions">{" ".join(moves)}</p>' if moves else ""))
    return _page(request, path, section("lines", f"Around line {line}", body))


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

    def shown(verdict: str | None, explanation: dict[str, Any] | None, which: str) -> str:
        return (badge(verdict) if verdict else "not in this run") + side(explanation, which)

    changed: list[Sequence[str]] = []
    same: list[Sequence[str]] = []
    for d in sorted(c.deltas, key=lambda d: d.contract_id):
        text = ("<strong>" + h(d.change.replace("_", " ")) + "</strong>" if d.change != "unchanged" else "unchanged") + (
            f"<br>contract changed (v{h(d.baseline_version)} → v{h(d.candidate_version)})" if d.contract_changed else "")
        row = (_contract_link(d.contract_id), shown(d.baseline, d.explanation, "baseline"), shown(d.candidate, d.explanation, "candidate"), text)
        (same if d.change == "unchanged" and not d.contract_changed else changed).append(row)
    heads = ("Contract", "Base", "Candidate", "Change")
    answer = f"{plural(len(c.regressions), 'regression')} from the base run to the candidate run." if c.regressions else "No regression."
    intro = (f'<p class="answer">{answer}</p>' + facts([
        ("Base", f"{_run_link(c.baseline_run)} {badge(c.baseline_verdict)}"), ("Candidate", f"{_run_link(c.candidate_run)} {badge(c.candidate_verdict)}"),
        ("Configuration", "the same" if c.same_config else "different"), ("Seed", "the same" if c.same_seed else "different"),
        ("Event stream", "identical" if c.fingerprint_match else "different")]))
    body = section("changed", "What changed", table("Changed contracts", heads, changed, "Every contract has the same result in both runs."))
    if same:
        body += section("same", "What stayed the same", f"<details><summary>{plural(len(same), 'contract')}</summary>"
                        + table("Unchanged contracts", heads, same, "") + "</details>")
    return page("Compare runs", _head("Compare runs", intro, "bad" if c.regressions else "") + body, request.who, request.csrf)


def show_contract(service: "Service", request: Request) -> Response:
    contract_id = request.params["contract_id"]
    rows = runs.history(service, request.who, contract_id, 200)
    bad = sum(r["verdict"] in ("fail", "error") for r in rows)
    intro = (f'<p class="answer">{badge(rows[0]["verdict"])} in the newest run. It failed in {bad} of {plural(len(rows), "result")}.</p>'
             f'<p class="meta"><span>Owner: {h(rows[0]["owner"])}</span></p>')
    past = table("History", ("Run", "Verdict", "Started", "Experiment", "#Version", "#First violation", "Summary"),
                 [(_run_link(r["run_id"]), badge(r["verdict"]), h(when(r["started_at"])), _experiment(r["experiment"], r["seed"]), h(r["version"]),
                   run_page.offset(r["first_violation_ns"], 0), h(r["summary"])) for r in rows], "")
    return _page(request, contract_id, section("history", "History", past, "Newest first, 200 at most."), intro=intro)


# -- contracts registry ----------------------------------------------------


def show_registry(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        entries = registry.catalog(db)
        open_ones = [registry.proposal(db, str(n)) for e in entries for n in e["open_proposals"]]
    mine = request.who.team
    waiting = table("Open proposals", ("Proposal", "Contracts file", "By", "Made", "Waiting for"),
                    [(link(url("proposals", p["id"]), f"Proposal {p['id']}"), h(p["name"]), h(p["author"]), _at(p["created_at"]),
                      ", ".join(f"<strong>{h(t)} (your team)</strong>" if t == mine else h(t) for t in p["waiting_for"])) for p in open_ones],
                    "No open proposals.")
    active = table("Approved contracts", ("Contracts file", "Version", "Active since", "Owners"),
                   [(link(url("registry", e["name"], "active"), e["name"]) if e["version"] else h(e["name"]),
                     str(e["version"]) if e["version"] else "none approved yet", _at(e["activated_at"]), h(", ".join(e["owners"])))
                    for e in entries], "Nothing has been published yet.")
    return _page(request, "Contracts", section("proposals", "Open proposals", waiting, "Changes that need an owner's approval before they count.")
                 + section("approved", "Approved contracts", active, "What runs are checked against."), "/registry")


def show_version(service: "Service", request: Request) -> Response:
    with service.store.read() as db:
        doc = registry.version_document(db, request.params["name"], request.params["version"])
    contracts = registry.parse_document(doc["name"], doc["document"])
    older = "".join(f"<li>{link(url('registry', doc['name'], n), f'Version {n}')}</li>" for n in range(doc["version"] - 1, max(0, doc["version"] - 50), -1))
    intro = (f"<p>Version {doc['version']}, active since {_at(doc['activated_at'])}, from "
            f"{link(url('proposals', doc['proposal_id']), 'proposal ' + str(doc['proposal_id']))}. "
            f"<code>sha256:{h(doc['sha256'])}</code></p>")
    body = (section("contracts", "Contracts", table("Contracts", ("Contract", "Title", "Owner", "Version", "Severity", "Boundary"),
                    [(_contract_link(c.id), h(c.title), h(c.owner), str(c.version), h(c.severity), f"{h(c.source)} → {h(c.destination)}")
                     for c in contracts], ""))
            + section("document", "Document", f'<pre tabindex="0">{h(doc["document"])}</pre>')
            + (section("earlier", "Earlier versions", f"<ul>{older}</ul>") if older else ""))
    return _page(request, doc["name"], body, "/registry", intro)


def _text_change(old: str, new: str) -> str:
    whole = f'<pre tabindex="0">{h(new)}</pre>'
    before, after = old.splitlines(), new.splitlines()
    if not old or max(len(before), len(after)) > 3000:  # comparing far longer texts could hold the request for minutes
        return section("text", "Proposed document", whole)
    lines = "".join(f"<del>{h(t)}</del>" if t[0] == "-" else f"<ins>{h(t)}</ins>" if t[0] == "+" else h(t) + "\n"
                    for t in list(difflib.unified_diff(before, after, "approved", "proposed", lineterm=""))[2:])
    return section("text", "Text difference", f'<pre class="diff" tabindex="0">{lines}</pre>'
                   f"<details><summary>Whole proposed document</summary>{whole}</details>", "Lines starting with - are removed, + are added.")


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
                      [(h(t), *next(((h(a["actor"]), _at(a["at"])) for a in doc["approvals"] if a["team"] == t), ("waiting", "–")))
                       for t in doc["required"]], "")
    if reason is None:
        hidden = f'<input type="hidden" name="csrf" value="{h(request.csrf)}">'
        action = (f'<div class="actions"><form method="post" action="{h(url("proposals", doc["id"], "approve"))}">{hidden}'
                  f'<button type="submit">Approve for {h(request.who.team)}</button></form>'
                  f'<form method="post" action="{h(url("proposals", doc["id"], "reject"))}">{hidden}'
                  '<button type="submit" class="plain">Reject</button></form></div>')
    else:
        action = f'<p class="muted">You cannot decide on this: {h(reason)}.</p>'
    decided = f", {_at(doc['decided_at'])} by {h(doc['decided_by'])}" if doc["decided_at"] else ""
    intro = (f'<p class="answer">A change to <strong>{h(doc["name"])}</strong> (from version {doc["base_version"]}) by {h(doc["author"])}, {_at(doc["created_at"])}.</p>'
             f"<p>Status: <strong>{h(doc['status'])}</strong>{decided}.</p>")
    body = (section("changes", "What changes", changes) + section("approvals", "Approvals", approvals + action, "Each owner of a changed contract decides.")
            + _text_change(base, row["document"]))
    return _page(request, f"Proposal {doc['id']}", body, "/registry", intro)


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
    intro = (f"<p>Head: <code>{h(head)}</code></p><p class=\"muted\">Keep the head somewhere else, and check later that it is still part of "
             "the log: <code>crosslayer audit verify --expect SEQ:HASH</code></p>")
    body = (table("Audit log", ("No.", "When", "Who", "Action", "Object", "Result"),
                    [(str(r["seq"]), _at(r["at"]), h(r["actor"]), h(r["action"]), f'<span class="any">{h(r["object"])}</span>', f'<span class="any">{h(r["result"])}</span>') for r in rows], "No entries.") + more)
    return _page(request, "Audit log", section("entries", "Entries", body, "Newest first, 100 per page."), "/audit", intro)


def show_notifications(service: "Service", request: Request) -> Response:
    rows = [(str(d["id"]), h(d["owner"]), h(d["event"]), _contract_link(d["contract_id"]), h(d["experiment"]), _run_link(d["run_id"]),
             h(d["status"].replace("_", " ")) + (f'<span class="sub any">{plural(d["attempts"], "attempt")}{h(": " + d["last_error"] if d["last_error"] else "")}</span>' if d["attempts"] else ""))
            for d in deliveries(service)]
    return _page(request, "Notifications", section("deliveries", "Deliveries", table("Notifications", ("No.", "Owner", "Event", "Contract", "Experiment", "Run", "Status"), rows,
                         "Nothing has needed a notification yet."),
        'Newest 100. "No webhook" means the owner has none configured, so nobody was told.'), "/notifications")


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
