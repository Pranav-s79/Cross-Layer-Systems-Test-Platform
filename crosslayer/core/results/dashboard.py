"""A self-contained HTML dashboard over indexed runs.

Reads only what :class:`RunIndex` returns (never bundles, never the clock), so
the same index always gives the same page. The page has no scripts and loads no
network resources; charts are inline SVG with a table beside each, so every
number is readable without rendering the chart.

What needs action comes first: regressions, KPI regressions of the newest build,
the failing contracts of each experiment's latest run grouped by owner, and
failing runs grouped by likely fault. The experiments with their recent runs,
health per day, flaky contracts and localization accuracy per day follow.
Localization is scored from the indexed top hypotheses against the
ground truth (or, failing that, the first labeled fault), the same rule as
``crosslayer localize --score``; the index keeps three hypotheses, so top-3 is
the widest rank it can score.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from crosslayer.core.artifacts.web import badge, contents, document, h, legend, plural, section, segments, strip, table, tiles, when
from crosslayer.core.results.flaky import RUN_SUBJECT, find_flaky, repeated_series
from crosslayer.core.results.kpi import compare_builds, format_value
from crosslayer.core.results.regressions import analyze
from crosslayer.core.results.triage import group_failures

VERDICTS = ("pass", "fail", "error", "inconclusive")
BAD = ("fail", "error")
NO_OWNER = "(no owner)"
MAX_GROUPS = 20

HISTORY = 12
"""Runs shown in an experiment's history."""


def _day(run: dict[str, Any]) -> str:
    return (run.get("started_at") or "unknown")[:10]


def _pct(hits: int, total: int) -> str:
    return f"{100 * hits / total:.0f}%" if total else "-"


def _name(row: Mapping[str, Any]) -> str:
    return h(row["experiment"]) + ("" if row["seed"] is None else f' <span class="muted nowrap">seed {h(row["seed"])}</span>')


def _bars(days: Sequence[str], series: Mapping[str, Sequence[int]], label: str, names: Mapping[str, str]) -> str:
    """Stacked bars, one per day; each bar carries a <title> with its numbers. Fewer than three days show no trend."""
    if len(days) < 3:
        return ""
    totals = [sum(series[k][i] for k in series) for i in range(len(days))]
    peak = max(totals) or 1
    width, height, left, bottom = 960, 220, 36, 24
    slot = (width - left) / len(days)
    bar = min(slot * 0.7, 36)
    parts = [f'<svg class="chart wide" viewBox="0 0 {width} {height}" role="img" aria-label="{h(label)}. The table has the same numbers.">']
    for value in sorted({0, peak // 2, peak}):
        y = height - bottom - (height - bottom - 16) * value / peak
        parts.append(f'<line class="grid" x1="{left}" y1="{y:.1f}" x2="{width}" y2="{y:.1f}"/>'
                     f'<text class="axis" x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{value}</text>')
    for i, day in enumerate(days):
        x = left + i * slot + (slot - bar) / 2
        y = float(height - bottom)
        for kind, counts in series.items():
            tall = (height - bottom - 16) * counts[i] / peak
            if tall > 0:
                y -= tall
                parts.append(f'<rect class="f-{kind}" x="{x:.1f}" y="{y:.1f}" width="{bar:.1f}" height="{max(tall - 2, 1):.1f}" rx="2"/>')
        detail = ", ".join(f"{counts[i]} {names[kind]}" for kind, counts in series.items() if counts[i])
        parts.append(f'<rect x="{x:.1f}" y="16" width="{bar:.1f}" height="{height - bottom - 16}" fill="transparent">'
                     f"<title>{h(day)}: {h(detail)}</title></rect>")
        if len(days) <= 14 or i % max(len(days) // 7, 1) == 0:
            parts.append(f'<text class="axis" x="{x + bar / 2:.1f}" y="{height - 6}" text-anchor="middle">{h(day[5:])}</text>')
    parts.append("</svg>")
    return f'<figure tabindex="0" role="group" aria-label="{h(label)}">{"".join(parts)}</figure>{legend({k: names[k] for k in series})}'


def health_by_day(runs: Sequence[dict[str, Any]]) -> tuple[list[str], dict[str, list[int]]]:
    days = sorted({_day(r) for r in runs})
    counts = {k: [0] * len(days) for k in VERDICTS}
    index = {d: i for i, d in enumerate(days)}
    other = [0] * len(days)
    for r in runs:
        if r["verdict"] in counts:
            counts[r["verdict"]][index[_day(r)]] += 1
        else:
            other[index[_day(r)]] += 1
    if any(other):  # a verdict this version does not know is shown, not dropped
        counts["inconclusive"] = [a + b for a, b in zip(counts["inconclusive"], other)]
    return days, counts


def latest_per_series(runs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    latest: dict[tuple[str, int | None], dict[str, Any]] = {}
    for r in sorted(runs, key=lambda r: (r["started_at"] or "", r["run_id"])):
        latest[(r["experiment"], r["seed"])] = r
    return sorted(latest.values(), key=lambda r: (r["experiment"], r["seed"] is None, r["seed"] or 0))


def failing_by_owner(latest: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    owners: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in latest:
        for c in run["contracts"]:
            if c["verdict"] in BAD:
                owners[c.get("owner") or NO_OWNER].append({**c, "experiment": run["experiment"], "seed": run["seed"],
                                                           "run_id": run["run_id"]})
    return dict(sorted(owners.items()))


def truth_of(run: dict[str, Any]) -> tuple[str, str | None] | None:
    """The injected location the run is scored against (ground truth, else the first labeled fault)."""
    truth = run.get("ground_truth")
    if not truth:
        labeled = [f for f in run.get("faults") or [] if f.get("target_subsystem")]
        truth = labeled[0] if labeled else None
    return (truth["target_subsystem"], truth.get("target_interface")) if truth else None


def localization_by_day(runs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per day: scored runs and how many had the true subsystem first, and within the top three."""
    days: dict[str, dict[str, Any]] = {}
    for run in runs:
        truth = truth_of(run)
        if truth is None or not run["hypotheses"]:
            continue
        ranked = [h["subsystem"] for h in sorted(run["hypotheses"], key=lambda h: h["rank"])]
        row = days.setdefault(_day(run), {"day": _day(run), "scored": 0, "top1": 0, "top3": 0})
        row["scored"] += 1
        row["top1"] += ranked[0] == truth[0]
        row["top3"] += truth[0] in ranked[:3]
    return [days[d] for d in sorted(days)]


def series_history(runs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each experiment and seed with its latest run and the verdicts of its last runs, oldest first; bad ones lead."""
    verdicts: dict[tuple[str, int | None], list[str]] = defaultdict(list)
    for r in sorted(runs, key=lambda r: (r["started_at"] or "", r["run_id"])):
        verdicts[(r["experiment"], r["seed"])].append(r["verdict"])
    rows = [{"experiment": r["experiment"], "seed": r["seed"], "verdict": r["verdict"], "run_id": r["run_id"],
             "started_at": r["started_at"], "runs": len(verdicts[(r["experiment"], r["seed"])]),
             "history": verdicts[(r["experiment"], r["seed"])][-HISTORY:]} for r in latest_per_series(runs)]
    return sorted(rows, key=lambda r: r["verdict"] not in BAD)  # stable, so names stay in order within each half


def _regressions_section(regressions: Sequence[dict[str, Any]]) -> str:
    rows = [(_name(r), "the run" if r["subject"] == RUN_SUBJECT else f"<code>{h(r['subject'])}</code>", h(r["summary"]),
             f"<code>{h(r['first_seen_run'])}</code>", h(when(r["first_seen_at"])), str(r["runs_since"])) for r in regressions]
    return table("Regressions", ("Experiment", "Subject", "Change", "First seen in", "At", "#Runs since"), rows, "No regressions.")


def _owners_section(owners: Sequence[dict[str, Any]]) -> str:
    rows: list[Sequence[str]] = []
    for entry in owners:
        rows.append(f"{h(entry['owner'])}: {len(entry['contracts'])} failing")
        rows += [(f"<code>{h(c['contract_id'])}</code>", badge(c["verdict"]), _name(c), h(c.get("severity") or "-"), h(c.get("summary")))
                 for c in entry["contracts"]]
    return table("Failing contracts by owner", ("Contract", "Verdict", "Experiment", "Severity", "Summary"), rows,
                 "No failing contracts in the latest runs.")


def _series_section(series: Sequence[dict[str, Any]]) -> str:
    rows = [(_name(r), badge(r["verdict"]), strip(r["history"]), str(r["runs"]), h(when(r["started_at"])),
             f"<code>{h(r['run_id'])}</code>") for r in series]
    return table("Experiments", ("Experiment", "Latest", "Recent runs", "#Runs", "Last run at", "Last run"), rows, "No experiments.")


def _health_section(health: Sequence[dict[str, Any]]) -> str:
    counts = {k: [d[k] for d in health] for k in VERDICTS}
    rows = [(h(d["day"]), segments({k: d[k] for k in VERDICTS}), *(str(d[k]) for k in VERDICTS), _pct(d["pass"], sum(d[k] for k in VERDICTS)))
            for d in health]
    return (_bars([d["day"] for d in health], counts, "Runs per day by verdict", {k: k for k in VERDICTS})
            + table("Runs per day", ("Day", "Split", *(f"#{k.capitalize()}" for k in VERDICTS), "#Pass rate"), rows, "No runs."))


def _kpi_section(kpi: Mapping[str, Any]) -> str:
    rows = [(h(k["experiment"]), f"<code>{h(k['contract_id'])}</code> {h(k['kpi'])}", h(k["owner"] or "-"),
             h(f"{format_value(k['baseline_median'], k['unit'])} → {format_value(k['candidate_median'], k['unit'])}"),
             h(format_value(k["worse_by"], k["unit"])), f"{k['adjusted_p']:.2g}",
             f"{h(k['first_bad']['build'])} (<code>{h(k['first_bad']['run_id'])}</code>)") for k in kpi["regressions"]]
    return (f"<p>{plural(kpi['tested'], 'KPI')} tested, {kpi['inconclusive']} could not be judged, "
            f"{plural(kpi['not_compared'], 'experiment')} not compared.</p>"
            + table("KPI regressions", ("Experiment", "KPI", "Owner", "Median", "#Worse by", "#Adjusted p", "First bad build"), rows,
                    "No KPI regressions." if kpi["tested"] else "No KPI was tested."))


def _groups_section(groups: Sequence[dict[str, Any]]) -> str:
    rows = [(f"<code>{h(g['id'])}</code>", str(g["size"]), h("; ".join(g["why"])), h(g["owner"] or "-"), h(when(g["first_seen_at"])),
             h(when(g["last_seen_at"])), f"<code>{h(g['representative'])}</code>") for g in groups[:MAX_GROUPS]]
    more = f"<p>The {MAX_GROUPS} largest of {len(groups)} groups.</p>" if len(groups) > MAX_GROUPS else ""
    return more + table("Failure groups", ("Group", "#Runs", "Why together", "Owner", "First seen", "Last seen", "Example run"), rows,
                        "No failing runs.")


def _flaky_section(flaky: Mapping[str, Any]) -> str:
    rows = [(_name(f), "the run" if f["subject"] == RUN_SUBJECT else f"<code>{h(f['subject'])}</code>",
             h(", ".join(f"{n} {v}" for v, n in f["counts"].items())), str(f["flips"]), f"<code>{h(f['first_flip_run'])}</code>")
            for f in flaky["findings"]]
    return (f"<p>{plural(flaky['checked'], 'repeated configuration')} checked, {len(rows)} flaky.</p>"
            + table("Flaky contracts", ("Experiment", "Subject", "Verdicts", "#Flips", "First differed in"), rows, "Nothing flaky."))


def _localization_section(loc: Mapping[str, Any]) -> str:
    days = loc["days"]
    split = {"pass": [d["top1"] for d in days], "inconclusive": [d["top3"] - d["top1"] for d in days],
             "fail": [d["scored"] - d["top3"] for d in days]}
    rows = [(h(d["day"]), segments({k: split[k][i] for k in split}), str(d["scored"]), f"{d['top1']} ({_pct(d['top1'], d['scored'])})",
             f"{d['top3']} ({_pct(d['top3'], d['scored'])})") for i, d in enumerate(days)]
    total = (f"<p>Overall: {loc['top1']}/{loc['scored']} top-1, {loc['top3']}/{loc['scored']} top-3.</p>" if loc["scored"] else "")
    return (total + _bars([d["day"] for d in days], split, "Localization outcomes per day",
                          {"pass": "ranked first", "inconclusive": "ranked second or third", "fail": "missed"})
            + table("Localization per day", ("Day", "Split", "#Scored", "#Top-1", "#Top-3"), rows,
                    "No indexed run has both a labeled fault and a localization."))


def dashboard_data(runs: Sequence[dict[str, Any]], *, title: str = "CrossLayer dashboard") -> dict[str, Any]:
    """Everything the dashboard shows, as plain JSON-serializable data.

    The HTML page is rendered from this structure alone, so the two cannot disagree. ``runs`` are dicts as
    ``RunIndex.runs()`` returns them, in any order; an empty list gives empty sections, not an error.
    """
    latest = latest_per_series(runs)
    reports = analyze(runs)
    builds = compare_builds(runs)
    statuses = [k.status for r in builds for k in r.kpis]
    flaky = find_flaky(runs)
    days, counts = health_by_day(runs)
    regressions = [{"experiment": r.experiment, "seed": r.seed, "subject": f.subject, "summary": f.summary,
                    "first_seen_run": f.first_seen_run, "first_seen_at": f.first_seen_at, "runs_since": f.runs_since}
                   for r in reports for f in r.findings if f.severity == "regression"]
    loc_days = localization_by_day(runs)
    return {
        "title": title,
        "summary": {"runs": len(runs), "series": len(latest),
                    "failing_series": sum(r["verdict"] in BAD for r in latest),
                    "regressions": len(regressions), "flaky": len(flaky),
                    "data_through": max((r["started_at"] or "" for r in runs), default="") or None},
        "series": series_history(runs),
        "health": [{"day": d, **{k: counts[k][i] for k in VERDICTS}} for i, d in enumerate(days)],
        "failing_by_owner": [{"owner": owner, "contracts": items}
                             for owner, items in failing_by_owner(latest).items()],
        "regressions": regressions,
        "kpi": {"tested": len(statuses) - statuses.count("inconclusive"), "inconclusive": statuses.count("inconclusive"),
                "not_compared": sum(bool(r.reason) for r in builds),
                "regressions": [{"experiment": r.experiment, **k.to_dict()}
                                for r in builds for k in r.kpis if k.status == "regression"]},
        "failure_groups": [g.to_dict() for g in group_failures(runs)],
        "flaky": {"checked": repeated_series(runs), "findings": [f.to_dict() for f in flaky]},
        "localization": {"scored": sum(r["scored"] for r in loc_days), "top1": sum(r["top1"] for r in loc_days),
                         "top3": sum(r["top3"] for r in loc_days), "days": loc_days},
    }


def render_dashboard(runs: Sequence[dict[str, Any]], *, title: str = "CrossLayer dashboard") -> str:
    """The dashboard page for ``runs`` (dicts as ``RunIndex.runs()`` returns them, any order)."""
    return render_dashboard_data(dashboard_data(runs, title=title))


def _answer(summary: Mapping[str, Any], slower: int) -> str:
    if not summary["series"]:
        return "Nothing is indexed yet."
    total, failing = plural(summary["series"], "experiment"), summary["failing_series"]
    first = f"{failing} of {total} failed in the latest run." if failing else f"No failure in the latest run of {total}."
    return f"{first} {plural(summary['regressions'], 'regression')}, {plural(slower, 'KPI regression')}, {summary['flaky']} flaky."


def render_dashboard_data(data: Mapping[str, Any]) -> str:
    """The HTML page for the document :func:`dashboard_data` returns."""
    title, summary, owners, kpi = data["title"], data["summary"], data["failing_by_owner"], data["kpi"]
    worse = len(kpi["regressions"])
    # Green only if every latest run passed: an inconclusive one is not a pass.
    tone = " t-bad" if summary["failing_series"] or summary["regressions"] or worse else (
        " t-good" if data["series"] and all(r["verdict"] == "pass" for r in data["series"]) else "")
    banner = (f'<div class="banner{tone}"><h1>{h(title)}</h1><p class="answer">{h(_answer(summary, worse))}</p>'
              f'<p class="meta">Data through {h(when(summary["data_through"]))}. Built from the run index only.</p></div>')
    boxes = tiles([("Runs indexed", summary["runs"], ""), ("Experiments", summary["series"], "counted per seed"),
                   ("Failing now", summary["failing_series"], ""), ("Regressions", summary["regressions"], ""),
                   ("KPI regressions", worse, ""),
                   ("Flaky", summary["flaky"], "")])
    parts = [
        ("regressions", "Regressions", "The latest run got worse than the last different one. Linked to the first run where it appeared.",
         _regressions_section(data["regressions"]), summary["regressions"], True),
        ("kpi", "KPI regressions", "Measured values of each experiment's newest build that are significantly worse than its oldest "
         "build's. Details: crosslayer kpi.", _kpi_section(kpi), worse, True),
        ("owners", "Failing contracts by owner", "From the latest run of each experiment and seed.", _owners_section(owners),
         sum(len(o["contracts"]) for o in owners), True),
        ("groups", "Failure groups", "Failing runs that started to fail the same way, so probably one fault each. Details: crosslayer triage.",
         _groups_section(data["failure_groups"]), len(data["failure_groups"]), True),
        ("experiments", "Experiments", f"Failing ones first. Recent runs read from left to right, the last {HISTORY} at most.",
         _series_section(data["series"]), summary["series"], False),
        ("health", "Suite health", "Runs started per day (UTC) by verdict.", _health_section(data["health"]), None, False),
        ("flaky", "Flaky contracts", "Verdicts that differ between runs with the same experiment, seed, configuration and build.",
         _flaky_section(data["flaky"]), summary["flaky"], True),
        ("localization", "Localization accuracy", "Runs with a labeled fault or ground truth, scored on the indexed top three hypotheses.",
         _localization_section(data["localization"]), None, False),
    ]
    toc = contents((anchor, name, count, bad) for anchor, name, _, _, count, bad in parts)
    body = "".join(section(anchor, name, html, lead) for anchor, name, lead, html, _, _ in parts)
    return document(title, f'{banner}{boxes}<div class="layout">{toc}<div>{body}</div></div>', header="Dashboard")
