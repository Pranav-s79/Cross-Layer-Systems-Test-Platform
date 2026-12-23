"""``crosslayer monitor``: files, standard input, growing files and raw logs."""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.commands import monitor
from crosslayer.core.contracts import StreamEvaluator
from crosslayer.core.telemetry.store import canonical_json
from tests.conftest import ev

ROOT = Path(__file__).resolve().parents[1]
FIVE_G = ROOT / "experiments" / "5g-logs"
MS = 1_000_000

CONTRACTS = """\
schema_version: 1
contracts:
  - id: live.answered
    title: Every request is answered within 5 ms
    owner: team-a
    source: client
    destination: server
    severity: critical
    rule: {kind: response, trigger: {event_type: req}, response: {event_type: ack}, correlate_by: txn, within_ms: 5}
  - id: live.no_errors
    title: The server logs no error
    owner: team-b
    source: server
    destination: client
    on_fail: warn
    rule: {kind: count, select: {event_type: error}, max: 0}
"""


def line(event) -> str:
    return canonical_json(event.to_dict()) + "\n"


def exchange(first: int, last: int, *, unanswered: tuple[int, ...] = ()) -> list[str]:
    """One request per 10 ms, each answered after 1 ms."""
    out = []
    for i in range(first, last):
        out.append(line(ev("req", i * 10 * MS, ids={"txn": i})))
        if i not in unanswered:
            out.append(line(ev("ack", i * 10 * MS + MS, ids={"txn": i})))
    return out


@pytest.fixture
def contracts(tmp_path: Path) -> str:
    path = tmp_path / "contracts.yaml"
    path.write_text(CONTRACTS, encoding="utf-8")
    return str(path)


@pytest.fixture
def trace(tmp_path: Path) -> Path:
    return tmp_path / "live.jsonl"


def run_json(capsys, *argv: str) -> tuple[int, list[dict], dict]:
    code = main(["monitor", *argv, "--json"])
    *alerts, verdict = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert verdict["type"] == "verdict" and all(a["type"] != "verdict" for a in alerts)
    return code, alerts, verdict


# -- a finished trace ------------------------------------------------------------


@pytest.mark.parametrize("suite", ["reference", "textlog", "5g-logs"])
def test_a_bundle_gets_the_verdicts_its_run_gave(suite, tmp_path, capsys):
    """Every experiment of the suites that need no simulator, evaluated again as a stream."""
    assert main(["suite", str(ROOT / "experiments" / suite / "suite.yaml"), "--out", str(tmp_path)]) == 0
    capsys.readouterr()
    failed = 0
    bundles = [m.parent for m in tmp_path.rglob("manifest.json")]
    for bundle in bundles:
        run = json.loads((bundle / "contracts.json").read_text(encoding="utf-8"))["contracts"]
        file = tmp_path / "contracts.json"
        file.write_text(json.dumps({"schema_version": 1, "contracts": [c["definition"] for c in run]}), encoding="utf-8")
        code, alerts, verdict = run_json(capsys, str(bundle / "normalized_events.jsonl"), "--contracts", str(file))
        assert verdict["contracts"] == [c["result"] for c in run]
        assert verdict["verdict"] == json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["verdict"]
        assert bool(alerts) is (code == 1)
        failed += code == 1
    assert 0 < failed < len(bundles)


def test_the_verdict_table_and_exit_codes(trace, contracts, capsys):
    trace.write_text("".join(exchange(0, 5)), encoding="utf-8")
    assert main(["monitor", str(trace), "--contracts", contracts]) == 0
    out = capsys.readouterr().out
    assert "VIOLATION" not in out and "verdict   PASS" in out and "events    10 (end of input)" in out
    trace.write_text("".join(exchange(0, 5, unanswered=(2,))), encoding="utf-8")
    assert main(["monitor", str(trace), "--contracts", contracts]) == 1
    out = capsys.readouterr().out
    assert "VIOLATION  live.answered  [critical]  at 0.025000 s  txn=2: no response within 5 ms to 'req'" in out
    trace.write_text("", encoding="utf-8")
    assert main(["monitor", str(trace), "--contracts", contracts]) == 2  # nothing observed, nothing verified


def test_fail_fast_stops_at_the_first_failure_of_a_gating_contract(trace, contracts, capsys):
    warned = line(ev("error", 1))
    trace.write_text(warned + "".join(exchange(1, 9, unanswered=(3, 5))), encoding="utf-8")
    code, alerts, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--fail-fast")
    assert code == 1 and [a["contract_id"] for a in alerts] == ["live.no_errors", "live.answered"]
    assert verdict["ended"] == "first failure" and verdict["events"] == 7  # the request of 4 shows the deadline of 3


def test_a_contract_that_keeps_failing_says_when_it_goes_quiet(trace, contracts, capsys):
    trace.write_text("".join(exchange(0, 60, unanswered=tuple(range(60)))), encoding="utf-8")
    assert main(["monitor", str(trace), "--contracts", contracts]) == 1
    printed = [text for text in capsys.readouterr().out.splitlines() if text.startswith("VIOLATION")]
    assert len(printed) == 50 and "further violations are only counted" in printed[-1]
    assert "further" not in printed[-2]


def test_standard_input(contracts, capsys, monkeypatch):
    class Stdin:
        buffer = io.BytesIO("".join(exchange(0, 3, unanswered=(1,))).encode())

    monkeypatch.setattr(sys, "stdin", Stdin)
    code, alerts, verdict = run_json(capsys, "-", "--contracts", contracts)
    assert code == 1 and len(alerts) == 1 and verdict["events"] == 5


def test_a_step_back_in_time_is_an_error_unless_it_may_be_sorted(trace, contracts, capsys):
    lines = exchange(0, 4)
    lines.insert(4, lines.pop(2))  # request 1 is logged after request 2, 10 ms late
    trace.write_text("".join(lines), encoding="utf-8")
    code, _, verdict = run_json(capsys, str(trace), "--contracts", contracts)
    assert code == 3 and "time-ordered" in verdict["error"] and "--reorder-ms" in verdict["error"]
    code, _, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--reorder-ms", "10")
    assert (code, verdict["events"]) == (0, 8)
    assert run_json(capsys, str(trace), "--contracts", contracts, "--reorder-ms", "5")[0] == 3


def test_a_broken_line_later_on_is_an_error_not_a_verdict_on_the_rest(trace, contracts, capsys):
    trace.write_text("".join(exchange(0, 3)) + '{"run_id": \n', encoding="utf-8")
    code, _, verdict = run_json(capsys, str(trace), "--contracts", contracts)
    assert code == 3 and verdict["verdict"] == "error" and "live.jsonl:7: " in verdict["error"]
    assert main(["monitor", str(trace), "--contracts", contracts]) == 3
    assert "cover only the events read before the stop" in capsys.readouterr().out


@pytest.mark.parametrize("argv, message", [
    (["{trace}"], "no contracts to evaluate"),
    (["missing.jsonl", "--contracts", "{contracts}"], "file not found"),
    (["{contracts}", "--contracts", "{contracts}"], "contracts.yaml:1: "),
    (["-", "--follow", "--contracts", "{contracts}"], "--follow needs a file"),
    (["{trace}", "--raw", "--contracts", "{contracts}"], "needs --adapter"),
    (["{trace}", "--set", "profile=x", "--contracts", "{contracts}"], "only applies with --raw"),
    (["{trace}", "--reorder-ms", "-1", "--contracts", "{contracts}"], "must not be negative"),
    (["{trace}", "--raw", "--adapter", "sensor_pipeline"], "cannot read a log line by line"),
    (["{trace}", "--raw", "--adapter", "textlog", "--contracts", "{contracts}"], "profile"),
    (["{trace}", "--contracts", "{contracts}", "--contracts", "{contracts}"], "duplicate contract ids"),
])
def test_wrong_usage_exits_4(argv, message, trace, contracts, capsys):
    trace.write_text("x\n", encoding="utf-8")
    assert main(["monitor", *(a.format(trace=trace, contracts=contracts) for a in argv)]) == 4
    assert message in capsys.readouterr().err


# -- a growing trace -------------------------------------------------------------


@pytest.fixture
def polls(monkeypatch):
    """Replaces the wait between two looks at a followed file with scripted steps,
    then Ctrl+C. Returns the script and how many steps have run."""
    steps: list = []
    done = [0]

    def wait() -> None:
        if done[0] == len(steps):
            raise KeyboardInterrupt
        done[0] += 1
        steps[done[0] - 1]()

    monkeypatch.setattr(monitor, "_wait", wait)
    return steps, done


def append(path: Path, text: str):
    def step() -> None:
        with path.open("ab") as fh:
            fh.write(text.encode())
    return step


def test_a_fault_in_a_growing_file_is_caught_before_the_file_ends(trace, contracts, capsys, polls):
    steps, done = polls
    trace.write_text("".join(exchange(0, 2)), encoding="utf-8")
    steps += [append(trace, "".join(exchange(i, i + 1, unanswered=(4,)))) for i in range(2, 10)]
    code, alerts, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--follow", "--fail-fast")
    assert code == 1 and [a["finding"]["message"][:5] for a in alerts] == ["txn=4"]
    assert done[0] == 4 < len(steps)  # request 5 shows that the deadline of 4 has passed


def test_a_healthy_growing_file_stays_quiet_until_interrupted(trace, contracts, capsys, polls):
    steps, _ = polls
    trace.write_text("", encoding="utf-8")
    steps += [append(trace, "".join(exchange(i, i + 1))) for i in range(10)]
    code, alerts, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--follow")
    assert (code, alerts, verdict["ended"], verdict["events"]) == (0, [], "interrupted", 20)


def test_a_partly_written_last_line_is_read_once_it_is_complete(trace, contracts, capsys, polls):
    steps, _ = polls
    text = "".join(exchange(0, 4)).replace("test.log", "tést.log")
    trace.write_bytes(b"")
    steps += [append(trace, text[i:i + 37]) for i in range(0, len(text), 37)]
    steps.append(append(trace, '{"run_id": "never finis'))
    code, alerts, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--follow")
    assert (code, alerts, verdict["events"]) == (0, [], 8)


@pytest.mark.parametrize("change", ["truncated", "replaced by a longer file", "rewritten in place", "removed"])
def test_a_followed_file_that_changes_behind_the_reader_is_an_error(change, trace, contracts, capsys, polls):
    steps, _ = polls
    trace.write_text("".join(exchange(0, 4)), encoding="utf-8")

    def tamper() -> None:
        if change == "truncated":
            trace.write_text("".join(exchange(4, 5)), encoding="utf-8")
        elif change == "removed":
            trace.unlink()
        elif change == "rewritten in place":
            trace.write_bytes(trace.read_bytes().replace(b"raw_artifacts", b"RAW_ARTIFACTS"))
        else:
            new = trace.with_suffix(".new")
            new.write_text("".join(exchange(4, 20)), encoding="utf-8")
            os.replace(new, trace)  # works on Windows too, since the file is not held open

    steps.append(tamper)
    code, _, verdict = run_json(capsys, str(trace), "--contracts", contracts, "--follow")
    assert code == 3 and verdict["ended"] == "input error"
    assert ("no longer be read" if change == "removed" else "truncated or replaced") in verdict["error"]


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_during_an_evaluation_waits_for_the_event(number, trace, contracts, capsys, monkeypatch):
    trace.write_text("".join(exchange(0, 5)), encoding="utf-8")
    feed, fed = StreamEvaluator.feed, []

    def interrupted_feed(self, event) -> None:
        if len(fed) == 2:
            signal.raise_signal(number)
        feed(self, event)
        fed.append(event)

    monkeypatch.setattr(StreamEvaluator, "feed", interrupted_feed)
    before = signal.getsignal(number)
    code, _, verdict = run_json(capsys, str(trace), "--contracts", contracts)
    assert (verdict["ended"], verdict["events"], len(fed)) == ("interrupted", 3, 3)
    assert code == 2  # request 1 was not answered yet, which is not a failure
    assert signal.getsignal(number) is before


def test_a_live_process_reports_a_fault_while_the_file_grows_and_ends_on_a_signal(trace, contracts):
    """The real thing: a child process, a file written meanwhile, and a stop signal."""
    trace.write_text("".join(exchange(0, 3)), encoding="utf-8")
    windows = sys.platform == "win32"
    child = subprocess.Popen(
        [sys.executable, "-m", "crosslayer", "monitor", str(trace), "--contracts", contracts, "--follow", "--json"],
        stdout=subprocess.PIPE, text=True, cwd=ROOT,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0)
    killer = threading.Timer(60, child.kill)
    killer.start()
    try:
        assert child.stdout is not None
        append(trace, "".join(exchange(3, 6, unanswered=(4,))))()
        alert = json.loads(child.stdout.readline())  # printed although the file is still open-ended
        assert alert["contract_id"] == "live.answered" and "txn=4" in alert["finding"]["message"]
        append(trace, "".join(exchange(6, 8)))()
        child.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGINT)
        verdict = json.loads(child.stdout.readline())
        assert child.wait() == 1 and verdict["ended"] == "interrupted" and verdict["verdict"] == "fail"
    finally:
        killer.cancel()
        child.kill()
        child.wait()


# -- raw logs --------------------------------------------------------------------


@pytest.fixture
def rrc_contract(tmp_path: Path) -> str:
    """The one contract of the synthetic 5G example that the gNB log alone can answer."""
    from crosslayer.core.yamlio import load_yaml

    document = load_yaml((FIVE_G / "contracts.yaml").read_text(encoding="utf-8"))
    document["contracts"] = [c for c in document["contracts"] if c["id"] == "5g.rrc_state_transitions_legal"]
    path = tmp_path / "rrc.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("log, expected", [("gnb.log", 0), ("gnb_reordered_rrc.log", 1)])
def test_a_growing_raw_log_is_read_through_its_profile(log, expected, tmp_path, rrc_contract, capsys, polls):
    steps, done = polls
    live = tmp_path / "gnb.log"
    live.write_bytes(b"")
    text = (FIVE_G / "logs" / log).read_text(encoding="utf-8")
    steps += [append(live, part) for part in text.splitlines(keepends=True)]
    code, alerts, verdict = run_json(
        capsys, str(live), "--raw", "--adapter", "textlog", "--set", "profile=ocudu_gnb", "--set", "utc_offset=+00:00",
        "--contracts", rrc_contract, "--follow", "--fail-fast")
    assert code == expected and bool(alerts) is bool(expected) and verdict["unread_lines"] == 0
    if expected:
        assert done[0] < len(steps)
        assert alerts[0]["finding"]["evidence"][-1]["raw_artifact_ref"] == f"{live}#L{done[0]}"


def test_lines_that_a_profile_does_not_know_are_counted(tmp_path, rrc_contract, capsys):
    live = tmp_path / "gnb.log"
    live.write_bytes((FIVE_G / "logs" / "gnb.log").read_bytes() + "Zeile ohne Regel ✗\n".encode())
    assert main(["monitor", str(live), "--raw", "--adapter", "textlog", "--set", "profile=ocudu_gnb",
                 "--set", "utc_offset=+00:00", "--contracts", rrc_contract]) == 0
    assert "unread    1 raw line(s) gave no event; the first: gnb.log:" in capsys.readouterr().out
