"""``crosslayer compare --fail-on-change``: gate CI on the candidate behaving like the baseline."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.orchestrator.compare import compare_bundles

ROOT = Path(__file__).resolve().parents[1] / "experiments" / "reference"


def _run(tmp_path: Path, name: str) -> Path:
    out = tmp_path / name
    main(["run", str(ROOT / f"{name}.yaml"), "--out", str(out), "--quiet"])
    [bundle] = [p for p in out.iterdir() if p.is_dir()]
    return bundle


@pytest.fixture(scope="module")
def bundles(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fail_on_change")
    return _run(tmp, "baseline"), _run(tmp, "fault_silent_drop")


def _copy(bundle: Path, dest: Path) -> Path:
    shutil.copytree(bundle, dest)
    return dest


def _edit(bundle: Path, name: str, fn) -> None:
    path = bundle / name
    doc = json.loads(path.read_text())
    fn(doc)
    path.write_text(json.dumps(doc))


def _compare(capsys, base: Path, cand: Path, *flags: str) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["compare", str(base), str(cand), *flags])
    return code, capsys.readouterr().out


def test_identical_bundles_exit_zero_under_both_modes(bundles, tmp_path, capsys):
    base, _ = bundles
    twin = _copy(base, tmp_path / "twin")
    for flag in ("--fail-on-change", "--fail-on-change=verdict", "--fail-on-change=any"):
        code, out = _compare(capsys, base, twin, flag)
        assert code == 0
        assert "changed (" in out and out.rstrip().endswith(": no")


def test_faulted_candidate_exits_one_under_both_modes(bundles, capsys):
    base, faulted = bundles
    for flag in ("--fail-on-change", "--fail-on-change=any"):
        code, _ = _compare(capsys, base, faulted, flag)
        assert code == 1


def test_a_fix_is_a_change_even_though_it_is_not_a_regression(bundles, capsys):
    base, faulted = bundles
    assert _compare(capsys, faulted, base)[0] == 0  # fixed contracts: not a regression
    assert _compare(capsys, faulted, base, "--fail-on-change")[0] == 1


def test_without_the_flag_nothing_changes(bundles, tmp_path, capsys):
    base, _ = bundles
    twin = _copy(base, tmp_path / "twin")
    _edit(twin, "manifest.json", lambda m: m["events"].__setitem__("fingerprint", "0" * 16))
    code, out = _compare(capsys, base, twin)
    assert code == 0 and "changed (" not in out
    _, doc = _compare_json(capsys, base, twin)
    assert "changed" not in doc


def test_fingerprint_only_difference(bundles, tmp_path, capsys):
    base, _ = bundles
    twin = _copy(base, tmp_path / "twin")
    _edit(twin, "manifest.json", lambda m: m["events"].__setitem__("fingerprint", "0" * 16))
    assert _compare(capsys, base, twin, "--fail-on-change=verdict")[0] == 0
    assert _compare(capsys, base, twin, "--fail-on-change=any")[0] == 1


def test_violation_count_only_difference(bundles, tmp_path, capsys):
    base, _ = bundles
    twin = _copy(base, tmp_path / "twin")

    def add_violation(doc):
        doc["contracts"][0]["result"]["stats"]["violations"] = 1

    _edit(twin, "contracts.json", add_violation)
    assert compare_bundles(base, twin).changed("verdict") is False
    assert compare_bundles(base, twin).changed("any") is True
    assert _compare(capsys, base, twin, "--fail-on-change")[0] == 0
    assert _compare(capsys, base, twin, "--fail-on-change=any")[0] == 1


def test_violations_past_the_stored_findings_are_compared(bundles, tmp_path):
    """A bundle keeps 50 findings per kind, so 60 and 600 violations store the same list."""
    base, cand = (_copy(bundles[0], tmp_path / name) for name in ("few", "many"))
    for bundle, total in ((base, 60), (cand, 600)):
        def fill(doc, total=total):
            result = doc["contracts"][0]["result"]
            result["findings"] = [{"kind": "violation", "message": "synthetic"}] * 50
            result["stats"]["violations"] = total
        _edit(bundle, "contracts.json", fill)
    assert compare_bundles(base, cand).changed("any") is True


def test_bundles_without_a_violation_count_use_their_findings(bundles, tmp_path):
    base, twin = bundles[0], _copy(bundles[0], tmp_path / "twin")

    def fill(doc):
        result = doc["contracts"][0]["result"]
        result["stats"].pop("violations", None)
        result["findings"] = [{"kind": "violation", "message": "synthetic"}]
    _edit(twin, "contracts.json", fill)
    assert compare_bundles(base, twin).changed("any") is True


def test_contract_present_on_one_side_only_is_a_verdict_change(bundles, tmp_path, capsys):
    base, _ = bundles
    twin = _copy(base, tmp_path / "twin")
    _edit(twin, "contracts.json", lambda d: d["contracts"].pop())
    assert _compare(capsys, base, twin, "--fail-on-change")[0] == 1


def _compare_json(capsys, base, cand, *flags):
    code, out = _compare(capsys, base, cand, "--json", *flags)
    return code, json.loads(out)


def test_json_gains_changed_boolean(bundles, tmp_path, capsys):
    base, faulted = bundles
    twin = _copy(base, tmp_path / "twin")
    code, doc = _compare_json(capsys, base, twin, "--fail-on-change")
    assert (code, doc["changed"]) == (0, False)
    code, doc = _compare_json(capsys, base, faulted, "--fail-on-change=any")
    assert (code, doc["changed"]) == (1, True)


def test_unknown_mode_is_rejected_at_parse_time(bundles, capsys):
    base, faulted = bundles
    with pytest.raises(SystemExit) as exc:
        main(["compare", str(base), str(faulted), "--fail-on-change=sometimes"])
    assert exc.value.code == 4
    assert "verdict" in capsys.readouterr().err


def test_unreadable_bundle_still_exits_four(tmp_path, bundles, capsys):
    base, _ = bundles
    assert main(["compare", str(base), str(tmp_path / "missing"), "--fail-on-change"]) == 4
