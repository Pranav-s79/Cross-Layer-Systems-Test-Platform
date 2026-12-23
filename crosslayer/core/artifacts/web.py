"""The look of every CrossLayer web page: one style sheet and the parts pages are built from.

Used by the run report, the dashboard, the mutation report and the service, so
they look and behave the same. Everything works from a file, offline, without
a script or an outside resource, and without inline styles, which the service's
content security policy forbids.

Accessibility rules the parts keep: a verdict is an icon and a word, never a
color alone; every text color has at least 4.5:1 contrast on every background
it is used on, in light and dark (``tests/core/test_web.py`` computes it); a
wide table scrolls inside a named group that takes keyboard focus; and pages reflow
to a phone, print, and follow the system's dark, reduced-motion and
forced-colors settings.
"""

from __future__ import annotations

from html import escape
from typing import Any, Iterable, Mapping, Sequence

# Text colors (good, bad, warn, err) carry words; mark colors (m-*) fill shapes. The pass and fail marks also
# differ in lightness, and failing parts of a bar are taller, so nobody has to tell red from green.
LIGHT = {
    "page": "#f5f6f8", "surface": "#ffffff", "sunken": "#eef0f3", "ink": "#15181e", "soft": "#555d69", "line": "#dde1e7",
    "edge": "#7d8592", "link": "#1757ac", "good": "#0b6623", "bad": "#b3261e", "warn": "#7a4f00", "err": "#5b3cc4",
    "good-bg": "#e4f3e7", "bad-bg": "#fdeceb", "warn-bg": "#fcf0d6", "err-bg": "#eeeafc",
    "m-pass": "#4ba56e", "m-fail": "#a81f1a", "m-error": "#8f78ea", "m-inconclusive": "#b87a00",
    "d1": "#84b9f3", "d2": "#519ced", "d3": "#2370cd", "d4": "#0e3d7e",
}
DARK = {
    "page": "#0e1013", "surface": "#16191e", "sunken": "#1f242b", "ink": "#eceef1", "soft": "#a6aeba", "line": "#2d333c",
    "edge": "#737c89", "link": "#8ab8f5", "good": "#6dd382", "bad": "#ff9a93", "warn": "#f0bd55", "err": "#bcadff",
    "good-bg": "#12291a", "bad-bg": "#381b1a", "warn-bg": "#33280f", "err-bg": "#271f45",
    "m-pass": "#23794a", "m-fail": "#ec6e66", "m-error": "#8068dd", "m-inconclusive": "#c08810",
    "d1": "#1757ac", "d2": "#2370cd", "d3": "#519ced", "d4": "#b6d5f8",
}


def _tokens(colors: Mapping[str, str]) -> str:
    return "".join(f"--{name}:{value};" for name, value in colors.items())


CSS = (
    ":root{color-scheme:light dark;" + _tokens(LIGHT) + "--mono:ui-monospace,SFMono-Regular,Consolas,'Liberation Mono',monospace}\n"
    "@media(prefers-color-scheme:dark){:root{" + _tokens(DARK) + "}}\n"
    # -- base
    """*{box-sizing:border-box}[hidden]{display:none!important}
html{scroll-padding-top:16px;scroll-behavior:smooth}
body{margin:0;background:var(--page);color:var(--ink);font:1rem/1.55 system-ui,-apple-system,'Segoe UI',sans-serif;-webkit-text-size-adjust:100%}
h1,h2,h3{line-height:1.25;letter-spacing:-.01em;overflow-wrap:anywhere;text-wrap:balance}
h1{font-size:clamp(1.5rem,1.2rem + 1.4vw,2.1rem);font-weight:680;margin:0}
h2{font-size:1.25rem;font-weight:650;margin:0 0 4px}
h3{font-size:1rem;font-weight:650;margin:20px 0 6px}
p{margin:8px 0;max-width:75ch}
a{color:var(--link);text-underline-offset:2px;text-decoration-thickness:1px}a:hover{text-decoration-thickness:2px}
:focus-visible{outline:3px solid var(--link);outline-offset:2px;border-radius:4px}
code,pre{font-family:var(--mono);font-size:.875em}code{overflow-wrap:anywhere}
pre{background:var(--sunken);border-radius:8px;padding:12px 14px;margin:8px 0;overflow:auto;max-height:480px;white-space:pre-wrap;overflow-wrap:anywhere}
.muted{color:var(--soft)}.nowrap{white-space:nowrap}.any{display:block;min-width:9rem;overflow-wrap:anywhere}.num{text-align:right;font-variant-numeric:tabular-nums}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.skip{position:absolute;left:-999px;z-index:2}.skip:focus{left:12px;top:8px;padding:10px 14px;background:var(--surface);border-radius:8px}
"""
    # -- frame: bar across the top, contents beside the sections on wide screens
    """.bar{background:var(--surface);border-bottom:1px solid var(--line)}
.bar-in{max-width:1280px;margin:auto;padding:10px 24px;display:flex;flex-wrap:wrap;gap:6px 28px;align-items:center}
.brand{display:inline-flex;align-items:center;gap:9px;font-weight:700;color:var(--ink);text-decoration:none}
.brand svg{width:22px;height:22px}
.bar nav{flex:1}.bar nav ul{display:flex;flex-wrap:wrap;gap:4px;list-style:none;margin:0;padding:0}
.bar nav a{display:block;padding:6px 12px;border-radius:7px;color:var(--soft);text-decoration:none;font-weight:550}
.bar nav a:hover{background:var(--sunken);color:var(--ink)}
.bar nav a[aria-current]{background:var(--sunken);color:var(--ink);box-shadow:inset 0 -2px var(--link)}
.who{display:flex;gap:12px;align-items:center;font-size:.875rem;color:var(--soft);margin:0}
main{max-width:1280px;margin:auto;padding:28px 24px 72px}
.layout{display:grid;gap:28px}.layout>div{min-width:0}
.toc ul{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:4px}
.toc a{display:flex;justify-content:space-between;gap:10px;padding:6px 12px;border-radius:7px;color:var(--soft);text-decoration:none;font-size:.925rem}
.toc a:hover{background:var(--sunken);color:var(--ink)}
.toc .count{font-variant-numeric:tabular-nums;color:var(--soft)}.toc .count.bad{color:var(--bad);font-weight:650}
@media(min-width:1080px){.layout{grid-template-columns:200px minmax(0,1fr)}.toc{position:sticky;top:20px;align-self:start}.toc ul{flex-direction:column}}
section{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:20px 24px 24px;margin:0 0 20px}
section>.lead{color:var(--soft);margin:0 0 14px}
"""
    # -- verdict banner, tiles, badges
    """.banner{border:1px solid var(--line);border-left:6px solid var(--tone,var(--edge));background:var(--tint,var(--surface));border-radius:12px;padding:20px 24px;margin:0 0 20px}
.banner .answer{font-size:1.125rem;margin:10px 0 0}
.t-good{--tone:var(--good);--tint:var(--good-bg)}.t-bad{--tone:var(--bad);--tint:var(--bad-bg)}
.t-warn{--tone:var(--warn);--tint:var(--warn-bg)}.t-err{--tone:var(--err);--tint:var(--err-bg)}
.head{margin:4px 0 20px}
.title{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}
.meta{display:flex;flex-wrap:wrap;gap:4px 20px;margin:12px 0 0;font-size:.875rem;color:var(--soft);max-width:none}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:0 0 20px;padding:0;list-style:none}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 18px;min-width:0}
.tile .label{color:var(--soft);font-size:.875rem;display:block}
.tile strong{display:block;font-size:1.6rem;font-weight:680;line-height:1.25;overflow-wrap:anywhere}
.tile .note{color:var(--soft);font-size:.875rem;display:block}
.badge{display:inline-flex;align-items:center;gap:6px;padding:2px 10px 2px 8px;border-radius:99px;font-size:.8125rem;font-weight:650;line-height:1.5;white-space:nowrap;color:var(--soft);background:var(--sunken)}
.badge.big{font-size:1rem;padding:4px 14px 4px 11px}
.badge.pass{color:var(--good);background:var(--good-bg)}.badge.fail{color:var(--bad);background:var(--bad-bg)}
.badge.error{color:var(--err);background:var(--err-bg)}.badge.inconclusive{color:var(--warn);background:var(--warn-bg)}
.banner .badge{background:var(--surface)}.banner .meter{margin-top:14px}
.alert,.callout{border-left:4px solid var(--tone,var(--edge));background:var(--tint,var(--sunken));border-radius:0 8px 8px 0;padding:10px 16px;margin:12px 0;max-width:none}
.empty{color:var(--soft);background:var(--sunken);border-radius:8px;padding:14px 18px;max-width:none}
"""
    # -- tables
    """.wrap{position:relative;overflow-x:auto;margin:8px 0;border:1px solid var(--line);border-radius:10px;background:var(--surface)}
table{border-collapse:collapse;width:100%;font-size:.925rem}
caption{text-align:left;padding:8px 14px;color:var(--soft);font-size:.875rem}
th,td{text-align:left;vertical-align:top;padding:9px 14px;border-bottom:1px solid var(--line)}
tbody tr:last-child>*{border-bottom:0}
thead th{color:var(--soft);font-weight:600;font-size:.8125rem;white-space:nowrap;background:var(--sunken)}
tbody th{font-weight:600}
.group th{background:var(--page);font-size:.875rem;padding-top:14px}tbody+tbody .group th{border-top:1px solid var(--line)}
tbody tr:hover{background:var(--page)}
tr:target,tr.hit,.card:target{outline:2px solid var(--link);outline-offset:-2px}tr.hit{background:var(--warn-bg)}
.sub{display:block;color:var(--soft);font-size:.875rem;font-weight:400}td code,th code{overflow-wrap:break-word}td .meter{margin-top:8px}
.raw th{color:var(--soft);text-align:right;width:1%;font-weight:400;background:none}.raw td,.raw th{padding:1px 14px;border:0}.raw code{white-space:pre-wrap}
.source td code,.source th code{white-space:pre}.source td:last-child{min-width:16rem}
del{background:var(--bad-bg)}ins{background:var(--good-bg);text-decoration-thickness:2px}.diff del,.diff ins{display:block;text-decoration:none}
.s-killed,.s-timeout{color:var(--good)}.s-survived,.s-error{color:var(--bad)}.s-inconclusive{color:var(--warn)}
"""
    # -- cards, facts, disclosure
    """.card{border:1px solid var(--line);border-left:4px solid var(--tone,var(--line));border-radius:10px;padding:14px 18px;margin:12px 0}
.card h3{margin:0;display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center}
.card .meta{margin:4px 0 0}.card p{margin:10px 0 0}.card ul{padding-left:20px;margin:8px 0}
dl.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px 24px;margin:12px 0}
.facts dt{color:var(--soft);font-size:.875rem}.facts dd{margin:0;overflow-wrap:anywhere}
details{margin:10px 0}summary{cursor:pointer;padding:4px 0;font-weight:550;width:fit-content}
details.card>summary{width:auto}
.ref{font-size:.875rem;color:var(--soft)}
"""
    # -- meters, segments, history strips
    """.meter,.segments{display:block;width:100%;min-width:80px}
.meter{height:8px;border-radius:4px;background:var(--sunken);box-shadow:inset 0 0 0 1px var(--line)}.meter rect{fill:var(--d3)}.meter.bad rect{fill:var(--m-fail)}
.segments{height:14px;margin:6px 0}.segments rect{stroke:var(--surface);stroke-width:2}
.f-pass{background:var(--m-pass);fill:var(--m-pass)}.f-fail{background:var(--m-fail);fill:var(--m-fail)}.f-error{background:var(--m-error);fill:var(--m-error)}
.f-inconclusive{background:var(--m-inconclusive);fill:var(--m-inconclusive)}.f-skipped{background:var(--edge);fill:var(--edge)}
.legend{display:flex;flex-wrap:wrap;gap:4px 18px;margin:8px 0;padding:0;list-style:none;font-size:.875rem;color:var(--soft)}
.legend li{display:flex;align-items:center;gap:7px}.legend i{width:14px;height:14px;border-radius:3px}
.strip{display:inline-flex;gap:3px;list-style:none;margin:0;padding:0;vertical-align:middle}
.strip li{width:22px;height:22px;border-radius:5px;display:grid;place-items:center;font-size:.75rem;font-weight:700;line-height:1}
.strip .pass{color:var(--good);background:var(--good-bg)}.strip .fail{color:var(--bad);background:var(--bad-bg);box-shadow:inset 0 0 0 1.5px var(--bad)}
.strip .error{color:var(--err);background:var(--err-bg);box-shadow:inset 0 0 0 1.5px var(--err)}.strip .inconclusive{color:var(--warn);background:var(--warn-bg)}
.suspects{list-style:none;padding:0;margin:12px 0;display:grid;gap:10px}
.suspects>li{border:1px solid var(--line);border-radius:10px;padding:12px 18px}.suspects>li:first-child{border-color:var(--bad);box-shadow:inset 4px 0 var(--bad)}
.suspect-head{display:grid;grid-template-columns:minmax(120px,1fr) minmax(100px,2fr) 4ch;gap:6px 16px;align-items:center}
.suspect-head strong{overflow-wrap:anywhere}
"""
    # -- forms
    """.login{max-width:440px;margin:8vh auto}.login h1{margin-bottom:16px}form.stack{display:grid;gap:10px}form.stack p{margin:0}.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin:12px 0}
form.inline{display:inline-block;margin:12px 8px 0 0}
.field{display:grid;grid-template-columns:minmax(0,1fr);max-width:100%;gap:4px;font-size:.875rem;color:var(--soft)}.filters input[type=search]{width:20rem}
input,select,button{font:inherit;font-size:1rem;color:var(--ink);background:var(--surface);border:1px solid var(--edge);border-radius:8px;padding:8px 12px;min-height:42px;max-width:100%}
button{cursor:pointer;background:var(--link);color:var(--surface);border-color:var(--link);font-weight:600}
button:hover{filter:brightness(1.08)}button.plain,.who button{background:var(--surface);color:var(--ink);border-color:var(--edge)}.who button{min-height:36px;padding:4px 14px}
input[type=radio]{min-height:0;width:20px;height:20px;margin:2px}.actions{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:12px 0 0}.actions.sticky{position:sticky;bottom:0;margin:0;padding:12px 0;background:var(--surface);border-top:1px solid var(--line);max-width:none}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0;padding:0;border:0}
.chips button{background:var(--surface);color:var(--ink);border-color:var(--edge);border-radius:99px;min-height:38px;padding:5px 15px;font-weight:550}
.chips button[aria-pressed=true]{background:var(--ink);color:var(--surface);border-color:var(--ink)}
"""
    # -- pictures
    """figure{margin:12px 0;overflow-x:auto}
.chart{display:block;width:100%;height:auto;font:12px system-ui,sans-serif}.wide{min-width:640px}.graph{max-width:960px}
.chart text{fill:var(--ink)}.chart .axis,.chart .rank{fill:var(--soft);font-size:11px}.grid{stroke:var(--line);stroke-width:1}
.d1{fill:var(--d1)}.d2{fill:var(--d2)}.d3{fill:var(--d3)}.d4{fill:var(--d4)}
.violation line{stroke:var(--bad);stroke-width:2}.violation path{fill:var(--bad)}.violation text{font-size:11px;font-weight:650}
.edge{fill:none;stroke:var(--edge);stroke-width:1.5}.edge.contract{stroke-dasharray:5 4}.edge.failing{stroke:var(--bad);stroke-width:3}
.head{fill:var(--edge)}.bad-head{fill:var(--bad)}
.node rect{fill:var(--sunken);stroke:var(--edge);stroke-width:1.5}.node text{font-size:13px;font-weight:550}
.suspect1 rect,.suspect2 rect,.suspect3 rect{stroke:var(--bad)}.suspect1 rect{stroke-width:3.5;fill:var(--bad-bg)}.suspect2 rect{stroke-width:2}.suspect3 rect{stroke-dasharray:4 3}
"""
    # -- other media
    """@media(max-width:640px){.bar-in{justify-content:space-between}.bar nav{order:3;flex:1 0 100%}main{padding:18px 14px 48px}.bar-in{padding:10px 14px}section,.banner{padding:16px}.suspect-head{grid-template-columns:1fr 5ch}.suspect-head .meter{grid-column:1/-1;grid-row:2}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
@media(forced-colors:active){.badge,.tile,.strip li{border:1px solid CanvasText}.segments,.legend i,.meter,.strip li,.chart{forced-color-adjust:none}}
@media print{body{background:#fff}.toc,.bar nav,.who,.filters,.skip,.actions{display:none}.layout{display:block}.card,tr,figure{break-inside:avoid}.wrap,pre{overflow:visible;max-height:none}table{font-size:.8rem}th,td{padding:6px 8px}td code,th code,.source td code{overflow-wrap:anywhere;white-space:pre-wrap}}
"""
)

ICONS = {"pass": "✓", "fail": "✕", "error": "!", "inconclusive": "?", "skipped": "–"}
TONES = {"pass": "good", "fail": "bad", "error": "err", "inconclusive": "warn"}
_MARK = ('<svg viewBox="0 0 22 22" aria-hidden="true" focusable="false"><rect x="1" y="3" width="14" height="4" rx="2" fill="var(--d2)"/>'
         '<rect x="4" y="9" width="14" height="4" rx="2" fill="var(--d3)"/><rect x="7" y="15" width="14" height="4" rx="2" fill="var(--link)"/></svg>')
BRAND = _MARK + "CrossLayer"


def h(value: Any) -> str:
    """Escape text for HTML content and attributes. Nothing dynamic reaches a page without it."""
    return escape("" if value is None else str(value), quote=True)


def when(text: str | None) -> str:
    """An ISO time as people read it, to the second, as text."""
    return text[:19].replace("T", " ") + " UTC" if text else "–"


def plural(n: int, noun: str) -> str:
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def badge(verdict: Any, *, big: bool = False) -> str:
    text = str(verdict)
    known = text if text in ICONS else ""
    return (f'<span class="badge {known}{" big" if big else ""}"><span aria-hidden="true">{ICONS.get(text, "?")}</span>'
            f"{h(text.capitalize())}</span>")


def tiles(items: Iterable[tuple[str, Any, str]]) -> str:
    """(label, value, note) boxes; the note is ready HTML and may be empty."""
    return '<ul class="tiles">' + "".join(
        f'<li class="tile"><span class="label">{h(label)}</span><strong>{h(value)}</strong>'
        + (f'<span class="note">{note}</span>' if note else "") + "</li>" for label, value, note in items) + "</ul>"


def facts(items: Iterable[tuple[str, str]]) -> str:
    """Term and description pairs; the descriptions are ready HTML."""
    return '<dl class="facts">' + "".join(f"<div><dt>{h(k)}</dt><dd>{v}</dd></div>" for k, v in items) + "</dl>"


def table(label: str, headers: Sequence[str], rows: Iterable[Sequence[str]], empty: str,
          ids: Sequence[str] = (), attributes: Sequence[str] = ()) -> str:
    """A table whose cells are ready HTML. The first cell of a row is its header.

    ``ids`` make rows link targets and ``attributes`` add ready markup to them. A
    header that starts with ``#`` marks a column of numbers. A row that is one
    string instead of a list of cells is a heading for the rows after it.
    """
    numeric = [t.startswith("#") for t in headers]
    body = []
    for n, row in enumerate(rows):
        if isinstance(row, str):
            body.append(f'</tbody><tbody><tr class="group"><th scope="rowgroup" colspan="{len(headers)}">{row}</th></tr>')
            continue
        mark = (f' id="{h(ids[n])}"' if ids else "") + (f" {attributes[n]}" if attributes else "")
        first, *rest = row
        body.append(f'<tr{mark}><th scope="row"{_num(numeric[0])}>{first}</th>'
                    + "".join(f"<td{_num(right)}>{cell}</td>" for cell, right in zip(rest, numeric[1:])) + "</tr>")
    if not body:
        return f'<p class="empty">{h(empty)}</p>'
    head = "".join(f'<th scope="col"{_num(right)}>{h(t.removeprefix("#"))}</th>' for t, right in zip(headers, numeric))
    return (f'<div class="wrap" role="group" aria-label="{h(label)}" tabindex="0"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>'.replace("<tbody></tbody>", ""))


def _num(right: bool) -> str:
    return ' class="num"' if right else ""


def meter(fraction: float, *, bad: bool = False) -> str:
    """A bar for a number that is printed beside it, so it is hidden from screen readers."""
    share = max(0.0, min(fraction, 1.0)) * 100
    return f'<svg class="meter{" bad" if bad else ""}" aria-hidden="true"><rect width="{share:.1f}%" height="8" rx="4"/></svg>'


def segments(counts: Mapping[str, int]) -> str:
    """One bar split by verdict, taller where something went wrong. The numbers have to be printed beside it."""
    total, x, parts = sum(counts.values()), 0.0, []
    for kind, n in counts.items():
        if n:
            y, height = (0, 14) if kind in ("fail", "error") else (3, 8)
            parts.append(f'<rect class="f-{h(kind)}" x="{x:.2f}%" y="{y}" width="{100 * n / total:.2f}%" height="{height}"/>')
            x += 100 * n / total
    return f'<svg class="segments" aria-hidden="true">{"".join(parts)}</svg>'


def legend(names: Mapping[str, str]) -> str:
    """``names`` maps a fill (a verdict) to what it stands for."""
    return '<ul class="legend">' + "".join(f'<li><i class="f-{h(k)}" aria-hidden="true"></i>{h(v)}</li>' for k, v in names.items()) + "</ul>"


def strip(verdicts: Sequence[str]) -> str:
    """Verdicts of successive runs, oldest first: an icon each, and the words for screen readers."""
    return '<ol class="strip">' + "".join(
        f'<li class="{h(v) if v in ICONS else ""}" title="{h(v)}"><span aria-hidden="true">{ICONS.get(v, "?")}</span>'
        f'<span class="sr-only">{h(v)}</span></li>' for v in verdicts) + "</ol>"


def section(anchor: str, title: str, body: str, lead: str = "") -> str:
    """``title`` and ``lead`` are text, ``body`` is ready HTML."""
    intro = f'<p class="lead">{h(lead)}</p>' if lead else ""
    return f'<section aria-labelledby="{h(anchor)}"><h2 id="{h(anchor)}">{h(title)}</h2>{intro}{body}</section>'


def contents(items: Iterable[tuple[str, str, int | None, bool]]) -> str:
    """Links to the page's sections: (anchor, title, count or None, whether the count is bad news)."""
    return '<nav class="toc" aria-label="On this page"><ul>' + "".join(
        f'<li><a href="#{h(anchor)}">{h(title)}'
        + (f' <span class="count{" bad" if bad and count else ""}">{count}</span>' if count is not None else "") + "</a></li>"
        for anchor, title, count, bad in items) + "</ul></nav>"


def frame(title: str, bar: str, body: str, head: str, end: str = "") -> str:
    """The skeleton every page shares. ``title`` is text; the rest is ready HTML."""
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'{head}<title>{h(title)}</title></head><body><a class="skip" href="#main">Skip to content</a>'
            f'<header class="bar"><div class="bar-in">{bar}</div></header><main id="main">{body}</main>{end}</body></html>\n')


def document(title: str, body: str, *, header: str = "", script: str = "") -> str:
    """A complete page that needs nothing else: style and script are inside, and the policy allows no other source."""
    policy = "default-src 'none'; style-src 'unsafe-inline'" + ("; script-src 'unsafe-inline'" if script else "")
    return frame(title, f'<span class="brand">{BRAND}</span><span class="muted">{h(header)}</span>', body,
                 f'<meta http-equiv="Content-Security-Policy" content="{policy}"><style>{CSS}</style>',
                 f"<script>{script}</script>" if script else "")
