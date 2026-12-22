"""report.html: the answer first, then evidence, origin, timeline, map, contracts and details."""

from __future__ import annotations

import json
import re

import pytest

from crosslayer.cli import main
from crosslayer.core.artifacts.report_html import _raw, render_html
from crosslayer.core.diagnosis import localize
from crosslayer.core.verdict import Verdict
from tests.core.test_localize import DESCRIPTION, result
from tests.core.test_runner import FakeAdapter, experiment, runner


def _page(tmp_path, results=(), verdict="fail", localization=None, **manifest) -> str:
    """A report over an empty bundle: what the page says without any evidence to read."""
    (tmp_path / "contracts.json").write_text(json.dumps({"contracts": []}), encoding="utf-8")
    doc = {"run_id": "r1", "verdict": verdict, "mode": "execute", "config_hash": "0" * 16, "started_at": "2026-12-01T10:00:00.000Z",
           "experiment": {"name": "demo", "seed": 1}, "adapter": {"name": "fake", "adapter_version": "1", "system": "demo"}, **manifest}
    return render_html(doc, results, {"execute": 1.0}, localization, bundle=tmp_path, system=DESCRIPTION)


def _results():
    return [
        result("bc.count", "b", "c", Verdict.FAIL, at=100),
        result("ab.ok", "a", "b", Verdict.PASS),
        result("ab.unsure", "a", "b", Verdict.INCONCLUSIVE),
    ]


def _anchors(page: str) -> list[str]:
    return re.findall(r'<h2 id="([^"]+)">', page)


def test_a_failing_report_ranks_the_origin_and_links_contracts_to_their_rows(tmp_path):
    results = _results()
    page = _page(tmp_path, results, localization=localize(DESCRIPTION, results).to_dict())
    assert _anchors(page) == ["failures", "origin", "timeline", "map", "contracts", "details"]
    assert "1 of 3 contracts failed." in page and "The fault most likely started in b" in page
    assert "Not weighed, because they were inconclusive" in page
    targets, links = set(re.findall(r' id="([^"]+)"', page)), set(re.findall(r'href="#([^"]+)"', page))
    assert {"contract-bc.count", "contract-ab.ok"} <= links <= targets


@pytest.mark.parametrize("verdict, results, says", [
    ("pass", [result("ab.ok", "a", "b", Verdict.PASS)], "1 of 1 contract held"),
    ("inconclusive", [result("ab.ok", "a", "b", Verdict.INCONCLUSIVE)], "This is not a pass."),
    ("error", [], "This says nothing about the system.")])
def test_other_verdicts_say_what_they_mean_and_name_no_origin(tmp_path, verdict, results, says):
    page = _page(tmp_path, results, verdict, errors=[{"stage": "build", "message": "no <compiler>"}] if verdict == "error" else [])
    assert says in page and "most likely started" not in page and "origin" not in _anchors(page)
    assert ("no &lt;compiler&gt;" in page) == (verdict == "error")


def test_values_are_escaped(tmp_path):
    loc = {"method": "m", "status": "confident", "reason": "<b>x</b>", "hypotheses": [
        {"subsystem": "<i>", "interface": None, "probability": 1.0,
         "evidence": [{"contract": "<c>", "role": "source", "boundary": "<i> -> y"}], "counter_evidence": []}]}
    page = _page(tmp_path, [result("x.y", "<i>", "<u>", Verdict.FAIL, at=1)], localization=loc)
    assert not re.search(r"<(b|c|i|u)>", page)
    assert "&lt;b&gt;x&lt;/b&gt;" in page and "&lt;i&gt;" in page


@pytest.mark.parametrize("ref, link", [
    ("raw_artifacts/a b.log#L3", 'href="raw_artifacts/a%20b.log"'), ("raw_artifacts/../../x#L1", None), ("javascript:alert(1)", None),
    ("https://example.com/raw_artifacts/x", None), ("raw_artifacts/..\\x", None)])
def test_only_raw_files_of_the_bundle_become_links(ref, link):
    assert (link in _raw(ref)) if link else ("<a" not in _raw(ref))


def test_a_real_failing_run_shows_the_raw_line_of_its_first_failure(tmp_path):
    res = runner(tmp_path, FakeAdapter()).run(experiment(tmp_path, faults=["lose_ack"]))
    page = (res.bundle_dir / "report.html").read_text(encoding="utf-8")
    line = (res.bundle_dir / "raw_artifacts" / "app.log").read_text(encoding="utf-8").splitlines()[0]
    assert f'<pre tabindex="0">{line}</pre>' in page and 'href="raw_artifacts/app.log"' in page
    assert "Injected fault: lose_ack in server" in page and "<svg class=\"chart wide\"" in page


def test_show_prints_top_three_and_tolerates_older_bundles(tmp_path, capsys):
    res = runner(tmp_path, FakeAdapter()).run(experiment(tmp_path))
    loc = {"method": "m", "status": "ambiguous", "hypotheses": [
        {"subsystem": s, "interface": None, "probability": p, "evidence": [], "counter_evidence": []}
        for s, p in (("a", 0.4), ("b", 0.3), ("c", 0.2), ("d", 0.1))]}
    (res.bundle_dir / "localization.json").write_text(json.dumps(loc), encoding="utf-8")
    capsys.readouterr()
    assert main(["show", str(res.bundle_dir)]) == 0
    out = capsys.readouterr().out
    assert "likely origin (ambiguous):" in out and "3. c" in out and "4. d" not in out
    assert main(["show", str(res.bundle_dir), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["localization"]["top"]) == 3
    (res.bundle_dir / "localization.json").unlink()
    assert main(["show", str(res.bundle_dir)]) == 0
    assert "likely origin" not in capsys.readouterr().out
    assert main(["show", str(res.bundle_dir), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["localization"] is None
