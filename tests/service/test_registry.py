"""A contract changes only when every team it affects says so, and never by its author alone."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml

from crosslayer.integrations import sensor_pipeline

from .conftest import PROC, RX, running


def _contract(cid: str, owner: str, *, version: int = 1, within: int = 5, title: str = "A packet is answered") -> dict:
    return {"id": cid, "title": title, "owner": owner, "source": "a", "destination": "b", "severity": "major", "version": version,
            "rule": {"kind": "response", "trigger": {"event_type": "packet.received"}, "response": {"event_type": "packet.processed"},
                     "correlate_by": "packet", "within_ms": within}}


def _document(*contracts: dict) -> bytes:
    return yaml.safe_dump({"schema_version": 1, "contracts": list(contracts)}).encode()


BOTH = (_contract("rx.one", RX), _contract("proc.one", PROC))


@pytest.fixture
def teams(tmp_path):
    with running(tmp_path / "data") as live:
        live.token("rx-lead", "reviewer", RX)
        live.token("rx-second", "reviewer", RX)
        live.token("proc-lead", "reviewer", PROC)
        live.token("rx-dev", "uploader", RX)
        live.token("vera", "viewer")
        live.token("root", "admin")
        yield live


def _propose(live, document: bytes, who: str = "rx-dev", name: str = "pipeline"):
    return live.api("POST", f"/registry/{name}/proposals", who, document)


def _publish(live, document: bytes, name: str = "pipeline") -> None:
    """Propose as somebody who approves nothing, and collect every approval."""
    made = _propose(live, document, name=name)
    assert made.status == 201, made.text
    for team in made.json["required"]:
        assert live.api("POST", f"/proposals/{made.json['id']}/approve", {RX: "rx-lead", PROC: "proc-lead"}[team]).status == 200


def _refusal(answer) -> tuple[int, str]:
    return answer.status, answer.json["error"]["code"]


# -- the rule ----------------------------------------------------------------


def test_a_proposal_is_active_only_after_every_affected_team_approved(teams):
    made = _propose(teams, _document(*BOTH))
    assert made.status == 201 and made.json["required"] == [PROC, RX] and made.json["status"] == "open"
    number = made.json["id"]
    first = teams.api("POST", f"/proposals/{number}/approve", "rx-lead").json
    assert (first["status"], first["waiting_for"]) == ("open", [PROC])
    assert teams.api("GET", "/registry/pipeline/versions/active", "vera").status == 404, "one of two is not enough"
    assert teams.api("POST", f"/proposals/{number}/approve", "proc-lead").json["status"] == "active"
    active = teams.api("GET", "/registry/pipeline/versions/active", "vera").json
    assert active["version"] == 1 and active["document"].encode() == _document(*BOTH), "the exact text that was reviewed"


def test_a_change_needs_only_the_owners_of_what_changed(teams):
    _publish(teams, _document(*BOTH))
    made = _propose(teams, _document(_contract("rx.one", RX, version=2, within=9), BOTH[1]))
    assert made.json["required"] == [RX] and [c["contract_id"] for c in made.json["changes"]] == ["rx.one"]
    assert teams.api("POST", f"/proposals/{made.json['id']}/approve", "rx-lead").json["status"] == "active"
    assert teams.api("GET", "/registry/pipeline/versions/1", "vera").json["document"].encode() == _document(*BOTH), "old versions stay"


def test_nobody_approves_their_own_proposal_whichever_token_they_use(teams):
    number = _propose(teams, _document(_contract("rx.one", RX)), "rx-lead").json["id"]
    answer = teams.api("POST", f"/proposals/{number}/approve", "rx-lead")
    assert _refusal(answer) == (403, "cannot_decide") and "own" in answer.json["error"]["message"]
    renewed = teams.token("rx-lead", "reviewer", RX)  # the same person with a second token
    assert _refusal(teams.api("POST", f"/proposals/{number}/approve", renewed)) == (403, "cannot_decide")
    assert teams.api("POST", f"/proposals/{number}/approve", "rx-second").json["status"] == "active"


@pytest.mark.parametrize("who", ["proc-lead", "root"])
def test_another_team_and_even_an_admin_cannot_approve_for_the_owner(teams, who):
    number = _propose(teams, _document(_contract("rx.one", RX))).json["id"]
    for verb in ("approve", "reject"):
        assert _refusal(teams.api("POST", f"/proposals/{number}/{verb}", who)) == (403, "cannot_decide")
    assert teams.api("GET", f"/proposals/{number}", "vera").json["status"] == "open"


def test_one_team_approving_twice_does_not_stand_in_for_the_other(teams):
    number = _propose(teams, _document(*BOTH)).json["id"]
    assert teams.api("POST", f"/proposals/{number}/approve", "rx-lead").status == 200
    assert _refusal(teams.api("POST", f"/proposals/{number}/approve", "rx-second")) == (403, "cannot_decide")
    assert teams.api("GET", f"/proposals/{number}", "vera").json["waiting_for"] == [PROC]


def test_a_team_cannot_take_over_a_contract_without_its_owner(teams):
    _publish(teams, _document(*BOTH))
    made = _propose(teams, _document(_contract("rx.one", PROC, version=2), BOTH[1]), "proc-lead")
    assert made.json["required"] == [PROC, RX]


def test_removing_a_contract_needs_its_owner(teams):
    _publish(teams, _document(*BOTH))
    assert _propose(teams, _document(BOTH[1])).json["required"] == [RX]


def test_a_rejected_proposal_is_closed_for_good(teams):
    number = _propose(teams, _document(*BOTH)).json["id"]
    assert teams.api("POST", f"/proposals/{number}/reject", "proc-lead").json["status"] == "rejected"
    assert _refusal(teams.api("POST", f"/proposals/{number}/approve", "rx-lead")) == (409, "cannot_decide")


def test_a_proposal_made_against_an_older_version_becomes_outdated(teams):
    _publish(teams, _document(*BOTH))
    slow = _propose(teams, _document(_contract("rx.one", RX, version=2, within=7), BOTH[1])).json["id"]
    _publish(teams, _document(_contract("rx.one", RX, version=2, within=8), BOTH[1]))
    assert teams.api("GET", f"/proposals/{slow}", "vera").json["status"] == "outdated"
    assert _refusal(teams.api("POST", f"/proposals/{slow}/approve", "rx-lead")) == (409, "cannot_decide")


# -- what may be proposed ----------------------------------------------------


def test_a_changed_meaning_without_a_new_version_number_is_refused(teams):
    _publish(teams, _document(*BOTH))
    answer = _propose(teams, _document(_contract("rx.one", RX, within=50), BOTH[1]))
    assert _refusal(answer) == (422, "unversioned_change") and "rx.one" in answer.json["error"]["message"]


def test_proposing_what_is_already_active_is_refused(teams):
    _publish(teams, _document(*BOTH))
    assert _refusal(_propose(teams, _document(*BOTH))) == (409, "no_change")


def test_asking_again_after_a_lost_answer_makes_no_second_proposal(teams):
    first, second = _propose(teams, _document(*BOTH)), _propose(teams, _document(*BOTH))
    assert (first.status, second.status) == (201, 200) and first.json["id"] == second.json["id"]


def test_one_contract_id_belongs_to_one_file_even_if_both_were_open_at_once(teams):
    late = _propose(teams, _document(_contract("rx.one", RX, within=6)), name="copy").json["id"]
    _publish(teams, _document(*BOTH))
    assert _refusal(_propose(teams, _document(_contract("rx.one", RX)), name="other")) == (409, "id_taken")
    assert _refusal(teams.api("POST", f"/proposals/{late}/approve", "rx-lead")) == (409, "id_taken")
    assert teams.api("GET", f"/proposals/{late}", "vera").json["approvals"] == [], "a refused approval leaves no trace"


@pytest.mark.parametrize("document", [
    b"", b"[]", b"contracts: 3", b"\xff\xfe", b"a: b: c", b"\x00", _document(BOTH[0], BOTH[0]),
    b"[" * 5000, b"{a: " * 5000,  # nesting that ends the process inside libyaml, not with an exception
    b"schema_version: 1\ncontracts: &a [*a]",
    b"a: &a [x,x,x,x,x,x,x,x,x]\n" + b"".join(b"%c: &%c [%s]\n" % (n, n, b",".join([b"*%c" % (n - 1)] * 9)) for n in range(98, 107)),
    b"schema_version: 1\ncontracts: []\nwhen: 2026-01-01",
    b"schema_version: " + b"9" * 5000,
], ids=["empty", "list", "wrong", "not-utf8", "not-yaml", "nul", "same-id-twice", "deep-list", "deep-map", "self", "alias-bomb", "date", "huge-int"])
def test_a_document_that_is_no_contract_file_is_refused_and_the_service_lives_on(shared, document):
    assert _refusal(_propose(shared, document)) == (422, "bad_contracts")
    assert shared.request("GET", "/healthz").status == 200


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    with running(tmp_path_factory.mktemp("registry") / "data") as live:
        live.token("rx-dev", "uploader", RX)
        yield live


@pytest.mark.parametrize("name", ["UPPER", "-dash", "a%2Fb", "%2e%2e", "x" * 65, "sp%20ace"])
def test_a_registry_name_is_plain(shared, name):
    assert _refusal(_propose(shared, _document(*BOTH), name=name)) == (422, "bad_name")


def test_an_approved_version_cannot_be_edited_even_in_the_database(teams):
    _publish(teams, _document(*BOTH))
    for statement in ("UPDATE contract_versions SET document = 'x'", "DELETE FROM contract_versions"):
        with pytest.raises(sqlite3.DatabaseError), teams.service.store.write() as db:
            db.execute(statement)
    assert teams.api("GET", "/registry/pipeline/versions/active", "vera").json["version"] == 1


# -- on the pages -------------------------------------------------------------


def test_the_whole_review_works_with_forms(teams):
    number = _propose(teams, _document(*BOTH)).json["id"]
    rx, proc, author = teams.browser("rx-lead"), teams.browser("proc-lead"), teams.browser("rx-dev")
    page = f"/proposals/{number}"
    assert f"{page}" in rx.get("/registry").text
    assert "/approve" not in author.get(page).text, "no button for what would be refused"
    for browser in (rx, proc):
        assert browser.request("POST", f"{page}/approve", {"csrf": browser.csrf(page)}).status == 303
    assert "active" in author.get(page).text and "/approve" not in rx.get(page).text
    shown = author.get("/registry/pipeline/active")
    assert shown.status == 200 and "rx.one" in shown.text
    who = [(actor.split(" ")[0], action) for actor, action, _, _ in teams.audit() if action.startswith("contracts.")]
    assert who == [("rx-dev", "contracts.propose"), ("rx-lead", "contracts.approve"), ("proc-lead", "contracts.approve"),
                   ("service", "contracts.activate")]


def test_a_reviewer_sees_the_exact_lines_that_change(teams):
    _publish(teams, _document(*BOTH))
    number = _propose(teams, _document(_contract("rx.one", RX, version=2, within=9), BOTH[1])).json["id"]
    text = teams.browser("rx-lead").get(f"/proposals/{number}").text
    assert "-    within_ms: 5" in text and "+    within_ms: 9" in text


def test_a_run_whose_contract_differs_from_the_approved_one_says_so(live, bundles):
    """Otherwise loosening the contract in one's own checkout would look like a pass."""
    live.token("rx-lead", "reviewer", RX)
    live.token("proc-lead", "reviewer", PROC)
    live.token("sys-lead", "reviewer", "system-test")
    leads = {RX: "rx-lead", PROC: "proc-lead", "system-test": "sys-lead"}
    text = (Path(sensor_pipeline.__file__).parent / "contracts.yaml").read_bytes()
    stricter = text.replace(b"      within_ms: 5\n", b"      within_ms: 4\n", 1)
    assert stricter != text
    live.push(bundles["pass"])
    for document, differs in ((text, []), (stricter.replace(b"    owner: firmware-rx\n", b"    owner: firmware-rx\n    version: 2\n", 1),
                                           ["pipeline.rx_accounted"])):
        made = _propose(live, document, "ci", "sensors")
        assert made.status == 201, made.text
        for team in made.json["required"]:
            live.api("POST", f"/proposals/{made.json['id']}/approve", leads[team])
        run = live.api("GET", f"/runs/{bundles['pass'].name}", "vera").json
        assert [c["contract_id"] for c in run["contracts"] if c["differs_from_approved"]] == differs
        assert ("Differs from the approved contract" in live.browser("vera").get(f"/runs/{bundles['pass'].name}").text) == bool(differs)
