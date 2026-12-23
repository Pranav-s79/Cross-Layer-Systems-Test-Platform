"""Real worker processes: one that is killed loses nothing, a bench is never used twice, and results are a normal suite output."""

from __future__ import annotations

import base64
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
import yaml

from crosslayer.cli import main
from crosslayer.core.artifacts import verify_bundle
from crosslayer.core.errors import ConfigError
from crosslayer.core.jobs import worker as worker_module
from crosslayer.core.jobs.queue import JobQueue
from crosslayer.core.jobs.submit import collect, pack_directory, store_of, submit_suite, unpack
from crosslayer.core.jobs.worker import Worker
from crosslayer.core.orchestrator.merge import merge_suites
from crosslayer.core.orchestrator.shard import Shard, load_shards
from crosslayer.core.orchestrator.suite import SuiteRunner, load_suite
from tests.core.bench_adapter import intervals, overlaps
from tests.core.test_runner import CONTRACTS
from tests.core.test_shard import MIXED, _story

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "experiments" / "reference" / "suite.yaml"


def _bench_suite(tmp_path: Path, entries: dict[str, dict], seconds: float) -> Path:
    """Experiments that each occupy the bench named by ``bench`` for ``seconds``."""
    (tmp_path / "trail").mkdir()
    return _write_suite(tmp_path, entries, "tests.core.bench_adapter:BenchAdapter", lambda e: {
        "trail": str(tmp_path / "trail"), "bench": e.pop("bench"), "seconds": seconds})


def _write_suite(tmp_path: Path, entries: dict[str, dict], adapter: str, parameters=lambda e: {}) -> Path:
    declared = []
    for name, e in entries.items():
        doc = {"schema_version": 1, "name": f"exp-{name}", "adapter": adapter, "seed": 1, "contracts": CONTRACTS,
               "timeout_s": 60, "faults": e.pop("faults", []), "parameters": parameters(e), "inputs": e.pop("inputs", [])}
        (tmp_path / f"{name}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        declared.append({"id": name, "path": f"{name}.yaml", **e})
    path = tmp_path / "suite.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "name": "Demo", "experiments": declared}), encoding="utf-8")
    return path


@pytest.fixture
def start(tmp_path):
    """Start `crosslayer worker` processes, and leave none behind."""
    started = []

    def begin(name, *args):
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen([sys.executable, "-m", "crosslayer.cli", "worker", "--queue", str(tmp_path / "q.sqlite"),
                                 "--name", name, *args], cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, **group)
        started.append(proc)
        return proc

    yield begin
    for proc in started:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()


def _until(condition, seconds=60):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.02)


def _jobs(tmp_path, submission=1):
    with JobQueue(tmp_path / "q.sqlite") as queue:
        return queue.status(submission)["submissions"][0]["jobs"]


def test_the_overlap_check_itself_sees_an_overlap():
    assert overlaps([(0, 1), (0.9, 2), (2.1, 3)]) == 1 and overlaps([(0, 1), (1.1, 2)]) == 0


def test_a_killed_workers_job_is_done_exactly_once_by_another_which_waits_for_the_bench(tmp_path, start, capsys):
    suite = _bench_suite(tmp_path, {"slow": {"bench": "b", "resources": {"bench": 1}}}, seconds=3)
    queue = ["--queue", str(tmp_path / "q.sqlite")]
    assert main(["submit", str(suite), "--attempts", "10", *queue]) == 0
    first = start("doomed", "--ttl", "2", "--resource", "bench")
    _until(lambda: intervals(tmp_path / "trail", "b"))
    first.kill()  # no signal handler runs, as when the machine loses power
    second = start("other", "--resource", "bench", "--drain")
    out, _ = second.communicate(timeout=90)
    assert second.returncode == 0 and "stopped   1 jobs done" in out, out

    [job] = _jobs(tmp_path)
    *lost, last = job["leases"]  # more than one was lost if this machine stalled for 2 s
    assert lost and {(x["worker"], x["outcome"]) for x in lost} == {("doomed", "expired")}
    assert (last["worker"], last["outcome"]) == ("other", "done")
    assert job["state"] == "done" and len(job["result"]) == 1
    spans = intervals(tmp_path / "trail", "b")
    assert len(spans) >= 2 and overlaps(spans) == 0
    assert spans[-2][1] < lost[-1]["ended"]  # its simulator died with it, not at the end of the lease

    assert main(["jobs", "1", "--collect", "--out", str(tmp_path / "runs"), *queue]) == 0
    assert "result    PASSED" in capsys.readouterr().out
    [bundle] = (tmp_path / "runs").glob("*/runs/*")
    assert verify_bundle(bundle) == [] and bundle.name == job["result"][0]["bundle"]
    assert [p.name for p in store_of(tmp_path / "q.sqlite").iterdir()] == [last["token"]]


def test_workers_racing_for_one_bench_never_overlap(tmp_path, start):
    entries = {f"b{i}": {"bench": "b", "resources": {"bench": 1}} for i in range(6)}
    entries.update({f"free{i}": {"bench": f"free{i}"} for i in range(3)})
    suite = _bench_suite(tmp_path, entries, seconds=0.3)
    assert main(["submit", str(suite), "--queue", str(tmp_path / "q.sqlite")]) == 0
    workers = [start(f"w{i}", "--resource", "bench=1", "--drain") for i in range(3)]
    for w in workers:
        out, _ = w.communicate(timeout=120)
        assert w.returncode == 0, out
    jobs = _jobs(tmp_path)
    assert all(j["state"] == "done" and len(j["leases"]) == 1 for j in jobs)
    spans = intervals(tmp_path / "trail", "b")
    assert len(spans) == 6 and overlaps(spans) == 0  # what the bench saw
    held = sorted((x["started"], x["ended"]) for j in jobs if j["entry"]["resources"] for x in j["leases"])
    assert all(later[0] >= earlier[1] for earlier, later in zip(held, held[1:]))  # what the queue recorded


def test_a_dropped_run_goes_even_if_its_dead_simulator_still_holds_a_file(tmp_path):
    (tmp_path / "run").mkdir()
    held = open(tmp_path / "run" / "trace.vcd", "w")  # Windows closes a killed process's files a moment after it is gone
    threading.Timer(0.5, held.close).start()
    assert worker_module.discard(tmp_path / "run") and not (tmp_path / "run").exists()


def test_a_worker_told_to_stop_at_once_hands_its_job_back(tmp_path, start):
    suite = _bench_suite(tmp_path, {"slow": {"bench": "b", "resources": {"bench": 1}}}, seconds=30)
    assert main(["submit", str(suite), "--queue", str(tmp_path / "q.sqlite")]) == 0
    proc = start("tidy", "--resource", "bench")
    _until(lambda: intervals(tmp_path / "trail", "b"))
    proc.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
    out, _ = proc.communicate(timeout=60)
    assert proc.returncode == 0 and "returned to the queue" in out, out
    [job] = _jobs(tmp_path)
    assert (job["state"], job["attempts"], job["leases"][0]["outcome"]) == ("queued", 0, "returned")
    before = intervals(tmp_path / "trail", "b")
    time.sleep(0.3)
    assert intervals(tmp_path / "trail", "b") == before  # the simulator is gone too
    assert list(store_of(tmp_path / "q.sqlite").iterdir()) == []


# -- one worker in this process, its child still a real one ------------------------


@pytest.fixture
def queue(tmp_path):
    with JobQueue(tmp_path / "q.sqlite", create=True) as q:
        yield q


def _work(queue, **options):
    log = []
    worker = Worker(queue, store_of(queue.path), name="w", on_event=lambda text: (log.append(text), options.get("on", len)(text)))
    options.get("setup", lambda w: None)(worker)
    worker.run(drain=True)
    return log


def test_collected_results_equal_the_undivided_suite_and_merge_with_shards(tmp_path, queue):
    suite = load_suite(_write_suite(tmp_path, {k: dict(v) for k, v in MIXED.items()}, "tests.core.test_suite:CoverageAdapter"))
    whole = _story(SuiteRunner(tmp_path / "whole").run(suite))
    assert whole.pop("shard") is None
    for part in (Shard(1, 1), Shard(1, 2), Shard(2, 2)):
        submit_suite(queue, suite, shard=part)
    _work(queue)
    outcomes = [collect(queue, n, store_of(queue.path), tmp_path / "out") for n in (1, 2, 3)]
    story = _story(outcomes[0])
    assert story.pop("shard")["count"] == 1 and story == whole and not outcomes[0].passed
    merged = _story(merge_suites(load_shards([o.suite_dir for o in outcomes[1:]]), tmp_path / "merged"))
    assert merged.pop("shard") is None and merged == whole


def test_the_reference_suite_runs_on_a_queue_and_its_output_is_indexed_and_scored(tmp_path, capsys):
    queue = ["--queue", str(tmp_path / "q.sqlite")]
    out, summary = tmp_path / "out", tmp_path / "s.json"
    assert main(["submit", str(REFERENCE), "--only", "silent_drop,reorder", "--json", *queue]) == 0
    assert json.loads(capsys.readouterr().out) == {"submission": 1, "jobs": 3}
    assert main(["jobs", "1", "--collect", *queue]) == 2 and "3 queued" in capsys.readouterr().err
    assert main(["worker", "--drain", *queue]) == 0
    assert main(["jobs", "1", "--collect", "--out", str(out), "--summary-json", str(summary), *queue]) == 0
    assert json.loads(summary.read_text(encoding="utf-8"))["passed"]
    capsys.readouterr()
    assert main(["localize", "--score", "--json", str(out)]) == 0 and '"scored": 2' in capsys.readouterr().out
    assert main(["index", "add", str(out), "--db", str(tmp_path / "i.sqlite")]) == 0
    assert "3" in capsys.readouterr().out
    assert main(["verify", str(out)]) == 0


def test_a_worker_told_to_stop_finishes_the_job_it_has(tmp_path, queue):
    submit_suite(queue, load_suite(_bench_suite(tmp_path, {"a": {"bench": "x"}, "b": {"bench": "x"}}, 0.1)))
    held = []
    _work(queue, setup=held.append, on=lambda text: held[0].stop() if text.startswith("run") else None)
    assert [j["state"] for j in _jobs(tmp_path)] == ["done", "queued"]


def test_a_worker_that_lost_its_lease_stops_the_experiment_and_keeps_nothing(tmp_path):
    ahead = [0.0]
    with JobQueue(tmp_path / "q.sqlite", create=True, clock=lambda: time.time() + ahead[0]) as queue:
        submit_suite(queue, load_suite(_bench_suite(tmp_path, {"a": {"bench": "x"}}, 1.0)))

        def oversleep(text):
            if "attempt 1" in text:
                ahead[0] += 100
            else:
                held[0].ttl_s = 30.0  # one lost lease is enough

        held = []
        log = _work(queue, on=oversleep, setup=lambda w: (held.append(w), setattr(w, "ttl_s", 1.0)))
    assert "lost the lease" in log[1] and "PASS" in log[3]
    [job] = _jobs(tmp_path)
    assert [x["outcome"] for x in job["leases"]] == ["expired", "done"] and job["leases"][0]["late"] is None
    assert [p.name for p in store_of(tmp_path / "q.sqlite").iterdir()] == [job["leases"][1]["token"]]


def test_a_result_that_comes_too_late_is_refused_and_its_bundle_deleted(tmp_path):
    ahead = [0.0]
    with JobQueue(tmp_path / "q.sqlite", create=True, clock=lambda: time.time() + ahead[0]) as queue:
        submit_suite(queue, load_suite(_bench_suite(tmp_path, {"a": {"bench": "x"}}, 0.1)))

        def freeze(text):  # the whole worker stood still past its lease, and nobody told it
            if "attempt 1" in text:
                ahead[0] += 7200

        log = _work(queue, on=freeze, setup=lambda w: setattr(w, "ttl_s", 3600.0))
    assert "refused: the lease had expired" in log[1] and log[3].startswith("done")
    [job] = _jobs(tmp_path)
    assert job["leases"][0]["late"][0]["verdict"] == "pass" and len(job["result"]) == 1
    assert [p.name for p in store_of(tmp_path / "q.sqlite").iterdir()] == [job["leases"][1]["token"]]


def test_an_experiment_is_stopped_before_its_job_is_given_up_when_the_queue_cannot_be_reached(tmp_path, queue, monkeypatch):
    submit_suite(queue, load_suite(_bench_suite(tmp_path, {"a": {"bench": "x"}}, 50)), max_attempts=1)

    def unreachable(token):
        raise ConfigError("the job queue cannot be used: disk I/O error")

    monkeypatch.setattr(queue, "heartbeat", unreachable)
    held, children = [], []
    log = _work(queue, on=lambda text: children.append(held[0]._child), setup=lambda w: (held.append(w), setattr(w, "ttl_s", 6.0)))
    assert "disk I/O error" in log[1] and children[1] is None
    assert _jobs(tmp_path)[0]["state"] == "failed"


def test_an_experiment_that_hangs_is_killed_and_ends_as_an_error(tmp_path, queue, monkeypatch):
    monkeypatch.setattr(worker_module, "time_limit", lambda job: 2.0)
    submit_suite(queue, load_suite(_bench_suite(tmp_path, {"a": {"bench": "x"}, "b": {"bench": "y", "depends_on": ["a"]}}, 50)),
                 max_attempts=1)
    log = _work(queue)
    assert "still running after 2 s" in log[1]
    outcome = collect(queue, 1, store_of(queue.path), tmp_path / "out")
    assert [(r.status, r.verdict) for r in outcome.results] == [("unmet", "error"), ("blocked", None)] and not outcome.passed
    assert "still running after 2 s" in outcome.results[0].note


def test_an_input_that_changed_after_submission_is_an_error_unless_it_was_packed(tmp_path, queue):
    (tmp_path / "in.log").write_text("0 req 1\n5 ack 1\n", encoding="utf-8")
    path = _write_suite(tmp_path, {"a": {"inputs": ["in.log"]}}, "tests.core.test_runner:FakeAdapter")
    suite = load_suite(path)
    submit_suite(queue, suite, max_attempts=1)
    queue.close()  # the pack must not hold the queue itself
    os.replace(tmp_path / "q.sqlite", tmp_path.parent / f"{tmp_path.name}.sqlite")
    with JobQueue(tmp_path.parent / f"{tmp_path.name}.sqlite") as moved:
        submit_suite(moved, suite, max_attempts=1, pack=tmp_path)
        (tmp_path / "in.log").write_text("0 req 1\n", encoding="utf-8")
        log = _work(moved)
        assert "an input changed since it was submitted" in log[1] and "PASS" in log[3]
        packed = collect(moved, 2, store_of(moved.path), tmp_path / "out")
        assert packed.passed and not collect(moved, 1, store_of(moved.path), tmp_path / "out").passed
        assert main(["replay", str(packed.results[0].bundle_dir)]) == 0  # from the unpacked copy, which stays
        assert len(list(store_of(moved.path).iterdir())) == 2  # that copy, and the one accepted result


def test_a_pack_leaves_nothing_out_and_the_same_files_give_the_same_bytes(tmp_path, monkeypatch):
    (tmp_path / "p" / "sub").mkdir(parents=True)
    (tmp_path / "p" / "sub" / "x").write_bytes(b"\r\n1")
    first = pack_directory(tmp_path / "p")
    os.utime(tmp_path / "p" / "sub" / "x", (1, 1))
    assert pack_directory(tmp_path / "p") == first
    unpack(base64.b64encode(first).decode(), tmp_path / "out")
    assert (tmp_path / "out" / "sub" / "x").read_bytes() == b"\r\n1"
    monkeypatch.setattr("crosslayer.core.jobs.submit.MAX_UNPACKED_BYTES", 2)
    with pytest.raises(ConfigError, match="pack a smaller directory"):
        pack_directory(tmp_path / "p")
    with pytest.raises(ConfigError, match="unpacks to more than"):
        unpack(base64.b64encode(first).decode(), tmp_path / "out2")
    suite = load_suite(_write_suite(tmp_path, {"a": {}}, "tests.core.test_runner:FakeAdapter"))
    with JobQueue(tmp_path / "q.sqlite", create=True) as queue, pytest.raises(ConfigError, match="outside the packed directory"):
        submit_suite(queue, suite, pack=tmp_path / "p")


@pytest.mark.parametrize("name", ["../x", "/x", "a/../../x", "C:/x", "a\\x"])
def test_an_archive_that_would_write_elsewhere_is_refused(tmp_path, name):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(zipfile.ZipInfo(name), "x")
        zf.infolist()[0].filename = name
    if os.sep == "\\" and "\\" in name:
        pytest.skip("zipfile reads a backslash as a slash on Windows, so nothing unsafe is left to refuse")
    with pytest.raises(ConfigError, match="unsafe path"):
        unpack(base64.b64encode(buffer.getvalue()).decode(), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_something_that_is_no_zip_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="cannot be unpacked"):
        unpack(base64.b64encode(b"hello").decode(), tmp_path / "out")


@pytest.mark.parametrize("args, message", [
    (["submit", str(REFERENCE), "--only", "nope"], "unknown experiment"),
    (["submit", str(REFERENCE), "--durations", "x"], "give --shard"),
    (["submit", str(REFERENCE), "--only", "baseline", "--since-ref", "HEAD"], "cannot be combined"),
    (["jobs", "--collect"], "needs the ID"), (["jobs", "1", "--junit", "x.xml"], "go with --collect"),
    (["jobs", "9"], "no submission 9"), (["jobs", "--capacity", "bench"], "give a number"),
    (["jobs", "--capacity", "bench=0"], "bench"), (["worker", "--label", "Not a label", "--drain"], "labels"),
    (["worker", "--name", "a b", "--drain"], "worker"), (["worker", "--queue", "missing.sqlite"], "no job queue here")])
def test_command_line_mistakes_exit_4_with_a_reason(tmp_path, capsys, args, message):
    path = tmp_path / "q.sqlite"
    JobQueue(path, create=True).close()
    assert main([*args[:1], "--queue", str(path), *args[1:]]) == 4
    assert message in capsys.readouterr().err
