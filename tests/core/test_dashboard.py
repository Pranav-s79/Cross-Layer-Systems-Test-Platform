"""The results dashboard: sections, escaping, determinism, and the CLI."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.results import dashboard_data, render_dashboard, render_dashboard_data
from crosslayer.core.results.dashboard import (
    failing_by_owner,
    health_by_day,
    latest_per_series,
    localization_by_day,
    truth_of,
)

from .test_regressions import run

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments" / "reference"


def with_extras(r, *, owners=None, faults=None, truth=None, hyps=None, day=None):
    r = dict(r)
    if day:
        r["started_at"] = f"{day}T00:{r['run_id'][1:].zfill(2)}:00.000Z"
    for c in r["contracts"]:
        c["owner"] = (owners or {}).get(c["contract_id"])
        c["severity"] = "error"
        c["summary"] = f"summary of {c['contract_id']}"
    r["faults"], r["ground_truth"] = faults or [], truth
    r["hypotheses"] = [{"rank": i, "subsystem": s, "interface": None, "probability": 0.5}
                       for i, s in enumerate(hyps or [], start=1)]
    return r


def test_health_counts_runs_per_day_and_keeps_unknown_verdicts_visible():
    runs = [with_extras(run(1), day="2026-11-01"), with_extras(run(2, "fail"), day="2026-11-01"),
            with_extras(run(3), day="2026-11-02"), with_extras(run(4, "weird"), day="2026-11-02")]
    days, counts = health_by_day(runs)
    assert days == ["2026-11-01", "2026-11-02"]
    assert counts["pass"] == [1, 1] and counts["fail"] == [1, 0] and counts["inconclusive"] == [0, 1]


def test_failing_contracts_come_from_the_latest_run_grouped_by_owner():
    old = with_extras(run(1, "fail", {"a": ("fail", 5)}), owners={"a": "alice"})
    new = with_extras(run(2, "fail", {"a": ("fail", 5), "b": ("error", None), "c": ("pass", None)}),
                      owners={"a": "alice", "b": None})
    other = with_extras(run(3, "fail", {"d": ("fail", 1)}, seed=2), owners={"d": "bob"})
    latest = latest_per_series([old, new, other])
    assert [r["run_id"] for r in latest] == ["r2", "r3"]
    owners = failing_by_owner(latest)
    assert {o: [c["contract_id"] for c in cs] for o, cs in owners.items()} == {
        "(no owner)": ["b"], "alice": ["a"], "bob": ["d"]}


def test_truth_prefers_ground_truth_then_first_labeled_fault():
    assert truth_of(with_extras(run(1))) is None
    fault = {"target_subsystem": "tx", "target_interface": "tx->rx"}
    assert truth_of(with_extras(run(1), faults=[{"kind": "x"}, fault])) == ("tx", "tx->rx")
    assert truth_of(with_extras(run(1), faults=[fault], truth={"target_subsystem": "rx"})) == ("rx", None)


def test_localization_scores_top1_and_top3_per_day_and_skips_unscorable_runs():
    truth = {"target_subsystem": "tx"}
    runs = [with_extras(run(1), truth=truth, hyps=["tx", "rx"], day="2026-11-01"),
            with_extras(run(2), truth=truth, hyps=["rx", "tx"], day="2026-11-01"),
            with_extras(run(3), truth=truth, hyps=["rx", "q", "z"], day="2026-11-02"),
            with_extras(run(4), hyps=["tx"], day="2026-11-02"),          # no truth
            with_extras(run(5), truth=truth, hyps=[], day="2026-11-02")]  # no localization
    assert localization_by_day(runs) == [{"day": "2026-11-01", "scored": 2, "top1": 1, "top3": 2},
                                         {"day": "2026-11-02", "scored": 1, "top1": 0, "top3": 0}]


def test_page_has_every_section_and_is_self_contained():
    runs = [with_extras(run(1, contracts={"a": ("pass", None)}), owners={"a": "alice"}, day="2026-11-01"),
            with_extras(run(2, "fail", {"a": ("fail", 5)}), owners={"a": "alice"}, day="2026-11-02",
                        truth={"target_subsystem": "tx"}, hyps=["tx"])]
    page = render_dashboard(runs)
    for heading in ("Suite health", "Failing contracts by owner", "Regressions", "KPI regressions", "Failure groups", "Flaky contracts",
                    "Localization accuracy"):
        assert re.search(rf'<h2 id="\w+">{heading}</h2>', page)
    assert "<code>a</code>" in page and "alice" in page and "run verdict pass -&gt; fail" in page
    assert "<script" not in page and not re.search(r"src=|href=\"[^#]", page) and "http" not in page.replace("http-equiv", "")
    assert "<title>CrossLayer dashboard</title>" in page
    assert render_dashboard(runs) == page and render_dashboard(list(reversed(runs))) == page


def test_empty_sections_say_so():
    page = render_dashboard([with_extras(run(1, contracts={"a": ("pass", None)}))])
    for text in ("No failing contracts in the latest runs.", "No regressions.", "Nothing flaky.", "No KPI was tested.", "No failing runs.",
                 "No indexed run has both a labeled fault and a localization."):
        assert text in page


def test_flaky_rows_and_untrusted_text_are_escaped():
    a = with_extras(run(1, contracts={"<b>x</b>": ("pass", None)}), owners={"<b>x</b>": "<i>me</i>"})
    b = with_extras(run(2, "fail", {"<b>x</b>": ("fail", 5)}), owners={"<b>x</b>": "<i>me</i>"})
    page = render_dashboard([a, b], title="<script>x</script>")
    assert "<b>x</b>" not in page and "<i>me</i>" not in page and "<script>x" not in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page and "2 flaky." in page


def test_kpi_regressions_and_failure_groups_are_shown_escaped():
    def measured(n, value, build, message=None):
        r = with_extras(run(n, *(("fail", {"<b>lat</b>": ("fail", 5)}) if message else ("pass", {"<b>lat</b>": ("pass", None)}))),
                        owners={"<b>lat</b>": "<i>me</i>"})
        r["contracts"][0]["message"] = message
        return {**r, "build": build, "kpis": [{"contract_id": "<b>lat</b>", "kpi": "p99", "value": value, "unit": "us",
                                                "better": "lower", "bound": None}]}

    healthy = [measured(n, 100.0 + n % 6, f"<b{n > 6}>") for n in range(1, 13)]
    page = render_dashboard(healthy)
    assert "No KPI regressions." in page and "1 KPI tested, 0 could not be judged" in page and "No failing runs." in page
    slower = [measured(n, 200.0 + n, "<v2>", "<u>late</u> by 5 ms") for n in range(13, 19)]
    data = dashboard_data(healthy + slower)
    assert [k["first_bad"]["build"] for k in data["kpi"]["regressions"]] == ["<v2>"]
    assert [g["size"] for g in data["failure_groups"]] == [6]
    page = render_dashboard_data(data)
    assert "KPI regressions</span><strong>1</strong>" in page and "&lt;v2&gt; (<code>r13</code>)" in page
    assert "&lt;b&gt;lat&lt;/b&gt; failed first: &lt;u&gt;late&lt;/u&gt;" in page
    assert not re.search(r"<(b|i|u|v2|bTrue)>", page)


@pytest.fixture(scope="module")
def real_db(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("dash")
    for name in ("baseline.yaml", "fault_silent_drop.yaml"):
        main(["run", str(EXPERIMENTS / name), "--out", str(out / "runs"), "--quiet"])
    db = out / "index.sqlite"
    assert main(["index", "add", str(out / "runs"), "--db", str(db)]) == 0
    return db


def test_cli_writes_dashboard_from_real_bundles(real_db, tmp_path, capsys):
    out = tmp_path / "sub" / "dash.html"
    assert main(["dashboard", "--db", str(real_db), "--out", str(out), "--title", "Ref"]) == 0
    assert "2 run(s)" in capsys.readouterr().out
    page = out.read_text(encoding="utf-8")
    assert "<title>Ref</title>" in page and "sensor-pipeline-silent-drop" in page
    assert "Overall: 1/1 top-1" in page  # the labeled fault run is localized
    assert main(["dashboard", "--db", str(real_db), "--out", str(out), "--experiment", "nope"]) == 4


def test_cli_without_an_index_or_with_an_unwritable_target_is_a_config_error(real_db, tmp_path, capsys):
    assert main(["dashboard", "--db", str(tmp_path / "missing.sqlite"), "--out", str(tmp_path / "d.html")]) == 4
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert main(["dashboard", "--db", str(real_db), "--out", str(blocker / "d.html")]) == 4
    assert "cannot write the dashboard" in capsys.readouterr().err


def test_data_is_json_and_the_page_is_rendered_from_it():
    a = with_extras(run(1, contracts={"a": ("pass", None)}), owners={"a": "alice"}, day="2026-11-01")
    b = with_extras(run(2, "fail", {"a": ("fail", 5)}), owners={"a": "alice"}, day="2026-11-02",
                    truth={"target_subsystem": "tx"}, hyps=["tx"])
    data = dashboard_data([b, a])
    assert json.loads(json.dumps(data)) == data
    assert render_dashboard_data(data) == render_dashboard([a, b])
    assert data["summary"] == {"runs": 2, "series": 1, "failing_series": 1, "regressions": 2, "flaky": 2,
                               "data_through": b["started_at"]}
    assert [h["day"] for h in data["health"]] == ["2026-11-01", "2026-11-02"]
    assert data["failing_by_owner"][0]["owner"] == "alice"
    assert data["failing_by_owner"][0]["contracts"][0]["contract_id"] == "a"
    assert {r["subject"] for r in data["regressions"]} == {"run", "a"}
    assert {f["subject"] for f in data["flaky"]["findings"]} == {"run", "a"}
    assert data["localization"] == {"scored": 1, "top1": 1, "top3": 1,
                                    "days": [{"day": "2026-11-02", "scored": 1, "top1": 1, "top3": 1}]}


def test_empty_data_has_empty_lists_and_still_renders():
    data = dashboard_data([])
    assert data["summary"]["runs"] == 0 and data["summary"]["data_through"] is None
    assert data["health"] == [] and data["failing_by_owner"] == [] and data["regressions"] == []
    assert data["flaky"] == {"checked": 0, "findings": []}
    assert data["localization"] == {"scored": 0, "top1": 0, "top3": 0, "days": []}
    assert "No runs." in render_dashboard_data(data)


def test_cli_json_matches_the_written_page(real_db, tmp_path, capsys):
    out = tmp_path / "d.html"
    assert main(["dashboard", "--db", str(real_db), "--out", str(out), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)  # stdout is only the document
    page = out.read_text(encoding="utf-8")
    assert page == render_dashboard_data(data)
    assert data["summary"]["runs"] == 2
    assert f"<strong>{data['summary']['runs']}</strong>" in page
    day = data["health"][0]["day"]  # health and localization each list the day once
    assert len(data["health"]) == 1 and page.count(f'<tr><th scope="row">{day}</th>') == 2
    assert data["localization"]["scored"] == 1 and "Overall: 1/1 top-1" in page


def test_experiments_list_failing_ones_first_with_their_last_runs_oldest_first():
    runs = [with_extras(run(n, "fail" if n == 2 else "pass", seed=1)) for n in range(1, 16)]
    runs += [with_extras(run(20, seed=2)), with_extras(run(21, "error", seed=2))]
    series = dashboard_data(list(reversed(runs)))["series"]
    assert [(r["seed"], r["verdict"], r["run_id"], r["runs"]) for r in series] == [(2, "error", "r21", 2), (1, "pass", "r15", 15)]
    assert series[0]["history"] == ["pass", "error"] and series[1]["history"] == ["pass"] * 12


@pytest.mark.parametrize("verdict, answer, tone", [
    ("pass", "No failure in the latest run of 1 experiment.", "banner t-good"), ("fail", "1 of 1 experiment failed", "banner t-bad"),
    ("inconclusive", "No failure in the latest run of 1 experiment.", 'banner"')])
def test_the_headline_is_green_only_if_every_latest_run_passed(verdict, answer, tone):
    page = render_dashboard([with_extras(run(1, verdict))])
    assert answer in page and f'<div class="{tone}' in page


def test_the_chart_needs_three_days_and_its_numbers_are_in_the_table():
    runs = [with_extras(run(n, "fail" if n == 2 else "pass"), day=f"2026-11-0{n}") for n in (1, 2, 3)]
    assert "<figure" not in render_dashboard(runs[:2]) and "2026-11-02: 1 fail" in render_dashboard(runs)


def test_cli_json_with_nothing_indexed_is_empty_lists_not_an_error(real_db, tmp_path, capsys):
    out = tmp_path / "d.html"
    assert main(["dashboard", "--db", str(real_db), "--out", str(out), "--experiment", "nope", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["runs"] == 0 and data["health"] == [] and data["failing_by_owner"] == []
    assert out.exists() and "No runs." in out.read_text(encoding="utf-8")
