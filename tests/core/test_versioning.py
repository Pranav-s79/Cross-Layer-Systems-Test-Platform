"""Contract versioning and run-to-run contract change detection."""

from __future__ import annotations

import pytest

from crosslayer.core.contracts import parse_contract
from crosslayer.core.contracts.versioning import diff_contracts, render_changelog
from crosslayer.core.errors import ConfigError

BASE = {"id": "a.b", "title": "t", "owner": "team-a", "source": "s", "destination": "d",
        "rule": {"kind": "count", "select": {"event_type": "x"}, "min": 1}}


def c(**overrides):
    return parse_contract({**BASE, **overrides}, "test")


def test_version_defaults_to_one_and_is_validated():
    assert c().version == 1
    assert c(version=3).version == 3
    for bad in (0, -1, "2", True):
        with pytest.raises(ConfigError, match="version"):
            c(version=bad)


def test_identical_and_default_equivalent_contracts_have_no_changes():
    assert diff_contracts([c()], [c()]) == []
    # omitting a default is the same contract as stating it
    assert diff_contracts([c()], [c(severity="major", on_fail="fail_run", evidence=[])]) == []


def test_semantic_change_without_bump_is_a_problem():
    [change] = diff_contracts([c()], [c(rule={**BASE["rule"], "min": 2})])
    assert change.kind == "changed" and change.fields == ["rule"]
    assert "without a version bump" in change.problem


def test_semantic_change_with_bump_is_fine():
    [change] = diff_contracts([c()], [c(version=2, on_fail="warn")])
    assert change.kind == "changed" and change.fields == ["on_fail"] and change.problem is None


def test_wording_and_owner_changes_need_no_bump():
    [change] = diff_contracts([c()], [c(title="clearer", owner="team-b")])
    assert change.kind == "metadata" and change.fields == ["title", "owner"]
    assert change.problem is None and change.previous_owner == "team-a"


def test_version_going_backwards_is_a_problem():
    [change] = diff_contracts([c(version=3)], [c(version=2)])
    assert "backwards" in change.problem


def test_added_removed_and_bare_version_bump():
    changes = diff_contracts([c(), c(id="old.one")], [c(version=2), c(id="new.one")])
    assert {(x.contract_id, x.kind) for x in changes} == {
        ("a.b", "version"), ("old.one", "removed"), ("new.one", "added")}
    assert not any(x.problem for x in changes)


def test_changelog_groups_by_owner():
    text = render_changelog(diff_contracts([c()], [c(rule={**BASE["rule"], "min": 2}), c(id="z.z", owner="team-z")]))
    assert text.index("## team-a") < text.index("## team-z")
    assert "PROBLEM" in text


# -- loosening detection ------------------------------------------------------

THRESHOLD = {"kind": "threshold", "select": {"event_type": "x"}, "attribute": "a.b",
             "aggregate": "p99", "op": "<=", "value": 100}
RESPONSE = {"kind": "response", "trigger": {"event_type": "x"}, "response": {"event_type": "y"},
            "within_ms": 5}
SUCCESSIVE = {"kind": "successive", "select": {"event_type": "x"},
              "expect": "curr.attributes[\"a\"] == prev.attributes[\"a\"]"}


def loosened(old, new):
    changes = diff_contracts([old], [new])
    return [r for ch in changes for r in ch.loosened]


@pytest.mark.parametrize("old, new, fragment", [
    (c(severity="critical"), c(severity="major"), "severity lowered from critical to major"),
    (c(), c(severity="minor"), "severity lowered from major to minor"),
    (c(), c(on_fail="warn"), "on_fail relaxed"),
    (c(), c(precondition={"event_type": "boot"}), "precondition added"),
    (c(rule=THRESHOLD), c(rule={**THRESHOLD, "value": 200}), "threshold p99 <= widened from 100 to 200"),
    (c(rule={**THRESHOLD, "op": "<"}), c(rule={**THRESHOLD, "op": "<", "value": 101}), "widened"),
    (c(rule={**THRESHOLD, "op": ">="}), c(rule={**THRESHOLD, "op": ">=", "value": 50}), "widened from 100 to 50"),
    (c(rule=RESPONSE), c(rule={**RESPONSE, "within_ms": 9}), "within_ms widened from 5 to 9"),
    (c(rule=RESPONSE), c(rule={k: v for k, v in RESPONSE.items() if k != "within_ms"}), "to unbounded"),
    (c(rule={"kind": "count", "select": {"event_type": "x"}, "min": 3}),
     c(rule={"kind": "count", "select": {"event_type": "x"}, "min": 1}), "count min lowered from 3 to 1"),
    (c(rule={"kind": "count", "select": {"event_type": "x"}, "max": 3}),
     c(rule={"kind": "count", "select": {"event_type": "x"}, "max": 4}), "count max widened from 3 to 4"),
    (c(rule={"kind": "count", "select": {"event_type": "x"}, "max": 3}),
     c(rule={"kind": "count", "select": {"event_type": "x"}, "min": 0}), "count max widened from 3 to unbounded"),
    (c(rule=SUCCESSIVE), c(rule={**SUCCESSIVE, "when": "prev.attributes[\"k\"] == 1"}), "when clause added"),
])
def test_each_loosening_kind_is_reported(old, new, fragment):
    assert any(fragment in r for r in loosened(old, new))


@pytest.mark.parametrize("old, new", [
    (c(), c(severity="critical")),
    (c(on_fail="warn"), c()),
    (c(precondition={"event_type": "boot"}), c()),
    (c(rule=THRESHOLD), c(rule={**THRESHOLD, "value": 50})),
    (c(rule={**THRESHOLD, "op": ">="}), c(rule={**THRESHOLD, "op": ">=", "value": 150})),
    (c(rule=THRESHOLD), c(rule={**THRESHOLD, "value": 100})),
    (c(rule=RESPONSE), c(rule={**RESPONSE, "within_ms": 2})),
    (c(rule={k: v for k, v in RESPONSE.items() if k != "within_ms"}), c(rule=RESPONSE)),
    (c(rule={"kind": "count", "select": {"event_type": "x"}, "min": 1}),
     c(rule={"kind": "count", "select": {"event_type": "x"}, "min": 3})),
    (c(rule={"kind": "count", "select": {"event_type": "x"}, "max": 4}),
     c(rule={"kind": "count", "select": {"event_type": "x"}, "max": 3})),
    (c(rule={**SUCCESSIVE, "when": "prev.attributes[\"k\"] == 1"}), c(rule=SUCCESSIVE)),
    (c(), c(title="reworded")),
])
def test_tightening_and_wording_changes_are_not_loosening(old, new):
    assert loosened(old, new) == []


def test_removed_contract_is_loosened_and_added_is_not():
    [added, removed] = diff_contracts([c(id="old.one")], [c(id="new.one")])  # sorted by id
    assert removed.kind == "removed" and removed.loosened == ["contract removed"]
    assert added.kind == "added" and added.loosened == []


def test_threshold_with_changed_operator_or_aggregate_is_not_compared():
    assert loosened(c(rule=THRESHOLD), c(rule={**THRESHOLD, "op": "<", "value": 500})) == []
    assert loosened(c(rule=THRESHOLD), c(rule={**THRESHOLD, "aggregate": "max", "value": 500})) == []


def test_describe_mentions_the_loosening():
    [change] = diff_contracts([c(rule=THRESHOLD)], [c(version=2, rule={**THRESHOLD, "value": 200})])
    assert "loosened: threshold p99 <= widened from 100 to 200" in change.describe()
