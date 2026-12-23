"""A failure reaches the owner of the contract, once, signed, and nobody else."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import time

import pytest

from crosslayer.core.errors import ConfigError
from crosslayer.service import notify
from crosslayer.service.notify import Webhook, load_webhooks
from crosslayer.service.store import timestamp

from .conftest import PROC, RX, eventually, running, variant

SECRET = b"rx-shared-secret-0123456789"
DROPPED, CONSERVED = "pipeline.rx_accounted", "pipeline.counter_conservation"
ALL_PASS = {DROPPED: "pass", CONSERVED: "pass"}


def _night(n: int) -> str:
    """Nights in the past, one after the other: the service refuses a run from the future."""
    return f"2026-11-{n + 1:02}T01:00:00.000Z"


def _push(live, run) -> None:
    assert (answer := live.push(run)).status == 201, answer.text


def _statuses(live) -> list[str]:
    with live.service.store.read() as db:
        return [r["status"] for r in db.execute("SELECT status FROM deliveries ORDER BY id")]


def _settled(live) -> bool:
    return "pending" not in _statuses(live)


@pytest.fixture
def routed(tmp_path, receiver):
    """A service that knows the webhooks of two teams, and an unscoped CI token."""
    rx, proc = receiver(), receiver()
    hooks = {RX: Webhook(rx.url, SECRET), PROC: Webhook(proc.url, b"proc-shared-secret-0123456789")}
    with running(tmp_path / "data", webhooks=hooks, retry_base_s=0.02) as live:
        live.token("ci", "uploader")
        live.token("root", "admin")
        yield live, rx, proc


# -- the exit check of this service ----------------------------------------


def test_a_failing_reference_bundle_from_ci_reaches_only_the_owners_webhook_and_only_once(routed, bundles, tmp_path):
    live, rx, proc = routed
    live.token("rx-dev", "viewer", RX)
    live.token("proc-dev", "viewer", PROC)

    assert live.push(bundles["pass"]).json["verdict"] == "pass"
    eventually(lambda: _settled(live))
    assert rx.got == proc.got == [], "a clean run tells nobody"

    assert live.push(bundles["fail"]).json["verdict"] == "fail"
    assert live.push(bundles["fail"]).json["stored"] is False
    assert live.push(variant(bundles["fail"], tmp_path, "next-night", started_at=timestamp(dt.timedelta(minutes=10)))).status == 201
    eventually(lambda: len(rx.got) == 2 and _settled(live))
    time.sleep(0.2)
    assert sorted(rx.events()) == [("contract.failing", CONSERVED), ("contract.failing", DROPPED)], "one per contract, not per run"
    assert proc.got == [], "the other team hears nothing"

    told = json.loads(rx.got[0][1])
    assert told["owner"] == RX and told["run_id"] == bundles["fail"].name and told["experiment"] == "sensor-pipeline-silent-drop"
    assert told["url"] == f"{live.server.local_url}/runs/{bundles['fail'].name}"
    # Both teams' people can read the run, because both own a contract in it; the audit log has the whole story.
    assert live.api("GET", f"/runs/{told['run_id']}", "rx-dev").status == live.api("GET", f"/runs/{told['run_id']}", "proc-dev").status == 200
    sent = [e for e in live.audit() if e[1] == "notify"]
    assert len(sent) == 2 and all(e[2].endswith(f"to {RX}") and e[3] == "delivered" for e in sent)


# -- once -------------------------------------------------------------------


def test_recovery_is_told_once_and_a_new_failure_after_it_is_told_again(routed, bundles, tmp_path):
    live, rx, _ = routed
    nights = [None, ALL_PASS, ALL_PASS, None]
    for n, verdicts in enumerate(nights):
        run = variant(bundles["fail"], tmp_path, f"night-{n}", started_at=_night(n), verdicts=verdicts)
        _push(live, run)
    eventually(lambda: _settled(live))
    assert [e for e, c in rx.events() if c == DROPPED] == ["contract.failing", "contract.recovered", "contract.failing"], \
        "in the order it happened"


@pytest.mark.parametrize("verdict", ["inconclusive", "skipped"])
def test_a_run_that_proves_nothing_is_not_a_recovery(routed, bundles, tmp_path, verdict):
    live, rx, _ = routed
    unsure = {DROPPED: verdict, CONSERVED: verdict}
    for n, verdicts in enumerate([None, unsure, None]):
        _push(live, variant(bundles["fail"], tmp_path, f"run-{n}", started_at=_night(n), verdicts=verdicts))
    eventually(lambda: _settled(live))
    assert sorted(rx.events()) == [("contract.failing", CONSERVED), ("contract.failing", DROPPED)]


def test_seeds_of_one_experiment_are_one_failure_that_ends_when_all_of_them_pass(routed, bundles, tmp_path):
    live, rx, _ = routed
    for n, (seed, verdicts) in enumerate([(1, None), (2, None), (1, ALL_PASS), (2, ALL_PASS)]):
        _push(live, variant(bundles["fail"], tmp_path, f"run-{n}", seed=seed, started_at=_night(n), verdicts=verdicts))
        eventually(lambda: _settled(live))
        if n == 2:
            assert {e for e, _ in rx.events()} == {"contract.failing"}, "seed 2 still fails"
    assert [e for e, c in rx.events() if c == DROPPED] == ["contract.failing", "contract.recovered"]
    assert json.loads(rx.got[-1][1])["run_id"] == "run-3"


def test_another_experiment_with_the_same_failing_contract_is_news(routed, bundles, tmp_path):
    live, rx, _ = routed
    _push(live, bundles["fail"])
    _push(live, variant(bundles["fail"], tmp_path, "other", experiment="field_trial"))
    eventually(lambda: _settled(live))
    assert {json.loads(b)["experiment"] for _, b in rx.got} == {"sensor-pipeline-silent-drop", "field_trial"} and len(rx.got) == 4


def test_a_late_upload_of_an_older_run_says_nothing_about_now(routed, bundles, tmp_path):
    live, rx, _ = routed
    _push(live, variant(bundles["fail"], tmp_path, "newer", started_at=_night(9)))
    _push(live, variant(bundles["fail"], tmp_path, "older", started_at=_night(0), verdicts=ALL_PASS))
    eventually(lambda: _settled(live))
    assert {e for e, _ in rx.events()} == {"contract.failing"}


def test_a_failing_contract_that_changes_hands_is_news_to_its_new_owner(routed, bundles, tmp_path):
    live, rx, proc = routed

    def hand_over(doc):
        for item in doc["contracts"]:
            if item["result"]["contract_id"] == DROPPED:
                item["result"]["owner"] = item["definition"]["owner"] = PROC

    _push(live, variant(bundles["fail"], tmp_path, "before", started_at=_night(0)))
    _push(live, variant(bundles["fail"], tmp_path, "after", started_at=_night(1), contracts=hand_over))
    _push(live, variant(bundles["fail"], tmp_path, "fixed", started_at=_night(2), contracts=hand_over, verdicts=ALL_PASS))
    eventually(lambda: _settled(live))
    assert proc.events() == [("contract.failing", DROPPED), ("contract.recovered", DROPPED)]
    assert [e for e, c in rx.events() if c == DROPPED] == ["contract.failing", "contract.recovered"], "whoever was told is told it is over"


# -- signed ------------------------------------------------------------------


def test_the_receiver_can_check_who_sent_it_and_when(routed, bundles):
    live, rx, _ = routed
    _push(live, bundles["fail"])
    eventually(lambda: len(rx.got) == 2)
    headers, body = rx.got[0]
    # Written out as a receiver would, not through the service's own function.
    expected = hmac.new(SECRET, headers["X-CrossLayer-Timestamp"].encode() + b"." + body, hashlib.sha256).hexdigest()
    assert headers["X-CrossLayer-Signature"] == f"sha256={expected}"
    assert abs(int(headers["X-CrossLayer-Timestamp"]) - time.time()) < 60
    assert headers["X-CrossLayer-Event"] == "contract.failing"
    assert len({h["X-CrossLayer-Delivery"] for h, _ in rx.got}) == 2


# -- when the receiver is not well ------------------------------------------


def test_a_failed_attempt_is_repeated_with_the_same_delivery_number(routed, bundles):
    live, rx, _ = routed
    rx.answers += [500, 503]
    _push(live, bundles["fail"])
    eventually(lambda: _settled(live))
    assert _statuses(live) == ["delivered", "delivered"] and len(rx.got) == 4
    numbers = [h["X-CrossLayer-Delivery"] for h, _ in rx.got]
    assert len(set(numbers)) == 2, "a receiver can tell a repeat from news"

    def counted() -> bool:  # just after the delivery is recorded
        text = live.request("GET", "/metrics", headers={"Authorization": f"Bearer {live.tokens['root']}"}).text
        return all(f'webhook_attempts_total{{outcome="{o}"}} 2' in text for o in ("retry", "delivered"))

    eventually(counted)


def test_recovered_never_overtakes_a_failing_that_is_still_waiting(tmp_path, bundles, receiver):
    rx = receiver()
    rx.answers = [500] * 2
    with running(tmp_path / "data", webhooks={RX: Webhook(rx.url, SECRET)}, retry_base_s=2.0) as live:
        live.token("ci", "uploader")
        _push(live, variant(bundles["fail"], tmp_path, "broken", started_at=_night(0)))
        eventually(lambda: len(rx.got) == 2)
        _push(live, variant(bundles["fail"], tmp_path, "fixed", started_at=_night(1), verdicts=ALL_PASS))
        eventually(lambda: _settled(live))
    accepted = [e for e, c in rx.events()[2:] if c == DROPPED]
    assert accepted == ["contract.failing", "contract.recovered"]


def test_a_redirect_is_a_failure_and_is_never_followed(routed, bundles, receiver, monkeypatch):
    live, rx, _ = routed
    monkeypatch.setattr(notify, "MAX_ATTEMPTS", 2)
    elsewhere = receiver()
    rx.answers, rx.location = [302] * 4, elsewhere.url
    _push(live, bundles["fail"])
    eventually(lambda: _settled(live))
    assert elsewhere.got == [] and _statuses(live) == ["dead", "dead"]
    assert "redirects are not followed" in live.api("GET", "/deliveries", "root").json["deliveries"][0]["last_error"]


def test_a_dead_notification_is_visible_and_an_admin_can_send_it_again(routed, bundles, monkeypatch):
    live, rx, _ = routed
    monkeypatch.setattr(notify, "MAX_ATTEMPTS", 2)
    rx.answers = [500] * 4
    _push(live, bundles["fail"])
    eventually(lambda: _settled(live))
    dead = live.api("GET", "/deliveries?status=dead", "root").json["deliveries"]
    assert [(d["status"], d["attempts"], d["last_error"]) for d in dead] == [("dead", 2, "HTTP 500")] * 2
    assert live.api("POST", f"/deliveries/{dead[0]['id']}/retry", "root").status == 200
    eventually(lambda: _settled(live))
    assert _statuses(live) == ["dead", "delivered"]
    assert live.api("POST", f"/deliveries/{dead[0]['id']}/retry", "root").status == 404, "a delivered one is not sent again"
    assert [e[0].split(" ")[0] for e in live.audit() if e[1] == "notify.retry"] == ["root"]


def test_waiting_notifications_survive_a_restart(tmp_path, bundles, receiver):
    rx = receiver()
    rx.answers = [500] * 2
    hooks = {RX: Webhook(rx.url, SECRET)}
    with running(tmp_path / "data", webhooks=hooks, retry_base_s=1.0) as live:
        live.token("ci", "uploader")
        _push(live, bundles["fail"])
        eventually(lambda: len(rx.got) == 2)
    with running(tmp_path / "data", webhooks=hooks, retry_base_s=1.0) as again:
        eventually(lambda: _settled(again))
        assert _statuses(again) == ["delivered", "delivered"] and len(rx.got) == 4
    with running(tmp_path / "data", webhooks=hooks):
        time.sleep(0.3)
    assert len(rx.got) == 4, "what was delivered stays delivered"


def test_an_owner_without_a_webhook_is_visible_not_silent(live, bundles):
    _push(live, bundles["fail"])
    assert _statuses(live) == ["no_webhook", "no_webhook"]
    assert "no webhook" in live.browser("root").get("/notifications").text


def test_an_unreachable_webhook_never_shows_its_address_or_secret(tmp_path, bundles, monkeypatch, capfd):
    """Chat services put the credential in the path of the URL."""
    monkeypatch.setattr(notify, "MAX_ATTEMPTS", 1)
    hooks = {RX: Webhook("http://127.0.0.1:9/T000/capability-in-the-path", SECRET)}
    with running(tmp_path / "data", webhooks=hooks) as live:
        live.token("ci", "uploader")
        live.token("root", "admin")
        _push(live, bundles["fail"])
        eventually(lambda: _settled(live))
        page = live.browser("root").get("/notifications").text
        seen = page + live.api("GET", "/deliveries", "root").text + str(live.audit()) + "".join(capfd.readouterr())
    assert _statuses(live) == ["dead", "dead"]
    assert "capability-in-the-path" not in seen and SECRET.decode() not in seen
    assert "1 attempt: " in page, "why it failed is on the page"


# -- the configuration file --------------------------------------------------


def test_the_webhook_file_reads_secrets_from_the_environment_or_a_file_beside_it(tmp_path, monkeypatch):
    monkeypatch.setenv("RX_SECRET", SECRET.decode())
    (tmp_path / "proc.key").write_text("proc-shared-secret-0123456789\n", encoding="utf-8")
    file = tmp_path / "webhooks.yaml"
    file.write_text("schema_version: 1\nowners:\n"
                    "  firmware-rx: {url: 'https://hooks.example/a', secret_env: RX_SECRET}\n"
                    "  firmware-proc: {url: 'https://hooks.example/b', secret_file: proc.key}\n", encoding="utf-8")
    assert load_webhooks(file) == {RX: Webhook("https://hooks.example/a", SECRET),
                                   PROC: Webhook("https://hooks.example/b", b"proc-shared-secret-0123456789")}


@pytest.mark.parametrize(("text", "says"), [
    ("[]", "schema_version"),
    ("{schema_version: 2, owners: {}}", "schema_version"),
    ("{schema_version: 1, owners: {}}", "owners"),
    ("{schema_version: 1, owners: {a: {url: 'ftp://x/', secret_env: S}}}", "owners.a.url"),
    ("{schema_version: 1, owners: {a: {url: 'https://user:pw@x/', secret_env: S}}}", "owners.a.url"),
    ("{schema_version: 1, owners: {a: {url: 'https://x/', secret: written-in-the-file}}}", "owners.a"),
    ("{schema_version: 1, owners: {a: {url: 'https://x/'}}}", "exactly one"),
    ("{schema_version: 1, owners: {a: {url: 'https://x/', secret_env: SHORT}}}", "shorter than 16"),
    ("{schema_version: 1, owners: {a: {url: 'https://x/', secret_env: UNSET}}}", "UNSET"),
    ("{schema_version: 1, owners: {a: {url: 'https://x/', secret_file: gone.key}}}", "secret_file"),
])
def test_a_mistake_in_the_webhook_file_is_named_with_its_place(tmp_path, monkeypatch, text, says):
    monkeypatch.setenv("SHORT", "tooshort")
    monkeypatch.delenv("UNSET", raising=False)
    file = tmp_path / "webhooks.yaml"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_webhooks(file)
    assert says in str(caught.value) and "webhooks.yaml" in str(caught.value)
    assert "tooshort" not in str(caught.value) and "written-in-the-file" not in str(caught.value)
