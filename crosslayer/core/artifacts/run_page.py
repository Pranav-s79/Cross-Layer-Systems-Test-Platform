"""The page of one run, for the bundle's own ``report.html`` and for the service.

It answers questions in the order people ask them: did it pass, what failed
and on what evidence, where did it likely start, when, and only then the full
list of contracts and the run's configuration. Everything is on the page at
once; nothing hides behind a click but repeated detail.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

from crosslayer.core.artifacts.drawing import Timeline, edges, graph_svg, timeline_svg
from crosslayer.core.artifacts.first_failure import evidence_line
from crosslayer.core.artifacts.view import ContractView, Evidence, Finding, RunView
from crosslayer.core.artifacts.web import (
    TONES,
    badge,
    contents,
    facts,
    h,
    meter,
    plural,
    section,
    segments,
    table,
    tiles,
    when,
)
from crosslayer.core.verdict import Verdict

CARDS = 25
"""Failing contracts shown with their evidence; the table has them all."""
FINDINGS_SHOWN = 10
_ORDER = (Verdict.FAIL, Verdict.ERROR, Verdict.INCONCLUSIVE, Verdict.SKIPPED, Verdict.PASS)
_OPEN = (Verdict.FAIL, Verdict.ERROR, Verdict.INCONCLUSIVE)
_NEVER = 2**63


@dataclass(frozen=True)
class Links:
    """How this page links to things. Each function returns ready HTML."""

    contract: Callable[[str], str]
    raw: Callable[[str], str]
    """For a raw artifact reference such as ``raw_artifacts/sim.log#L315``."""


def row_id(contract_id: str) -> str:
    return "contract-" + quote(contract_id, safe="")


def offset(ns: int | None, start: int) -> str:
    """A time on the run's own clock, counted from its first event."""
    if ns is None:
        return "–"
    delta = ns - start
    return f"{delta / 1e9:,.3f} s" if abs(delta) >= 1_000_000_000 else f"{delta / 1e6:.3f} ms"


def _failures(view: RunView) -> list[ContractView]:
    """Contracts that did not hold: failures first, each group in the order it went wrong."""
    return sorted((c for c in view.contracts if c.verdict in _OPEN),
                  key=lambda c: (_ORDER.index(c.verdict), _NEVER if c.first_violation_ns is None else c.first_violation_ns, c.id))


def answer(view: RunView, start: int) -> str:
    """The outcome in one or two sentences, as text."""
    counts = Counter(c.verdict for c in view.contracts)
    total = plural(len(view.contracts), "contract")
    if view.verdict is Verdict.ERROR:
        what = f"the {view.errors[0][0]} stage broke" if view.errors and view.errors[0][0] else "a check broke"
        return f"The run could not be judged, because {what}. This says nothing about the system."
    if view.verdict is Verdict.FAIL:
        text = f"{counts[Verdict.FAIL]} of {total} failed."
        first = min((c for c in view.contracts if c.first_violation_ns is not None),
                    key=lambda c: c.first_violation_ns or 0, default=None)
        if first is not None:
            text += f" The first violation came {offset(first.first_violation_ns, start)} into the run."
        if view.suspects:
            top = view.suspects[0]
            text += f" The fault most likely started in {top.subsystem} ({top.probability:.0%})."
        return text
    if view.verdict is Verdict.INCONCLUSIVE:
        return f"No contract failed, but {counts[Verdict.INCONCLUSIVE]} of {total} lacked the evidence to decide. This is not a pass."
    skipped = f" {counts[Verdict.SKIPPED]} did not apply." if counts[Verdict.SKIPPED] else ""
    return f"{counts[Verdict.PASS]} of {total} held over {plural(view.event_count, 'event')}.{skipped}"


def banner(view: RunView, start: int, extra: Sequence[str] = ()) -> str:
    """``extra`` are more facts for the line below the answer, as ready HTML."""
    injected = ", ".join(name + (f" in {target}" if target else "") for name, target in view.faults)
    line = [f"Run <code>{h(view.run_id)}</code>", h(when(view.started_at)), f"Seed {h(view.seed)}", f"Adapter {h(view.adapter)}",
            *([f"<strong>Injected fault: {h(injected)}</strong>"] if injected else []), *extra]
    return (f'<div class="banner t-{TONES.get(view.verdict, "")}"><div class="title"><h1>{h(view.experiment)}</h1>'
            f'{badge(view.verdict, big=True)}</div><p class="answer">{h(answer(view, start))}</p>'
            f'<p class="meta">{"".join(f"<span>{item}</span>" for item in line)}</p></div>')


def _summary(view: RunView, start: int) -> str:
    counts = Counter(str(c.verdict) for c in view.contracts)
    split = {str(v): counts[str(v)] for v in reversed(_ORDER) if counts[str(v)]}
    words = ", ".join(f"{n} {v}" for v, n in split.items())
    first = min((c.first_violation_ns for c in view.contracts if c.first_violation_ns is not None), default=None)
    boxes = [("Contracts", str(len(view.contracts)), segments(split) + h(words)), ("Events", f"{view.event_count:,}", "")]
    if first is not None:
        boxes.append(("First violation", offset(first, start), "after the first event"))
    if view.suspects:
        boxes.append(("Likely origin", view.suspects[0].subsystem, f"{view.suspects[0].probability:.0%}, {h(view.localization[0])}"))
    elif view.finished_at and view.stages:
        boxes.append(("Took", f"{sum(view.stages.values()):.2f} s", ""))
    return tiles(boxes)


def _finding(f: Finding, start: int, links: Links) -> str:
    refs = "".join(f'<br><span class="ref">{h(e.event_type)} in {h(e.subsystem)}: {links.raw(e.ref) if e.ref else "no raw reference"}</span>'
                   for e in f.evidence[:3])
    return f"<li><strong>{offset(f.timestamp_ns, start)}</strong> {h(f.message)}{refs}</li>"


def _pairs(pairs: Sequence[Mapping[str, Any]]) -> str:
    """Observed against expected values of the first failing event."""
    rows = [(f"<code>{h(p['field'])}</code>", f"<code>{h(p['observed'])}</code>", f"<code>{h(p['reference'])}</code>",
             "same" if p["match"] else "<strong>differs</strong>") for p in pairs[:50]]
    return table("Observed and reference values", ("Field", "Observed", "Reference", "Comparison"), rows, "") if rows else ""


def _card(c: ContractView, bundle: Path, start: int, links: Links, first: Mapping[str, Any] | None) -> str:
    found = c.violations or list(c.findings)
    body = f"<p>{h(c.summary)}</p>" + (f"<p><strong>{h(c.error)}</strong></p>" if c.error else "")
    if found:
        lead = found[0]
        proof: Evidence | None = next((e for e in reversed(lead.evidence) if e.ref), None)
        line = evidence_line(bundle, proof.ref) if proof else None
        body += f"<p><strong>{offset(lead.timestamp_ns, start)}</strong> {h(lead.message)}</p>"
        if line is not None:
            body += f'<pre tabindex="0">{h(line)}</pre>'
        if proof is not None and proof.ref is not None:
            body += f'<p class="ref">{h(proof.event_type)} in {h(proof.subsystem)}, from {links.raw(proof.ref)}</p>'
    if first is not None and first["contract_id"] == c.id:
        body += _pairs(first["pairs"])
    if len(found) > 1:
        more = "".join(_finding(f, start, links) for f in found[1:FINDINGS_SHOWN + 1])
        left = len(found) - 1 - FINDINGS_SHOWN
        body += (f"<details><summary>{plural(len(found) - 1, 'more finding')}</summary><ul>{more}</ul>"
                 + (f'<p class="muted">{left} more in contracts.json.</p>' if left > 0 else "") + "</details>")
    return (f'<article class="card t-{TONES.get(c.verdict, "")}"><h3>{badge(c.verdict)} {h(c.title or c.id)}</h3>'
            f'<p class="meta"><span>{links.contract(c.id)}</span><span>{h(c.source)} → {h(c.destination)}</span>'
            f"<span>Owner: {h(c.owner)}</span><span>Severity: {h(c.severity)}</span></p>{body}</article>")


def _suspects(view: RunView, links: Links) -> str:
    def why(label: str, items: Sequence[tuple[str, str]]) -> str:
        if not items:
            return ""
        more = f" and {len(items) - 6} more" if len(items) > 6 else ""
        return f'<p class="ref">{label}: ' + ", ".join(f"{links.contract(cid)} ({h(role)})" for cid, role in items[:6]) + more + "</p>"

    rows = "".join(
        f'<li><div class="suspect-head"><strong>{h(s.subsystem)}{f" via {h(s.interface)}" if s.interface else ""}</strong>'
        f'{meter(s.probability, bad=n == 0)}<span class="num">{s.probability:.0%}</span></div>'
        f'{why("Failing", s.evidence)}{why("Held", s.against)}</li>' for n, s in enumerate(view.suspects[:5]))
    status, reason = view.localization
    note = f'<p class="muted">Not weighed, because they were inconclusive: {", ".join(links.contract(c) for c in view.unweighed)}.</p>' \
        if view.unweighed else ""
    return (f'<p class="callout">The ranking is <strong>{h(status)}</strong>{f": {h(reason)}" if reason else ""}. '
            f'It says where to look first; it is not a proof.</p><ol class="suspects">{rows}</ol>{note}')


def _timeline(t: Timeline, links: Links) -> str:
    quiet = f" {plural(t.other_lanes, 'quieter subsystem')} not drawn." if t.other_lanes else ""
    marks = table("Violations in time order", ("#No.", "#Time", "Subsystem", "Contract", "Violation", "Evidence"),
                  [(str(m.number), f'<span class="nowrap">{offset(m.timestamp_ns, t.start_ns)}</span>', h(m.subsystem),
                    links.contract(m.contract_id), h(m.message), links.raw(m.ref) if m.ref else "–") for m in t.marks], "")
    if t.marks:
        cut = f'<p class="muted">{t.unshown_marks} later ones are only in contracts.json.</p>' if t.unshown_marks else ""
        marks = f"<h3>Violations in time order</h3>{marks}{cut}"
    else:
        marks = ""
    lanes = table("Events per subsystem", ("Subsystem", "#Events"), [(h(lane), f"{n:,}") for lane, n in t.lanes], "")
    return (f'<p class="muted">Darker means more events. ✕ marks a violation, numbered as in the table below.{quiet}</p>'
            f'<figure tabindex="0" role="group" aria-label="Timeline">{timeline_svg(t)}</figure>{marks}'
            f"<details><summary>Events per subsystem</summary>{lanes}</details>")


def _graph(view: RunView, links: Links) -> str:
    _, boundaries, failing = edges(view)
    svg = graph_svg(view)
    picture = f'<figure tabindex="0" role="group" aria-label="System map">{svg}</figure>' if svg \
        else '<p class="empty">Too large to draw; the table lists every boundary.</p>'
    rows = [(h(e.source), h(e.destination), h(e.name),
             ", ".join(links.contract(c) for c in failing.get((e.source, e.destination), [])) or "none") for e in boundaries[:500]]
    return (f'{picture}<details><summary>{len(boundaries)} boundaries as a table</summary>'
            + table("Boundaries", ("From", "To", "Name", "Failing contracts"), rows, "None declared.") + "</details>")


FILTER = """
(() => {
  const tools = document.getElementById('contract-tools');
  if (!tools) return;
  const rows = [...document.querySelectorAll('[data-verdict]')], search = tools.querySelector('input');
  const chips = [...tools.querySelectorAll('button')], count = document.getElementById('contract-count');
  let verdict = 'all';
  function apply() {
    const words = search.value.trim().toLowerCase();
    let shown = 0;
    for (const row of rows) {
      row.hidden = !((verdict === 'all' || row.dataset.verdict === verdict) && row.textContent.toLowerCase().includes(words));
      shown += !row.hidden;
    }
    count.textContent = shown === rows.length ? '' : `Showing ${shown} of ${rows.length}.`;
  }
  search.addEventListener('input', apply);
  for (const chip of chips) chip.addEventListener('click', () => {
    verdict = chip.value;
    for (const c of chips) c.setAttribute('aria-pressed', String(c === chip));
    apply();
  });
  addEventListener('hashchange', () => {  // a link to a row that the filter hides shows every row again
    const row = document.getElementById(decodeURIComponent(location.hash.slice(1))) || document.getElementById(location.hash.slice(1));
    if (row && row.hidden) { search.value = ''; chips[0].click(); row.scrollIntoView({block: 'center'}); }
  });
  tools.hidden = false;
})();
"""


def _contracts(view: RunView, links: Links, notes: Mapping[str, str], filterable: bool) -> str:
    contracts = sorted(view.contracts, key=lambda c: (_ORDER.index(c.verdict), c.id))
    rows = [(f'{links.contract(c.id)}<span class="sub">{h(c.title)}</span>' + notes.get(c.id, ""), badge(c.verdict),
             f"{h(c.source)} → {h(c.destination)}", h(c.owner), h(c.severity), h(c.summary)) for c in contracts]
    body = table("Contracts", ("Contract", "Verdict", "Boundary", "Owner", "Severity", "Result"), rows, "This run evaluated no contract.",
                 [row_id(c.id) for c in contracts], [f'data-verdict="{h(c.verdict)}"' for c in contracts])
    counts = Counter(str(c.verdict) for c in contracts)
    if not filterable or len(contracts) < 2:
        return body
    chips = "".join(f'<button type="button" value="{v}" aria-pressed="{"true" if v == "all" else "false"}">{v.capitalize()} ({n})</button>'
                    for v, n in [("all", len(contracts)), *((str(v), counts[str(v)]) for v in _ORDER if counts[str(v)])])
    return (f'<div id="contract-tools" class="filters" hidden>'
            f'<label class="field">Search contracts<input type="search" placeholder="name, owner or boundary"></label>'
            f'<div class="chips" role="group" aria-label="Show verdicts">{chips}</div></div>'
            f'<p id="contract-count" class="muted" role="status"></p>{body}')


def _details(view: RunView, more: Sequence[tuple[str, str]]) -> str:
    system = view.system
    known = [("Run", f"<code>{h(view.run_id)}</code>"), ("System", h(system.system or view.adapter)),
             ("Adapter", h(f"{view.adapter} {system.adapter_version}".strip())), ("Seed", h(view.seed)), ("Mode", h(view.mode or "–")),
             ("Started", h(when(view.started_at))), ("Finished", h(when(view.finished_at))),
             ("Configuration", f"<code>{h(view.config_hash[:16])}</code>"), *more]
    if system.system_version:
        known.insert(2, ("System version", h(system.system_version)))
    faults = "".join(f"<li><code>{h(name)}</code>{f' in {h(target)}' if target else ''}</li>" for name, target in view.faults)
    total = sum(view.stages.values())
    stages = table("Time per stage", ("Stage", "Share", "#Seconds"),
                   [(h(name), meter(seconds / total if total else 0), f"{seconds:.3f}") for name, seconds in view.stages.items()], "")
    return (facts(known) + (f"<h3>Injected faults</h3><ul>{faults}</ul>" if faults else "<p>No fault was injected.</p>")
            + (f"<h3>Where the time went</h3>{stages}" if view.stages else "")
            + '<h3>Run it again</h3><p>From the bundle\'s directory:</p><pre tabindex="0">crosslayer replay .</pre>')


def render(view: RunView, bundle: Path, t: Timeline | None, first: Mapping[str, Any] | None, links: Links, *,
           extra: Sequence[str] = (), notes: Mapping[str, str] | None = None, alerts: str = "",
           details: Sequence[tuple[str, str]] = (), filterable: bool = False) -> str:
    """The body of a run's page.

    ``first`` is :func:`first_failure`'s answer. ``extra``, ``notes`` (per
    contract id), ``alerts`` and the values of ``details`` are ready HTML that
    only the service has.
    """
    start = t.start_ns if t else 0
    failed = _failures(view)
    parts: list[tuple[str, str, str, str, int | None, bool]] = []  # anchor, title, lead, body, count, bad
    if view.errors:
        body = "".join(f'<div class="card t-err"><h3>{badge("error")} {h(stage or "Unknown")} stage</h3><pre tabindex="0">{h(message)}</pre></div>'
                       for stage, message in view.errors[:5])
        parts.append(("errors", "What broke", "The harness or the adapter failed, not a contract.", body, len(view.errors), True))
    if failed:
        body = "".join(_card(c, bundle, start, links, first) for c in failed[:CARDS])
        if len(failed) > CARDS:
            body += f'<p class="muted">{len(failed) - CARDS} more in the list of contracts below.</p>'
        bad = any(c.verdict is not Verdict.INCONCLUSIVE for c in failed)
        parts.append(("failures", "What failed" if bad else "What could not be decided",
                      "In the order it went wrong, with the raw line behind each.", body, len(failed), bad))
    if view.suspects:
        parts.append(("origin", "Where it likely started", "Ranked from which contracts failed and which held.", _suspects(view, links), None, False))
    if t is not None:
        parts.append(("timeline", "Timeline", "Events of each subsystem since the first one.", _timeline(t, links), None, False))
    if edges(view)[0]:
        parts.append(("map", "System map", "Solid arrows are declared interfaces, dashed ones are boundaries only a contract names, "
                      "and thick red ones have a failing contract.", _graph(view, links), None, False))
    parts.append(("contracts", "All contracts", "", _contracts(view, links, notes or {}, filterable), len(view.contracts), False))
    parts.append(("details", "Run details", "", _details(view, details), None, False))
    toc = contents((anchor, title, count, bad) for anchor, title, _, _, count, bad in parts)
    sections = "".join(section(anchor, title, body, lead) for anchor, title, lead, body, _, _ in parts)
    return f'{banner(view, start, extra)}{alerts}{_summary(view, start)}<div class="layout">{toc}<div>{sections}</div></div>'

