"""Mutation-campaign reports: one results dictionary as Markdown or as a self-contained HTML page.

Both formats are rendered from the same list of blocks (headings, paragraphs,
lists, tables), so they cannot disagree; the HTML page adds a table of contents
and the full mutant list. The page has no scripts and loads no network
resources. Nothing here reads the clock, so equal results give equal reports.

Survivors come before the score tables because they are what a reader can act
on, and every percentage is computed from, and printed with, its own counts.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from html import escape
from typing import Any, Iterable, Mapping, NamedTuple, Sequence, Union

from crosslayer.core.artifacts.report import format_timestamp

EXCLUDED = {"equivalent": "reviewed: no test can detect it", "identical": "built to the same artifact as the original",
            "stillborn": "the compiler rejected it"}
STATUSES = ("killed", "timeout", "survived", "inconclusive", "error", *EXCLUDED)
NO_SUBSYSTEM = "unlabeled"
NO_GUESS = "(no guess)"

_STYLE = """
:root{color-scheme:light dark;--bg:#fff;--fg:#14202e;--muted:#5b6b7c;--line:#d5dde6;--panel:#f5f8fb;
--good:#1a7a42;--bad:#c9304a;--warn:#8f6200;--accent:#1f6fb2;--del:#fbdfe3;--ins:#d5f2df;font-family:system-ui,sans-serif}
@media(prefers-color-scheme:dark){:root{--bg:#0b1522;--fg:#e6eef7;--muted:#9bacbf;--line:#243750;--panel:#101e30;
--good:#4ade80;--bad:#fb7185;--warn:#fbbf24;--accent:#60a5fa;--del:#5a1f2c;--ins:#164a2c}}
body{margin:0;background:var(--bg);color:var(--fg);line-height:1.45}
main{max-width:1400px;margin:auto;padding:24px 16px 48px}h1{margin:0 0 4px;overflow-wrap:anywhere}h2{margin:36px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}
h3{margin:24px 0 6px}a{color:var(--accent)}.muted,caption{color:var(--muted)}
code{font-family:ui-monospace,Consolas,monospace;overflow-wrap:anywhere}td code,th code{white-space:pre}
.headline{font-size:1.5rem;margin:8px 0}.callout{border-left:4px solid var(--warn);background:var(--panel);padding:10px 14px}
nav ul{display:flex;flex-wrap:wrap;gap:4px 18px;list-style:none;padding:10px 14px;background:var(--panel);border:1px solid var(--line);border-radius:10px}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.9rem}caption{text-align:left;padding:4px 10px;font-size:.85rem}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:top}td:last-child{min-width:16rem}
thead th{color:var(--muted);font-size:.8rem}tbody th{font-weight:600}
del{background:var(--del);text-decoration:line-through}ins{background:var(--ins);text-decoration:underline}
.bar{display:block;width:140px;height:8px;margin-top:4px;background:var(--panel);border:1px solid var(--line)}
.bar span{display:block;height:100%;background:var(--accent)}
.s-killed,.s-timeout{color:var(--good)}.s-survived,.s-error{color:var(--bad)}.s-inconclusive{color:var(--warn)}
details td:nth-child(5){min-width:9rem}details{border:1px solid var(--line);border-radius:10px;padding:8px 12px;margin:8px 0}summary{cursor:pointer}
"""


class _Code(NamedTuple):
    parts: tuple[tuple[str, str], ...]  # (text, mark): mark is "", "del" or "ins"


class _Strong(NamedTuple):
    text: str
    css: str = ""


class _Markup(NamedTuple):
    """Fixed markup, emitted as is: never put text from the results in it."""

    markdown: str
    html: str


_BREAK = _Markup("<br>", "<br>")
_BEFORE, _AFTER = _Markup("- ", "<code>-&nbsp;</code>"), _Markup("+ ", "<code>+&nbsp;</code>")
Inline = Union[str, _Code, _Strong, _Markup]
Line = list[Inline]


class _Heading(NamedTuple):
    level: int
    id: str
    text: str


class _Para(NamedTuple):
    line: Line
    css: str = ""


class _Items(NamedTuple):
    lines: list[Line]


class _Table(NamedTuple):
    """Rows whose first cell is the row header; ``empty`` is shown instead of a table with no rows."""

    caption: str
    headers: list[str]
    rows: list[list[Line]]
    empty: str = "None."


Block = Union[_Heading, _Para, _Items, _Table]


# -- content -----------------------------------------------------------------

def _raw(text: str) -> Inline:
    return _Code(((text, ""),)) if text.strip() else "(nothing)"


def _code(value: Any) -> Inline:
    return _raw(" ".join(str(value).split()))


def _join(parts: Iterable[Line], separator: Inline) -> Line:
    return [item for i, part in enumerate(parts) for item in ([separator, *part] if i else part)]


def _codes(values: Iterable[Any]) -> Line:
    return _join(([_code(v)] for v in values), ", ")


def _bar(fraction: float) -> Inline:
    """A score bar: decoration for the numbers beside it, so Markdown leaves it out."""
    return _Markup("", f'<span class="bar" aria-hidden="true"><span style="width:{100 * fraction:.1f}%"></span></span>')


def _marked(head: str, changed: str, tail: str, mark: str) -> Inline:
    if not changed:
        return _raw(head + tail)
    return _Code(tuple(part for part in ((head, ""), (changed, mark), (tail, "")) if part[0]))


def _change(mutant: Mapping[str, Any]) -> Line:
    """The source line before and after, or the bare substitution when its place in the line is not certain.

    ``column`` refers to the raw line and ``source_line`` is stripped, so the
    text is located by its only occurrence, never by column.
    """
    line = " ".join(str(mutant["source_line"]).splitlines())
    original, replacement = str(mutant["original"]), str(mutant["replacement"])
    at = line.find(original)
    if at < 0 or line.find(original, at + 1) >= 0:
        return [_raw(line), _BREAK, _code(original), " -> ", _code(replacement)]
    head, tail = line[:at], line[at + len(original):]
    flat = " ".join(replacement.split()) if "\n" in replacement or "\r" in replacement else replacement
    return [_BEFORE, _marked(head, original, tail, "del"), _BREAK, _AFTER, _marked(head, flat, tail, "ins")]


def _ratio(hits: int, total: int) -> str:
    """``hits/total`` as a percentage with its counts; rounding never reaches 0% or 100% unless it is exact."""
    if not total:
        return f"n/a ({hits}/0)"
    percent = f"{100 * hits / total:.1f}%"
    inexact = {"100.0%": ">99.9%", "0.0%": "<0.1%"} if 0 < hits < total else {}
    return f"{inexact.get(percent, percent)} ({hits}/{total})"


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _position(m: Mapping[str, Any]) -> tuple[Any, ...]:
    return (m["file"], m["line"], m["column"], m["id"])


def _with_status(results: Mapping[str, Any], status: str) -> list[Mapping[str, Any]]:
    found = [m for m in results["mutants"] if m["status"] == status]
    return sorted(found, key=lambda m: (m.get("subsystem") or "", *_position(m)))


def _mutant_table(caption: str, mutants: Sequence[Mapping[str, Any]], empty: str, note: str | None = None) -> _Table:
    """``note`` names the note column; without it the column appears only if some mutant has a note."""
    has_notes = note is not None or any(m.get("note") for m in mutants)
    rows: list[list[Line]] = []
    for m in mutants:
        row: list[Line] = [[_code(m["id"])], [m.get("subsystem") or NO_SUBSYSTEM], [_code(f"{m['file']}:{m['line']}")],
                           [_code(m["operator"])], _change(m)]
        rows.append(row + [[str(m.get("note") or "(none recorded)")]] if has_notes else row)
    headers = ["Mutant", "Subsystem", "Location", "Operator", "Change"]
    return _Table(f"{caption} ({len(mutants)})", headers + [note or "Note"] if has_notes else headers, rows, empty)


def _header(results: Mapping[str, Any]) -> list[Block]:
    summary = results["summary"]
    counts = {s: summary["counts"].get(s, 0) for s in STATUSES}
    detected, valid, equivalent = summary["detected"], summary["valid"], counts["equivalent"]
    selected, population = results["selected"], results["population"]
    excluded = sum(counts[s] for s in EXCLUDED)
    why = "; ".join(f"{counts[s]} {s} ({reason})" for s, reason in EXCLUDED.items() if counts[s])
    unrun = f"; the score describes these, not the {population - selected} that were not run" if selected < population else ""
    about: list[Line] = [["Source: ", _code(results["source"])]] if results.get("source") else []
    about += [[f"Description: {results['description']}"]] if results.get("description") else []
    shard = results.get("shard")
    part: list[Block] = [] if not shard else [_Para([
        _Strong(f"Shard {shard['index']} of {shard['count']}: "), f"these scores cover only this shard's {selected} of "
        f"{shard['selected']} mutants. Merge every shard for the campaign's score."], "callout")]
    conflicts: list[Block] = []
    if results.get("conflicts"):
        conflicts = [_Para([_Strong("This campaign failed: "), "a reviewed equivalence did not hold, so the review is wrong "
                            "and the mutant stays in the score."], "callout"),
                     _Items([[str(c)] for c in results["conflicts"]])]
    return [
        *part,
        _Para([_Strong(f"Mutation score {_ratio(detected, valid)}"), f": {detected} of {valid} valid mutants were detected."], "headline"),
        _Para([f"Unreviewed score {_ratio(detected, valid + equivalent)}: {_plural(equivalent, 'reviewed equivalent')} counted as "
               "not detected instead of excluded."]),
        *conflicts,
        _Items([[f"Detected: {detected} ({counts['killed']} killed by a contract, {counts['timeout']} timed out)"],
                [f"Not detected: {counts['survived']} survived, {counts['inconclusive']} inconclusive, {counts['error']} error (the harness failed)"],
                [f"Excluded from the score: {excluded} of {selected} run" + (f": {why}" if why else "")],
                [f"Mutants: {selected} of {population} selected and run (seed {results['seed']}){unrun}"],
                ["System: ", _code(results["system"]), " (adapter ", _code(results["adapter"]), ")"], *about]),
    ]


def _survivors(results: Mapping[str, Any]) -> list[Block]:
    survived, inconclusive, errors = (_with_status(results, s) for s in ("survived", "inconclusive", "error"))
    return [
        _Heading(2, "survivors", "Survivors"),
        _Para(["Faults that every battery experiment passed. Each is a missing check, missing stimulus, or an "
               "equivalent mutant nobody has reviewed yet."]),
        _mutant_table("Survived mutants", survived, "No mutant survived."),
        _Heading(2, "inconclusive", "Inconclusive mutants"),
        _Para(["No contract failed, but not every contract could be decided. They count as not detected."]),
        _mutant_table("Inconclusive mutants", inconclusive, "No mutant was inconclusive.", "Note"),
        _Heading(2, "errors", "Error mutants"),
        _Para(["The harness failed on these, so they say nothing about the contracts and are outside the score."]),
        _mutant_table("Error mutants", errors, "No mutant ended in a harness error.", "Note"),
    ]


def _score_table(what: str, scores: Mapping[str, Mapping[str, Any]]) -> _Table:
    def worst_first(item: tuple[str, Mapping[str, Any]]) -> tuple[bool, float, str]:
        name, s = item
        return (not s["valid"], s["detected"] / s["valid"] if s["valid"] else 0.0, str(name))

    rows: list[list[Line]] = []
    for name, s in sorted(scores.items(), key=worst_first):
        bar: Line = [_bar(s["detected"] / s["valid"])] if s["valid"] else []
        rows.append([[_code(name or NO_SUBSYSTEM)], [_ratio(s["detected"], s["valid"]), *bar], [str(s["valid"] - s["detected"])]])
    return _Table(f"Score by {what}, worst first", [what.title(), "Score (detected/valid)", "Not detected"], rows,
                  f"No mutant was scored by {what}.")


def _scores(results: Mapping[str, Any]) -> list[Block]:
    summary = results["summary"]
    rows: list[list[Line]] = [
        [[_code(b["id"])], [_code(b["experiment"])], [str(b["seed"])], [str(b["control"])],
         [f"{summary['by_battery'].get(b['id'], 0)} of {summary['detected']}"]] for b in results["battery"]]
    return [
        _Heading(2, "scores", "Scores"),
        _Heading(3, "by-subsystem", "By subsystem"), _score_table("subsystem", summary["by_subsystem"]),
        _Heading(3, "by-operator", "By operator"), _score_table("operator", summary["by_operator"]),
        _Heading(3, "by-battery", "By battery experiment"),
        _Para(["Detected mutants first caught by each experiment, in battery order. A later experiment only sees what the "
               "earlier ones missed, so a low count is not a weak experiment."]),
        _Table("First detections by battery experiment",
               ["Battery id", "Experiment", "Seed", "Unmutated control", "Detected first"], rows, "The battery is empty."),
    ]


def _contracts(results: Mapping[str, Any]) -> list[Block]:
    ranked = sorted(results["summary"]["contracts"].items(), key=lambda item: (-item[1]["detects"], item[0]))
    silent = [cid for cid, c in ranked if not c["detects"]]
    blocks: list[Block] = [
        _Heading(2, "contracts", "Contract effectiveness"),
        _Para([f"Of {results['summary']['detected']} detected mutants, how many each contract failed on in the run that detected "
               "them, and on how many of those no other contract failed. A timeout fails no contract."]),
        _Table("Contracts by mutants detected", ["Contract", "Detects", "Only detector"],
               [[[_code(cid)], [str(c["detects"])], [str(c["only"])]] for cid, c in ranked], "No contract was evaluated."),
    ]
    if silent:
        blocks.append(_Para([_Strong(f"Detected nothing in this campaign ({len(silent)}): "), *_codes(silent),
                             ". Either no mutant broke what they check, another experiment detected it first, or they "
                             "check nothing a fault here can break."], "callout"))
    return blocks


def confusion(mutants: Iterable[Mapping[str, Any]]) -> dict[str, Counter[str]]:
    """True subsystem -> top-1 guess -> count, over the mutants that have both a subsystem and a localization."""
    table: dict[str, Counter[str]] = defaultdict(Counter)
    for m in mutants:
        localization = m.get("localization")
        if m.get("subsystem") and localization is not None:
            top = localization.get("top") or []
            table[m["subsystem"]][top[0]["subsystem"] if top else NO_GUESS] += 1
    return {truth: table[truth] for truth in sorted(table)}


def _localization(results: Mapping[str, Any]) -> list[Block]:
    loc, diagnosis = results["summary"]["localization"], results["summary"].get("diagnosis")
    blocks: list[Block] = [
        _Heading(2, "localization", "Localization on generated faults"),
        _Para(["How often the true subsystem of a mutant is ranked first, or among the first three, from its failing run alone."]),
        _Items([[f"Top-1: {_ratio(loc['top1'], loc['scored'])}"], [f"Top-3: {_ratio(loc['top3'], loc['scored'])}"],
                [f"Confident calls that were right: {_ratio(loc['confident_right'], loc['confident'])}"]]),
    ]
    if diagnosis is not None:
        blocks += [
            _Heading(3, "diagnosis", "Diagnosis"),
            _Items([[f"Top-1 before diagnosis: {_ratio(diagnosis['top1_before'], diagnosis['scored'])}"],
                    [f"Top-1 after diagnosis: {_ratio(diagnosis['top1_after'], diagnosis['scored'])}"],
                    [f"Further experiments run: {diagnosis['experiments_run']}"]]),
        ]
    table = confusion(results["mutants"])
    guesses = sorted((set(table) | {g for row in table.values() for g in row}) - {NO_GUESS})
    guesses += [NO_GUESS] if any(NO_GUESS in row for row in table.values()) else []
    rows: list[list[Line]] = []
    for truth, row in table.items():
        cells: list[Line] = [[_Strong(f"{row[g]} (right)") if g == truth and row[g] else str(row[g])] for g in guesses]
        rows.append([[_code(truth)], *cells, [_ratio(row[truth], sum(row.values()))]])
    total = sum(sum(row.values()) for row in table.values())
    return blocks + [
        _Heading(3, "confusion", "Confusion table"),
        _Table(f"True subsystem (rows) by top-1 guess (columns), {_plural(total, 'mutant')}",
               ["True subsystem", *guesses, "Top-1 right"], rows, "No mutant has both a subsystem and a localization."),
    ]


def _excluded(results: Mapping[str, Any]) -> list[Block]:
    counts = results["summary"]["counts"]
    stillborn = [m["id"] for m in _with_status(results, "stillborn")]
    return [
        _Heading(2, "excluded", "Excluded mutants"),
        _mutant_table("Reviewed equivalents", _with_status(results, "equivalent"), "No mutant was reviewed as equivalent.", "Reason"),
        _Items([[f"Identical: {counts.get('identical', 0)} ({EXCLUDED['identical']}, so proven equivalent)"],
                [f"Stillborn: {counts.get('stillborn', 0)} ({EXCLUDED['stillborn']})", *([": "] if stillborn else []), *_codes(stillborn)]]),
    ]


def _sections(results: Mapping[str, Any]) -> list[Block]:
    return [*_survivors(results), *_scores(results), *_contracts(results), *_localization(results), *_excluded(results)]


def _details(m: Mapping[str, Any]) -> Line:
    """Everything the full list says about one mutant beyond its change and status."""
    parts: list[Line] = []
    if m.get("killed_by"):
        parts.append(["Detected by ", _code(m["killed_by"])])
    if m.get("contracts"):
        parts.append(["Failed: ", *_codes(m["contracts"])])
    if m.get("first_violation_ns") is not None:
        parts.append([f"First violation at {format_timestamp(m['first_violation_ns'])}"])
    if m.get("localization"):
        guesses = ", ".join(f"{h['subsystem']} {h['probability']:.2f}" for h in m["localization"].get("top") or [])
        rank = f"; true subsystem ranked {m['rank']}" if m.get("rank") is not None else ""
        parts.append([f"Localization {m['localization']['status']}: {guesses or 'no guess'}{rank}"])
    if m.get("diagnosis"):
        d = m["diagnosis"]
        parts.append([f"Diagnosis {d['status']}: {d['top'] or 'no guess'} after {_plural(d['experiments_run'], 'experiment')}"])
    if m.get("note"):
        parts.append([f"Note: {m['note']}"])
    parts.append([f"{_plural(m['runs'], 'run')}, {m['duration_s']:.1f} s"])
    return _join(parts, _BREAK)


# -- Markdown ----------------------------------------------------------------

def _md_text(text: str) -> str:
    """Plain text with Markdown syntax escaped; underscores inside words are not syntax and stay readable."""
    return re.sub(r"[\\`*\[\]<&|~$]|(?<![^\W_])_|_(?![^\W_])", r"\\\g<0>", re.sub(r"\s+", " ", text))


def _md_span(text: str, cell: bool) -> str:
    """A code span: fenced by more backticks than it contains, padded where CommonMark would strip or merge.

    Table cells are split before code spans are read, so pipes are escaped there. Parsers disagree
    on an escaped pipe after a backslash, so such text becomes a ``<code>`` element instead.
    """
    if cell and "\\|" in text:
        return f"<code>{_md_text(text)}</code>"
    text = text.replace("|", "\\|") if cell else text
    fence = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    pad = " " if "`" in (text[0], text[-1]) or (text[0] == text[-1] == " " and text.strip()) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _md_line(line: Line, *, cell: bool = False) -> str:
    out = []
    for item in line:
        if isinstance(item, str):
            out.append(_md_text(item))
        elif isinstance(item, _Code):
            spans = [(_md_span(text, cell), mark) for text, mark in item.parts]
            out += [f"**{span}**" if mark else span for span, mark in spans]
        elif isinstance(item, _Strong):
            text = item.text.rstrip()
            out.append(f"**{_md_text(text)}**{item.text[len(text):]}")
        else:
            out.append(item.markdown)
    return "".join(out)


def _md_block(block: Block) -> str:
    if isinstance(block, _Heading):
        return f"{'#' * block.level} {_md_text(block.text)}\n"
    if isinstance(block, _Para):
        return _md_line(block.line) + "\n"
    if isinstance(block, _Items):
        return "".join(f"- {_md_line(line)}\n" for line in block.lines)
    if not block.rows:
        return _md_text(block.empty) + "\n"
    rows = [[_md_text(h) for h in block.headers], ["---"] * len(block.headers)]
    rows += [[_md_line(cell, cell=True) for cell in row] for row in block.rows]
    return "".join("| " + " | ".join(row) + " |\n" for row in rows)


def render_markdown(results: Mapping[str, Any]) -> str:
    title = "# Mutation campaign " + _md_line([_code(results["campaign"])]) + "\n"
    return "\n".join([title, *map(_md_block, _header(results) + _sections(results))])


# -- HTML --------------------------------------------------------------------

def _html_line(line: Line) -> str:
    out = []
    for item in line:
        if isinstance(item, str):
            out.append(escape(item))
        elif isinstance(item, _Code):
            out.append("<code>" + "".join(f"<{mark}>{escape(text)}</{mark}>" if mark else escape(text)
                                          for text, mark in item.parts) + "</code>")
        elif isinstance(item, _Strong):
            css = f' class="{escape(item.css)}"' if item.css else ""
            out.append(f"<strong{css}>{escape(item.text)}</strong>")
        else:
            out.append(item.html)
    return "".join(out)


def _html_block(block: Block) -> str:
    if isinstance(block, _Heading):
        return f'<h{block.level} id="{escape(block.id)}">{escape(block.text)}</h{block.level}>'
    if isinstance(block, _Para):
        return f'<p class="{escape(block.css or "muted")}">{_html_line(block.line)}</p>'
    if isinstance(block, _Items):
        return "<ul>" + "".join(f"<li>{_html_line(line)}</li>" for line in block.lines) + "</ul>"
    if not block.rows:
        return f"<p>{escape(block.empty)}</p>"
    head = "".join(f'<th scope="col">{escape(h)}</th>' for h in block.headers)
    body = "".join(f'<tr><th scope="row">{_html_line(row[0])}</th>'
                   + "".join(f"<td>{_html_line(cell)}</td>" for cell in row[1:]) + "</tr>" for row in block.rows)
    caption = escape(block.caption)
    return (f'<div class="wrap" role="region" aria-label="{caption}" tabindex="0"><table><caption>{caption}</caption>'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _all_mutants(results: Mapping[str, Any]) -> str:
    files: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for m in sorted(results["mutants"], key=_position):
        files[m["file"]].append(m)
    out = []
    for file, mutants in files.items():
        tally = Counter(m["status"] for m in mutants)
        order = [s for s in STATUSES if s in tally] + sorted(set(tally) - set(STATUSES))
        rows: list[list[Line]] = []
        for m in mutants:
            status = _Strong(m["status"], f"s-{m['status']}" if m["status"] in STATUSES else "")
            where = m.get("subsystem") or NO_SUBSYSTEM
            rows.append([[_code(m["id"])], [f"{m['line']}:{m['column']}"], [status],
                         [where + (f" ({m['interface']})" if m.get("interface") else "")],
                         [_code(m["operator"]), _BREAK, str(m["description"])], _change(m), _details(m)])
        table = _Table(f"Mutants in {file}", ["Mutant", "Line", "Status", "Subsystem", "Operator", "Change", "Result"], rows)
        out.append(f"<details><summary><code>{escape(file)}</code>: {_plural(len(mutants), 'mutant')} "
                   f"({escape(', '.join(f'{tally[s]} {s}' for s in order))})</summary>{_html_block(table)}</details>")
    return "".join(out) or "<p>No mutants.</p>"


def render_html(results: Mapping[str, Any]) -> str:
    title = f"Mutation campaign {results['campaign']}"
    sections = [*_sections(results), _Heading(2, "mutants", "All mutants")]
    toc = "".join(f'<li><a href="#{escape(b.id)}">{escape(b.text)}</a></li>'
                  for b in sections if isinstance(b, _Heading) and b.level == 2)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{escape(title)}</title><style>{_STYLE}</style></head><body><main><h1>{escape(title)}</h1>"
            + "".join(map(_html_block, _header(results))) + f'<nav aria-label="Contents"><ul>{toc}</ul></nav>'
            + "".join(map(_html_block, sections)) + _all_mutants(results) + "</main></body></html>\n")
