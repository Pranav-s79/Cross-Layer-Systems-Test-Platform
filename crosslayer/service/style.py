"""The one style sheet. Colors are roles, set once for light and once for dark."""

CSS = """
:root{color-scheme:light dark;--page:#f9f9f9;--surface:#fff;--ink:#191919;--soft:#5c5c5c;--line:#d9d9d9;--link:#1757ac;
--good:#0a7d1b;--bad:#c22f30;--warn:#8a5a00;--err:#6a4ce2;--d1:#9dc8f7;--d2:#519ced;--d3:#2370cd;--d4:#0e3d7e;--hit:#fdeecb}
@media(prefers-color-scheme:dark){:root{--page:#0b0b0b;--surface:#191919;--ink:#efefef;--soft:#a8a8a8;--line:#383838;--link:#84b9f3;
--good:#3cc650;--bad:#f07677;--warn:#fbb315;--err:#a99bf3;--d1:#0f4a96;--d2:#2370cd;--d3:#519ced;--d4:#b6d5f8;--hit:#3d3110}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
header{display:flex;flex-wrap:wrap;gap:8px 24px;align-items:center;padding:10px 20px;background:var(--surface);border-bottom:1px solid var(--line)}
.brand{font-weight:700}
nav{flex:1}nav ul{display:flex;flex-wrap:wrap;gap:4px 18px;list-style:none;margin:0;padding:0}
nav a[aria-current]{font-weight:700;color:var(--ink);text-decoration-thickness:2px}
.who{font-size:.875rem}
main{max-width:1200px;margin:auto;padding:16px 20px 56px}
h1{font-size:1.6rem;margin:8px 0;overflow-wrap:anywhere}h2{font-size:1.2rem;margin:32px 0 8px}h3{font-size:1rem;margin:20px 0 6px}
a{color:var(--link)}
:focus-visible{outline:3px solid var(--link);outline-offset:2px}
.skip{position:absolute;left:-999px}.skip:focus{left:8px;top:8px;padding:8px;background:var(--surface);z-index:1}
.muted{color:var(--soft)}
code,pre{font-family:ui-monospace,Consolas,monospace;font-size:.875em;overflow-wrap:anywhere}
pre{background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:12px;overflow:auto;max-height:480px;white-space:pre-wrap}
.scroll{overflow-x:auto;background:var(--surface);border:1px solid var(--line);border-radius:6px}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;vertical-align:top;padding:7px 12px;border-bottom:1px solid var(--line)}
tbody tr:last-child>*{border-bottom:0}thead th{color:var(--soft);font-weight:600;white-space:nowrap}
tr:target,tr.hit{background:var(--hit)}
.raw th{color:var(--soft);text-align:right;width:1%;font-weight:400}.raw td,.raw th{padding:1px 12px;border:0}.raw code{white-space:pre-wrap}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:12px 0}dt{color:var(--soft);font-size:.8rem}dd{margin:0;overflow-wrap:anywhere}
.verdict{white-space:nowrap;font-weight:600}.v-pass{color:var(--good)}.v-fail{color:var(--bad)}.v-error{color:var(--err)}
.v-inconclusive,.v-skipped{color:var(--warn)}
.alert{border-left:4px solid var(--bad);background:var(--surface);padding:10px 14px}
details{margin:6px 0}summary{cursor:pointer}
form.stack{display:grid;gap:8px;max-width:420px}form.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0}
form.inline{display:inline-block;margin:12px 8px 0 0}
input,select,button{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--soft);border-radius:6px;padding:6px 10px;max-width:100%}
button{cursor:pointer;background:var(--ink);color:var(--surface);border-color:var(--ink)}button.plain,.who button{background:var(--surface);color:var(--ink)}
figure{margin:8px 0;overflow-x:auto;background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:8px}
.chart{display:block;width:100%;min-width:640px;height:auto;font:12px system-ui,sans-serif}.graph{max-width:960px}
.chart text{fill:var(--ink)}.chart .axis,.chart .rank{fill:var(--soft);font-size:11px}
.grid{stroke:var(--line);stroke-width:1}
.d1{fill:var(--d1)}.d2{fill:var(--d2)}.d3{fill:var(--d3)}.d4{fill:var(--d4)}
.violation line{stroke:var(--bad);stroke-width:2}.violation path{fill:var(--bad)}.violation text{font-size:11px;font-weight:600}
.edge{fill:none;stroke:var(--soft);stroke-width:1.5}.edge.contract{stroke-dasharray:5 4}.edge.failing{stroke:var(--bad);stroke-width:3}
.head{fill:var(--soft)}.bad-head{fill:var(--bad)}
.node rect{fill:var(--page);stroke:var(--soft);stroke-width:1.5}
.suspect1 rect,.suspect2 rect,.suspect3 rect{stroke:var(--bad)}.suspect1 rect{stroke-width:4}.suspect2 rect{stroke-width:2.5}
@media(forced-colors:active){.verdict,.violation path,.edge{forced-color-adjust:auto}}
"""
