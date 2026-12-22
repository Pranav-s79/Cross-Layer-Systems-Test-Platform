"""Waivers: what a known failure may excuse, what it may not, and that every report shows it."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.contracts.waivers import load_waivers, parse_waivers
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator import ExperimentRunner
from crosslayer.core.orchestrator.suite import SuiteRunner, load_suite, render_suite_junit, render_suite_summary, render_suite_summary_md
from crosslayer.core.results.flaky import find_flaky, suggest_waivers
from tests.core.test_runner import CONTRACTS, FakeAdapter

REFERENCE = Path(__file__).resolve().parents[2] / "experiments" / "reference"
ACKED = {"contract": "demo.req_acked", "reason": "FW-12", "approver": "ana", "expires": "2027-01-31"}
ORDERED = {"id": "demo.no_nack", "title": "Nothing is refused", "owner": "team-net", "source": "client",
           "destination": "server", "rule": {"kind": "count", "select": {"event_type": "nack"}, "max": 0}}


def _waivers(*entries):
    return parse_waivers({"schema_version": 1, "waivers": list(entries)}, "waivers.yaml")


def _run(tmp_path, waivers=(), lines=("0 req 1",), today="2027-01-31", extra=(), only=None, retries=0):
    """A baseline whose request is never acknowledged, unless ``lines`` says otherwise, plus ``extra`` entries."""
    entries = [{"id": "base", "expect": "pass"}, *extra]
    for e in entries:
        doc = {"schema_version": 1, "name": f"demo-{e['id']}", "adapter": "fake", "seed": 1,
               "contracts": [*CONTRACTS, ORDERED], "faults": e.pop("faults", [])}
        (tmp_path / f"{e['id']}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        e["path"] = f"{e['id']}.yaml"
    path = tmp_path / "suite.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "name": "s", "experiments": entries}), encoding="utf-8")
    runner = SuiteRunner(
        tmp_path / "out", waivers=waivers, retries=retries,
        clock=lambda: datetime.fromisoformat(f"{today}T23:59:59").replace(tzinfo=timezone.utc),
        runner_factory=lambda out: ExperimentRunner(out, adapter_loader=lambda ref: FakeAdapter(lines=lines)))
    return runner.run(load_suite(path), only=only)


def _states(outcome):
    return [state for _, state in outcome.waivers]


def test_a_waived_failure_passes_the_suite_but_the_bundle_still_says_fail_and_every_report_shows_it(tmp_path):
    (tmp_path / "strict").mkdir()
    assert not _run(tmp_path / "strict").passed
    outcome = _run(tmp_path, _waivers(ACKED))
    [base] = outcome.results
    assert outcome.passed and base.status == "met" and _states(outcome) == ["applied"]
    assert json.loads((base.bundle_dir / "manifest.json").read_text(encoding="utf-8"))["verdict"] == "fail"

    summary = json.loads((outcome.suite_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["waivers"] == [{**ACKED, "state": "applied"}]
    assert summary["experiments"][0]["attempts"][0]["waived"] == [{"violations": 1, **ACKED}]
    compact = json.loads(render_suite_summary(outcome, 1))
    assert compact["experiments"][0]["waived"] == [{"violations": 1, **ACKED}] and compact["waivers"][0]["state"] == "applied"
    for text in ((outcome.suite_dir / "report.md").read_text(encoding="utf-8"), render_suite_summary_md(outcome, 1)):
        assert "| `demo.req_acked` | applied | `base` (1 violations) | 2027-01-31 | ana | FW-12 |" in text
    junit = ET.fromstring(render_suite_junit(outcome))
    assert junit.get("failures") == "0"
    [case] = [c for c in junit.iter("testcase") if c.get("name") == "demo.req_acked" and c.get("classname") != "crosslayer.waivers"]
    assert case.find("skipped").get("message").startswith("waived demo.req_acked (until 2027-01-31, approved by ana: FW-12)")


@pytest.mark.parametrize("change, lines, today", [
    ({"expires": "2027-01-30"}, ("0 req 1",), "2027-01-31"),                      # expired yesterday
    ({"max_violations": 1}, ("0 req 1", "1 req 2"), "2027-01-31"),                # one more than was accepted
    ({}, ("0 req 1", "3 nack 1"), "2027-01-31"),                                  # another contract fails too
    ({"experiment": "other-*"}, ("0 req 1",), "2027-01-31"),                      # accepted elsewhere only
    ({}, (), "2027-01-31"),                                                       # no evidence: INCONCLUSIVE
])
def test_a_waiver_excuses_only_what_was_accepted(tmp_path, change, lines, today):
    outcome = _run(tmp_path, _waivers({**ACKED, **change}), lines, today)
    assert not outcome.passed and outcome.results[0].status == "unmet"


def test_an_execution_error_is_never_waived(tmp_path):
    waivers = _waivers(ACKED)
    (tmp_path / "e.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "name": "e", "adapter": "fake", "seed": 1, "contracts": CONTRACTS}), encoding="utf-8")
    (tmp_path / "s.yaml").write_text("schema_version: 1\nname: s\nexperiments: [{id: e, path: e.yaml}]\n", encoding="utf-8")
    outcome = SuiteRunner(tmp_path / "out", waivers=waivers, runner_factory=lambda out: ExperimentRunner(
        out, adapter_loader=lambda ref: FakeAdapter(crash_in="normalize"))).run(load_suite(tmp_path / "s.yaml"))
    assert not outcome.passed and outcome.results[0].verdict == "error"


def test_an_expired_waiver_fails_even_a_clean_suite_and_says_so(tmp_path):
    clean = ("0 req 1", "5 ack 1")
    outcome = _run(tmp_path, _waivers(ACKED), clean, today="2027-02-01")
    assert outcome.results[0].status == "met" and _states(outcome) == ["expired"] and not outcome.passed
    assert "EXPIRED waiver demo.req_acked" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")
    assert ET.parse(outcome.suite_dir / "junit.xml").getroot().get("failures") == "1"


def test_an_unused_waiver_warns_unless_the_contract_is_intermittent_or_did_not_run(tmp_path):
    clean, extra = ("0 req 1", "5 ack 1"), [{"id": "other"}]
    for i, (change, only, state) in enumerate([
        ({}, None, "unused"), ({"intermittent": True}, None, "idle"),
        ({"experiment": "demo-other"}, ["base"], "idle"),          # its experiment was not selected
        ({"contract": "demo.typo", "intermittent": True}, None, "unused"),  # names nothing that exists
    ]):
        root = tmp_path / str(i)
        root.mkdir()
        outcome = _run(root, _waivers({**ACKED, **change}), clean, extra=[dict(e) for e in extra], only=only)
        assert outcome.passed and _states(outcome) == [state]
        assert ("WARNING unused waiver" in (outcome.suite_dir / "report.md").read_text(encoding="utf-8")) == (state == "unused")


def test_a_contract_waived_in_the_baseline_cannot_prove_that_a_fault_is_detected(tmp_path):
    fault = {"id": "fault", "expect": "fail", "depends_on": ["base"], "faults": ["lose_ack"]}
    outcome = _run(tmp_path, _waivers(ACKED), extra=[dict(fault)])
    assert [r.status for r in outcome.results] == ["met", "unmet"]  # it fails without the fault as well
    assert "only demo.req_acked failed, which is waived" in outcome.results[1].note
    (tmp_path / "ok").mkdir()
    healthy = _run(tmp_path / "ok", _waivers({**ACKED, "intermittent": True}), ("0 req 1", "5 ack 1"), extra=[dict(fault)])
    assert [r.status for r in healthy.results] == ["met", "met"]  # the baseline passed, so the FAIL means something


# -- expect_contracts --------------------------------------------------------------


def test_a_fault_experiment_must_fail_for_the_reason_it_names(tmp_path):
    good = {"id": "good", "expect": "fail", "faults": ["lose_ack"], "expect_contracts": ["demo.req_acked"]}
    wrong = {**good, "id": "wrong", "expect_contracts": ["demo.no_nack"]}
    both = {**good, "id": "both", "expect_contracts": ["demo.req_acked", "demo.no_nack"]}
    outcome = _run(tmp_path, (), ("0 req 1", "5 ack 1"), extra=[good, wrong, both], retries=1)
    by_id = {r.entry.id: r for r in outcome.results}
    assert (by_id["good"].status, by_id["wrong"].status, by_id["both"].status) == ("met", "unmet", "unmet")
    assert by_id["wrong"].explain() == ("expected FAIL, got FAIL: demo.no_nack should have failed; "
                                        "failed: demo.req_acked")
    assert len(by_id["wrong"].attempts) == 2  # a mismatch is a miss, so it is retried like one


@pytest.mark.parametrize("entry, match", [
    ({"id": "x", "expect_contracts": ["demo.req_acked"]}, "only an entry with 'expect: fail'"),
    ({"id": "x", "expect": "fail", "expect_contracts": "demo.req_acked"}, "must be a list"),
    ({"id": "x", "expect": "fail", "expect_contracts": ["demo.nope"]}, r"does not evaluate: \['demo.nope'\]"),
])
def test_a_bad_expect_contracts_is_a_config_error_before_anything_runs(tmp_path, entry, match):
    with pytest.raises(ConfigError, match=match):
        _run(tmp_path, extra=[entry])
    assert not (tmp_path / "out").exists()


# -- the file and the commands -----------------------------------------------------


@pytest.mark.parametrize("change, match", [
    ({"expires": None}, "expires: must be a date"), ({"expires": "31/01/2027"}, "must be a date"),
    ({"expires": "2027-02-30"}, "must be a date"), ({"approver": " "}, "approver: must be a non-empty string"),
    ({"reason": 7}, "reason: must be"), ({"max_violations": 0}, "positive integer"), ({"max_violations": True}, "positive integer"),
    ({"intermittent": "yes"}, "true or false"), ({"contract": "demo.*"}, "not a contract id"), ({"owner": "x"}, "unknown keys"),
])
def test_an_invalid_waiver_names_the_field(change, match):
    with pytest.raises(ConfigError, match=rf"waivers\[0\].*{match}"):
        _waivers({**ACKED, **change})


def test_a_missing_expiry_a_duplicate_and_a_wrong_document_are_rejected():
    with pytest.raises(ConfigError, match=r"missing keys \['expires'\]"):
        _waivers({k: v for k, v in ACKED.items() if k != "expires"})
    with pytest.raises(ConfigError, match="waived twice"):
        _waivers(ACKED, {**ACKED, "reason": "again"})
    for doc in ([], {"waivers": []}, {"schema_version": 2, "waivers": []}, {"schema_version": 1, "waivers": {}}):
        with pytest.raises(ConfigError):
            parse_waivers(doc, "w.yaml")


def test_the_schema_accepts_and_rejects_the_same_waivers():
    jsonschema = pytest.importorskip("jsonschema")
    from crosslayer.core.schemas import SCHEMAS

    check = jsonschema.Draft202012Validator(SCHEMAS["waivers"]())
    full = {**ACKED, "experiment": "demo-*", "max_violations": 2, "intermittent": True}
    assert _waivers(full)[0].to_dict() == full and check.is_valid({"schema_version": 1, "waivers": [full, ACKED]})
    for bad in ({**ACKED, "expires": "soon"}, {**ACKED, "max_violations": 0}, {**ACKED, "extra": 1}):
        assert not check.is_valid({"schema_version": 1, "waivers": [bad]})


def _waiver_file(tmp_path, **change):
    path = tmp_path / "waivers.yaml"
    entry = {"contract": "pipeline.latency_p99", "reason": "FW-9", "approver": "ana", "expires": "2999-01-01", **change}
    path.write_text(yaml.safe_dump({"schema_version": 1, "waivers": [entry]}), encoding="utf-8")
    return path


def test_run_takes_waivers_too(tmp_path, capsys):
    slow = [str(REFERENCE / "fault_slow_consumer.yaml"), "--out", str(tmp_path / "runs")]
    path = _waiver_file(tmp_path)
    assert main(["check", str(path)]) == 0 and "1 waivers" in capsys.readouterr().out
    assert main(["run", *slow, "--waivers", str(path)]) == 1  # two other contracts fail
    assert "waived    pipeline.latency_p99" in capsys.readouterr().out
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["waivers"] += [{**doc["waivers"][0], "contract": c} for c in ("pipeline.rx_accounted", "pipeline.drop_budget")]
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    assert main(["run", *slow, "--waivers", str(path)]) == 0
    text = capsys.readouterr().out
    assert "verdict   FAIL" in text and "every failing contract is waived; exiting as PASS" in text
    assert main(["run", *slow, "--waivers", str(path), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["verdict"], result["exit_verdict"]) == ("fail", "pass")
    assert [w["state"] for w in result["waivers"]] == ["applied"] * 3

    good = [str(REFERENCE / "baseline.yaml"), "--out", str(tmp_path / "runs"), "--quiet"]
    assert main(["run", *good, "--waivers", str(_waiver_file(tmp_path, expires="2020-01-01"))]) == 1
    assert "EXPIRED waiver pipeline.latency_p99" in capsys.readouterr().out
    assert main(["run", *good, "--waivers", str(tmp_path / "none.yaml")]) == 4


def test_suite_command_prints_the_waivers(tmp_path, capsys):
    suite = [str(REFERENCE / "suite.yaml"), "--out", str(tmp_path / "runs"), "--only", "baseline"]
    assert main(["suite", *suite, "--waivers", str(_waiver_file(tmp_path))]) == 0
    assert "WARNING unused waiver pipeline.latency_p99" in capsys.readouterr().out
    assert main(["suite", *suite, "--waivers", str(_waiver_file(tmp_path, expires="2020-01-01"))]) == 1
    assert "EXPIRED waiver" in capsys.readouterr().out


def test_flaky_suggests_waivers_that_still_need_an_approver(tmp_path):
    def run(i, verdict):
        return {"run_id": f"r{i}", "started_at": f"2027-01-0{i}", "experiment": "demo", "seed": 1, "config_hash": "c",
                "verdict": verdict, "contracts": [{"contract_id": "demo.req_acked", "verdict": verdict},
                                                  {"contract_id": "demo.undecided", "verdict": ("pass", "inconclusive")[i % 2]}]}

    text = suggest_waivers(find_flaky([run(1, "pass"), run(2, "fail"), run(3, "pass")]),
                           datetime(2027, 1, 4).date())
    path = tmp_path / "w.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="approver: must be a non-empty string"):
        load_waivers(path)
    path.write_text(text.replace("approver: ''", "approver: ana"), encoding="utf-8")
    [waiver] = load_waivers(path)  # demo.undecided never failed, so there is nothing to waive
    assert (waiver.contract, waiver.experiment, waiver.intermittent) == ("demo.req_acked", "demo", True)
    assert waiver.reason == "flaky: 1 fail, 2 pass on identical configurations" and str(waiver.expires) == "2027-01-18"
