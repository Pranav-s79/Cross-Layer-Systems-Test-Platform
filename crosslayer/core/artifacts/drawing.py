"""The timeline and the system graph of one run, as inline SVG.

Pictures only: every number in them is also in a table on the same page, and
they take their colors from the page's style sheet, so they follow light and
dark. All text is escaped; it comes from bundles.
"""

from __future__ import annotations

import json
import math
from collections import Counter, deque
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Iterable, Sequence

from crosslayer.core.artifacts.view import ContractView, RunView
from crosslayer.core.diagnosis.localize import Edge, SystemGraph
from crosslayer.core.verdict import Verdict

MAX_LANES = 24
MAX_MARKS = 200
_SLOTS = 160
_MAX_EVENT = 1 << 20


@dataclass(frozen=True)
class Mark:
    """One violation, numbered in time order as in the table beside the picture."""

    number: int
    contract_id: str
    subsystem: str
    timestamp_ns: int
    message: str
    ref: str | None


@dataclass(frozen=True)
class Timeline:
    start_ns: int
    end_ns: int
    lanes: tuple[tuple[str, int], ...]
    """(subsystem, events), in the order they first appear."""
    density: dict[tuple[str, int], int]
    """Events per (lane, time slot)."""
    marks: tuple[Mark, ...]
    unshown_marks: int
    other_lanes: int


def read_event_times(path: Path) -> list[tuple[int, str]]:
    """(time, subsystem) of each event; a line that is not an event is passed over."""
    out: list[tuple[int, str]] = []
    if not path.is_file():
        return out
    with path.open(encoding="utf-8", errors="replace") as handle:
        while line := handle.readline(_MAX_EVENT):
            try:
                doc = json.loads(line)
                time_ns, lane = doc["timestamp_ns"], doc["subsystem"]
            except (ValueError, KeyError, TypeError, RecursionError):
                continue
            if type(time_ns) is int and 0 <= time_ns < 2**63 and isinstance(lane, str):
                out.append((time_ns, lane))
    return out


def timeline(events: Sequence[tuple[int, str]], contracts: Iterable[ContractView]) -> Timeline | None:
    """Events (time, subsystem) over the run's own time, with each violation; None without a timed event."""
    found = []
    for c in contracts:
        for f in c.violations:
            at = f.timestamp_ns if f.timestamp_ns is not None else f.evidence[-1].timestamp_ns if f.evidence else None
            if at is not None and at >= 0:
                last = f.evidence[-1] if f.evidence else None
                found.append((at, c.id, last.subsystem if last else c.source, f.message, last.ref if last else None))
    found.sort(key=lambda m: (m[0], m[1]))
    marks = tuple(Mark(i, cid, lane, at, text, ref) for i, (at, cid, lane, text, ref) in enumerate(found[:MAX_MARKS], start=1))
    times = [t for t, _ in events] + [m.timestamp_ns for m in marks]
    if not times:
        return None
    start, end = min(times), max(times)
    totals = Counter(lane for _, lane in events)
    order = list(dict.fromkeys([*(lane for _, lane in events), *(m.subsystem for m in marks)]))
    if len(order) > MAX_LANES:  # the lanes with violations come first, then the busiest
        marked = {m.subsystem for m in marks}
        keep = set(sorted(order, key=lambda lane: (lane not in marked, -totals[lane], lane))[:MAX_LANES])
        order = [lane for lane in order if lane in keep]
    shown = set(order)
    density = Counter((lane, _slot(t, start, end)) for t, lane in events if lane in shown)
    return Timeline(start, end, tuple((lane, totals[lane]) for lane in order), dict(density), marks,
                    len(found) - len(marks), len(set(totals) - shown))


def _slot(at: int, start: int, end: int) -> int:
    return min(_SLOTS - 1, (at - start) * _SLOTS // max(end - start, 1))


def _label(text: str, limit: int) -> str:
    return escape(text if len(text) <= limit else text[:limit - 1] + "…")


def _tick_values(span_ns: int) -> tuple[list[int], str, float]:
    """About five round steps across the span, the unit to print and its size in ns."""
    unit, size = next((u, s) for u, s in (("s", 1e9), ("ms", 1e6), ("µs", 1e3), ("ns", 1.0)) if span_ns >= s or s == 1.0)
    raw = max(span_ns / size, 1e-9) / 5
    power = 10 ** math.floor(math.log10(raw))
    step = max(1, int(next(m for m in (1, 2, 5, 10) if m * power >= raw) * power * size))
    return list(range(0, span_ns + 1, step)), unit, size


def timeline_svg(t: Timeline) -> str:
    left, width, lane_h, top = 150, 960, 38, 12
    plot = width - left - 16
    height = top + lane_h * len(t.lanes) + 34
    span = max(t.end_ns - t.start_ns, 1)
    peak = max(t.density.values(), default=1)
    row = {lane: i for i, (lane, _) in enumerate(t.lanes)}
    out = [f'<svg class="chart wide" viewBox="0 0 {width} {height}" role="img" aria-label="Events per subsystem over time, '
           f'{len(t.lanes)} subsystems, {len(t.marks)} violations marked. The same data is in the tables below.">']
    ticks, unit, size = _tick_values(t.end_ns - t.start_ns)
    base = top + lane_h * len(t.lanes)
    for tick in ticks:
        x = left + plot * tick / span
        out.append(f'<line class="grid" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{base}"/>'
                   f'<text class="axis" x="{x:.1f}" y="{base + 16}" text-anchor="middle">{tick / size:g} {unit}</text>')
    for lane, count in t.lanes:
        y = top + lane_h * row[lane]
        out.append(f'<text class="lane" x="{left - 10}" y="{y + 29}" text-anchor="end">{_label(lane, 20)}'
                   f'<title>{escape(lane)}: {count} events</title></text>'
                   f'<line class="grid" x1="{left}" y1="{y + lane_h}" x2="{width - 16}" y2="{y + lane_h}"/>')
    slot_w = plot / _SLOTS
    for (lane, slot), count in sorted(t.density.items(), key=lambda kv: (row[kv[0][0]], kv[0][1])):
        level = 1 + min(3, int(4 * math.log1p(count) / (math.log1p(peak) + 1e-9)))  # four steps of one hue
        begin = slot * span / _SLOTS / size
        out.append(f'<rect class="d{level}" x="{left + slot * slot_w:.1f}" y="{top + lane_h * row[lane] + 18}" '
                   f'width="{max(slot_w - 1, 1):.1f}" height="14"><title>{escape(lane)}: {count} event(s) from {begin:.4g} {unit}'
                   "</title></rect>")
    groups: dict[tuple[str, int], list[Mark]] = {}
    for m in t.marks:
        groups.setdefault((m.subsystem, _slot(m.timestamp_ns, t.start_ns, t.end_ns) // 4), []).append(m)
    for (lane, _), marks in groups.items():
        if lane not in row:
            continue
        x, y = left + plot * (marks[0].timestamp_ns - t.start_ns) / span, top + lane_h * row[lane]
        numbers = str(marks[0].number) + (f"–{marks[-1].number}" if len(marks) > 1 else "")
        detail = "; ".join(f"{m.number}. {m.contract_id}: {m.message}" for m in marks[:5])
        end = x > width - 60
        out.append(f'<g class="violation"><line x1="{x:.1f}" y1="{y + 8}" x2="{x:.1f}" y2="{y + 35}"/>'
                   f'<path d="M{x - 5:.1f} {y + 5}h10l-5 8z"/>'
                   f'<text x="{x + (-8 if end else 8):.1f}" y="{y + 14}"{" text-anchor=" + chr(34) + "end" + chr(34) if end else ""}>✕ {numbers}</text>'
                   f"<title>{escape(detail)}</title></g>")
    out.append("</svg>")
    return "".join(out)


# -- system graph ----------------------------------------------------------


def edges(view: RunView) -> tuple[list[str], list[Edge], dict[tuple[str, str], list[str]]]:
    """Subsystems, the boundaries between them, and the failing contracts on each (source, destination)."""
    graph = SystemGraph(view.system, view.results())
    nodes = list(dict.fromkeys([*graph.nodes, *(n for e in graph.edges for n in (e.source, e.destination)),
                                *(s.subsystem for s in view.suspects)]))
    failing: dict[tuple[str, str], list[str]] = {}
    for c in view.contracts:
        if c.verdict is Verdict.FAIL:
            failing.setdefault((c.source, c.destination), []).append(c.id)
    return nodes, graph.edges, failing


def _columns(nodes: list[str], links: list[Edge]) -> dict[str, int]:
    """Steps from a subsystem nothing feeds. No forward edge then skips a column, so none crosses a box."""
    fed = {e.destination for e in links if e.source != e.destination}
    column: dict[str, int] = {}
    waiting = deque((n, 0) for n in nodes if n not in fed)
    while len(column) < len(nodes):
        # With nothing waiting, the rest is a loop that nothing outside feeds: start anywhere in it.
        node, step = waiting.popleft() if waiting else (next(n for n in nodes if n not in column), 0)
        if node not in column:
            column[node] = step
            waiting.extend((e.destination, step + 1) for e in links if e.source == node)
    return column


def graph_svg(view: RunView) -> str | None:
    """Boxes for subsystems, arrows for boundaries. None if there is nothing to draw or too much to read."""
    nodes, links, failing = edges(view)
    if not nodes or len(nodes) > 40 or len(links) > 200:
        return None
    column = _columns(nodes, links)
    rows: dict[int, int] = {}
    place: dict[str, tuple[int, int]] = {}
    box_w, box_h, gap_x, gap_y = 150, 48, 90, 34
    for n in nodes:
        r = rows.get(column[n], 0)
        rows[column[n]] = r + 1
        place[n] = (12 + column[n] * (box_w + gap_x), 24 + r * (box_h + gap_y))
    width = 24 + (max(column.values()) + 1) * (box_w + gap_x) - gap_x + 40  # room for arrows within the last column
    back = any(column[e.destination] < column[e.source] for e in links)  # these arrows turn below the boxes
    height = 24 + max(rows.values()) * (box_h + gap_y) - gap_y + (36 if back else 12)
    rank = {s.subsystem: i for i, s in reversed(list(enumerate(view.suspects[:3], start=1)))}
    out = [f'<svg class="chart graph" viewBox="0 0 {max(width, 480)} {height}" role="img" aria-label="System graph: {len(nodes)} '
           f'subsystems, {len(links)} boundaries. The same data is in the table below.">'
           '<defs>' + "".join(f'<marker id="{name}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="11" markerHeight="11" '
                              f'markerUnits="userSpaceOnUse" orient="auto"><path class="{name}" d="M0 0L8 4L0 8z"/></marker>'
                              for name in ("head", "bad-head")) + "</defs>"]
    for e in links:
        (x1, y1), (x2, y2) = place[e.source], place[e.destination]
        bad = failing.get((e.source, e.destination), [])
        if e.source == e.destination:
            continue
        if column[e.destination] > column[e.source]:
            a, b = (x1 + box_w, y1 + box_h // 2), (x2, y2 + box_h // 2)
            path = f"M{a[0]} {a[1]}C{a[0] + 40} {a[1]} {b[0] - 40} {b[1]} {b[0]} {b[1]}"
        elif column[e.destination] == column[e.source]:
            a, b = (x1 + box_w, y1 + box_h // 2), (x2 + box_w, y2 + box_h // 2)
            path = f"M{a[0]} {a[1]}C{a[0] + 50} {a[1]} {b[0] + 50} {b[1]} {b[0]} {b[1]}"
        else:
            a, b = (x1 + box_w // 2, y1 + box_h), (x2 + box_w // 2, y2 + box_h)
            low = max(a[1], b[1]) + 30
            path = f"M{a[0]} {a[1]}C{a[0]} {low} {b[0]} {low} {b[0]} {b[1]}"
        kind = " failing" if bad else "" if e.interface else " contract"
        note = f"{e.source} to {e.destination} ({e.name})" + (f": failing {', '.join(bad)}" if bad else "")
        out.append(f'<path class="edge{kind}" d="{path}" marker-end="url(#{"bad-head" if bad else "head"})"><title>{escape(note)}</title></path>')
    for n in nodes:
        x, y = place[n]
        suspect = next((s for s in view.suspects[:3] if s.subsystem == n), None)
        out.append(f'<g class="node{f" suspect{rank[n]}" if suspect else ""}"><rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="6"/>'
                   f'<text x="{x + box_w // 2}" y="{y + (20 if suspect else 29)}" text-anchor="middle">{_label(n, 19)}</text>'
                   + (f'<text class="rank" x="{x + box_w // 2}" y="{y + 38}" text-anchor="middle">suspect {rank[n]} · '
                      f"{suspect.probability:.0%}</text>" if suspect else "") + f"<title>{escape(n)}</title></g>")
    out.append("</svg>")
    return "".join(out)
