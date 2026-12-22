"""The job queue: each job is done once, resources are never over-allocated, budgets stop it."""

from __future__ import annotations

import base64
import json
import random
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from crosslayer.core.errors import ConfigError
from crosslayer.core.jobs.queue import JobQueue

HASH = "ab" * 32


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def queue(tmp_path, clock):
    with JobQueue(tmp_path / "q.sqlite", create=True, clock=clock) as q:
        yield q


def job(name="a", *, after=(), needs=None, labels=(), expect="pass", **changes):
    entry = {"id": name, "experiment": name, "adapter": "fake", "seed": 1, "expect": expect, "expect_contracts": [],
             "depends_on": list(after), "sweep": None, "resources": needs or {}, "labels": list(labels)}
    config = yaml.safe_dump({"name": name, "adapter": "fake", "seed": 1, "base_dir": str(Path.cwd())})
    return {"entry": entry, "config": config, "config_hash": HASH, "timeout_s": 10.0, **changes}


def ran(verdict="pass", run_id="r1"):
    return [{"run_id": run_id, "bundle": run_id, "verdict": verdict, "seconds": 1.0, "failed": [], "waived": [],
             "exceeded": []}]


def take(queue, worker="w", **offer):
    return queue.lease(worker, **{"ttl_s": 10.0, **offer})["job"]


def states(queue, submission=1):
    return {j["entry"]["id"]: j["state"] for j in queue.status(submission)["submissions"][0]["jobs"]}


def one(queue, name="a", submission=1):
    return next(j for j in queue.status(submission)["submissions"][0]["jobs"] if j["entry"]["id"] == name)


def test_jobs_are_handed_out_once_by_priority_and_then_in_order(queue):
    queue.submit("low", [job("a"), job("b")])
    queue.submit("high", [job("c")], priority=5)
    leased = [take(queue) for _ in range(3)]
    assert [j["entry"]["id"] for j in leased] == ["c", "a", "b"] and take(queue) is None
    assert len({j["token"] for j in leased}) == 3
    assert queue.lease("w")["pending"] == 3  # still running elsewhere, and might come back


def test_a_dependent_job_waits_and_is_blocked_with_all_that_follows_when_its_dependency_misses(queue):
    queue.submit("s", [job("base"), job("fault", after=["base"], expect="fail"), job("last", after=["fault"]), job("free")])
    base = take(queue)
    assert take(queue)["entry"]["id"] == "free" and take(queue) is None
    assert queue.complete(base["token"], ran("inconclusive")) == {"accepted": True}
    assert states(queue) == {"base": "done", "fault": "blocked", "last": "blocked", "free": "leased"}
    queue.submit("s", [job("base"), job("fault", after=["base"], expect="fail"), job("last", after=["fault"])])
    for verdict in ("pass", "fail"):
        assert queue.complete(take(queue)["token"], ran(verdict))["accepted"]
    assert take(queue)["entry"]["id"] == "last"


def test_a_dead_workers_job_runs_elsewhere_and_its_late_result_is_recorded_not_counted(queue, clock):
    queue.declare({"bench": 1})
    queue.submit("s", [job(needs={"bench": 1})])
    dead = take(queue, "w1", resources=["bench"])
    clock.now += 9.9
    assert take(queue, "w2", resources=["bench"]) is None
    clock.now += 0.1
    second = take(queue, "w2", resources=["bench"])
    assert second["attempt"] == 2 and second["token"] != dead["token"]
    assert queue.heartbeat(dead["token"]) == {"alive": False}
    assert queue.complete(dead["token"], ran("fail", "late")) == {"accepted": False}
    assert states(queue) == {"a": "leased"}
    assert queue.complete(second["token"], ran("pass", "good")) == {"accepted": True}
    assert queue.complete(dead["token"], ran("fail", "later")) == {"accepted": False}
    a = one(queue)
    assert a["state"] == "done" and [r["run_id"] for r in a["result"]] == ["good"]
    assert [(x["worker"], x["outcome"]) for x in a["leases"]] == [("w1", "expired"), ("w2", "done")]
    assert a["leases"][0]["late"][0]["run_id"] == "late" and a["leases"][0]["ended"] <= a["leases"][1]["started"]


def test_heartbeats_keep_a_lease_and_a_repeated_report_is_not_a_late_one(queue, clock):
    queue.submit("s", [job()])
    mine = take(queue)
    for _ in range(5):
        clock.now += 9
        assert queue.heartbeat(mine["token"]) == {"alive": True}
    assert take(queue, "w2") is None
    assert queue.complete(mine["token"], ran())["accepted"] and queue.complete(mine["token"], ran())["accepted"]
    assert one(queue)["leases"][0]["late"] is None and one(queue)["attempts"] == 1


def test_attempts_run_out_as_dead_or_failed_and_a_returned_job_does_not_use_one_up(queue, clock):
    queue.submit("s", [job("a"), job("b"), job("c", after=["a"])], max_attempts=2)
    for n in range(2):
        a, b = take(queue, f"w{n}"), take(queue, f"w{n}")
        assert [a["entry"]["id"], b["entry"]["id"]] == ["a", "b"] and a["attempt"] == n + 1
        assert queue.fail(b["token"], "no such tool") == {"accepted": True}
        returned = take(queue, "tidy")
        if returned:
            assert queue.release(returned["token"]) == {"accepted": True}
        clock.now += 10
    assert states(queue) == {"a": "dead", "b": "failed", "c": "blocked"} and queue.status(1)["submissions"][0]["finished"]
    assert "worker w1 vanished" in one(queue, "a")["reason"] and "no such tool" in one(queue, "b")["reason"]


def test_a_job_goes_only_to_a_worker_that_offers_its_labels_and_reaches_its_resources(queue):
    queue.declare({"bench": 1, "scope": 1})
    queue.submit("s", [job("both", needs={"bench": 1, "scope": 1}), job("tool", labels=["vcs"])])
    assert queue.lease("w") == {"job": None, "pending": 0}  # nothing here for it, so it need not wait
    assert take(queue, resources=["bench"]) is None
    assert take(queue, labels=["vcs", "linux"])["entry"]["id"] == "tool"
    assert take(queue, resources=["bench", "scope"])["entry"]["id"] == "both"


def test_a_job_that_needs_more_than_exists_is_refused_or_waits_without_blocking_a_drain(queue):
    queue.submit("early", [job(needs={"bench": 3})])  # nobody has said how many there are
    assert queue.lease("w", resources=["bench"]) == {"job": None, "pending": 0}
    assert queue.declare({"bench": 2}) == {"bench": 2} == queue.declare({"bench": 2})
    with pytest.raises(ConfigError, match="has 2, not 1"):
        queue.declare({"bench": 1})
    with pytest.raises(ConfigError, match="needs 3, but the queue has only 2"):
        queue.submit("s", [job(needs={"bench": 3})])
    assert queue.lease("w", resources=["bench"]) == {"job": None, "pending": 0}
    queue.set_capacity("bench", 3)
    assert take(queue, resources=["bench"])["entry"]["id"] == "a"


def test_random_schedules_never_over_allocate_and_finish_every_job_once(tmp_path, clock):
    """Workers that finish, vanish, report late, give up or hand back at random, against the queue's own records."""
    rng = random.Random(12)
    with JobQueue(tmp_path / "r.sqlite", create=True, clock=clock) as queue:
        capacity = queue.declare({"bench": 2, "scope": 1})
        needs = [{}, {"bench": 1}, {"bench": 2}, {"bench": 1, "scope": 1}]
        queue.submit("s", [job(f"j{i}", needs=rng.choice(needs)) for i in range(40)], max_attempts=20)
        held, vanished, accepted = [], [], []
        while not queue.status(1)["submissions"][0]["finished"]:
            clock.now += rng.random() * 2
            leased = take(queue, f"w{rng.randrange(4)}", resources=["bench", "scope"])
            if leased:
                held.append(leased)
            for name, use in queue.status()["resources"].items():
                assert 0 <= use["in_use"] <= capacity[name]
            for h in [h for h in held if rng.random() < 0.4]:
                held.remove(h)
                action = rng.choice(["complete", "complete", "fail", "release", "vanish"])
                if action == "vanish":
                    vanished.append(h)
                elif action != "complete":
                    getattr(queue, action)(h["token"], *(["broken"] if action == "fail" else []))
                elif queue.complete(h["token"], ran(run_id=h["token"]))["accepted"]:
                    accepted.append(h["entry"]["id"])
            for h in [h for h in vanished if rng.random() < 0.05]:
                vanished.remove(h)
                if queue.complete(h["token"], ran(run_id=h["token"]))["accepted"]:  # it came back in time
                    accepted.append(h["entry"]["id"])
        jobs = queue.status(1)["submissions"][0]["jobs"]
        assert sorted(accepted) == sorted(j["entry"]["id"] for j in jobs if j["state"] == "done") and len(accepted) > 30
        leases = [(x["started"], x["ended"], j["entry"]["resources"]) for j in jobs for x in j["leases"]]
        assert any(x["late"] for j in jobs for x in j["leases"]) and len(leases) > 60
        for start, _, _ in leases:
            for name, most in capacity.items():
                assert sum(r.get(name, 0) for s, e, r in leases if s <= start < e) <= most


def test_a_job_budget_stops_new_jobs_and_reports_the_rest_as_not_run(queue, clock):
    queue.submit("s", [job("a"), job("b"), job("c")], budget={"max_jobs": 2})
    first, second = take(queue), take(queue)
    assert take(queue) is None and states(queue)["c"] == "skipped" and one(queue, "c")["reason"] == "budget: 2 jobs started"
    queue.complete(first["token"], ran())
    clock.now += 10  # the second worker died; its job was already counted, so it may be retried
    assert take(queue)["entry"]["id"] == "b" and second["token"]


def test_a_time_budget_counts_running_leases_and_covers_retries(queue, clock):
    queue.submit("s", [job("a"), job("b"), job("c")], budget={"max_seconds": 12})
    a = take(queue)
    clock.now += 8
    queue.complete(a["token"], ran())
    take(queue)
    clock.now += 4.5
    assert take(queue) is None
    assert states(queue) == {"a": "done", "b": "leased", "c": "skipped"}
    clock.now += 10  # b's worker is gone, and so is the budget
    assert states(queue) == {"a": "done", "b": "skipped", "c": "skipped"}
    assert one(queue, "b")["reason"] == "budget: 12 seconds used up"


def test_entries_of_other_shards_count_as_met_and_unselected_ones_do_not(queue):
    listed = {key: job(key)["entry"] for key in ("x", "y")}
    queue.submit("s", [{"entry": listed["x"], "skip_reason": "other shard"}, {"entry": listed["y"], "skip_reason": "not selected"},
                       job("a", after=["x"]), job("b", after=["y"])])
    assert take(queue)["entry"]["id"] == "a"
    assert states(queue) == {"x": "skipped", "y": "skipped", "a": "leased", "b": "blocked"}


def _entry(**changes):
    return job(entry={**job()["entry"], **changes})


BAD_JOBS = {
    "nothing": [], "not a list": {"a": 1}, "not a mapping": ["a"], "unknown key": [job(shell="rm")],
    "no entry": [{"config": "x"}], "a path as resource": [_entry(resources={"../x": 1})],
    "zero of a resource": [_entry(resources={"bench": 0})], "a huge id": [_entry(id="x" * 501)], "no id": [_entry(id="")],
    "numeric id": [_entry(id=3)], "bad verdict": [_entry(expect="maybe")], "seed text": [_entry(seed="1")],
    "bool seed": [_entry(seed=True)], "twice": [job(), job()], "depends on later": [job("a", after=["b"]), job("b")],
    "config no text": [job(config={"a": 1})], "config no YAML": [job(config="a: [")], "config a list": [job(config="[1]")],
    "config for another experiment": [job(config=job("b")["config"])],
    "relative base_dir": [job(config=yaml.safe_dump({"name": "a", "adapter": "fake", "seed": 1, "base_dir": "x"}))],
    "no base_dir": [job(config=yaml.safe_dump({"name": "a", "adapter": "fake", "seed": 1}))],
    "hash": [job(config_hash="../../x")], "endless": [job(timeout_s=float("inf"))], "nan": [job(timeout_s=float("nan"))],
    "no timeout": [job(timeout_s=None)], "long reason": [{"entry": job()["entry"], "skip_reason": "x" * 201}],
}


@pytest.mark.parametrize("jobs", BAD_JOBS.values(), ids=BAD_JOBS)
def test_a_malformed_job_is_refused_and_nothing_is_stored(queue, jobs):
    with pytest.raises(ConfigError, match="jobs"):
        queue.submit("s", jobs)
    assert queue.status()["submissions"] == []


@pytest.mark.parametrize("field, value", [
    ("budget", {"max_jobs": 0}), ("budget", {"max_seconds": -1}), ("budget", {"max_euros": 1}), ("budget", [1]),
    ("priority", "high"), ("priority", 10**9), ("max_attempts", 0), ("max_attempts", True),
    ("policy", {"retries": 99}), ("policy", {"fail_on": "tiny"}), ("policy", {"waivers": [{"contract": "x"}]}),
    ("origin", {"shard": {"index": 3, "count": 2, "inputs": HASH, "assignment": HASH}}), ("origin", {"source": 4}),
    ("origin", {"only": "a"}), ("archive", "not base64!"), ("archive", 5)])
def test_malformed_submission_options_are_refused(queue, field, value):
    with pytest.raises(ConfigError, match=f"{field.split('_')[0]}|--shard"):
        queue.submit("s", [job(config=yaml.safe_dump({"name": "a", "adapter": "fake", "seed": 1, "base_dir": "."}))]
                     if field == "archive" else [job()], **{field: value})
    assert queue.status()["submissions"] == []


def test_worker_calls_are_validated_too(queue):
    queue.submit("s", [job()])
    for bad in ({"worker": "a b"}, {"worker": 1}, {"labels": "vcs"}, {"resources": [1]}, {"ttl_s": 0}, {"ttl_s": float("nan")},
                {"ttl_s": 1e9}):
        with pytest.raises(ConfigError):
            queue.lease(**{"worker": "w", **bad})
    token = take(queue)["token"]
    for attempts in ([], "x", [{}], [{**ran()[0], "bundle": "../../secret"}], ran() * 22, [{**ran()[0], "verdict": "great"}],
                     [{**ran()[0], "run_id": "x" * (1 << 20)}], None):
        with pytest.raises(ConfigError, match="attempts"):
            queue.complete(token, attempts)
    for bad in ("", "x", "../x", 5, None, "ab" * 40):
        for call in (queue.heartbeat, queue.release):
            with pytest.raises(ConfigError, match="token"):
                call(bad)
    with pytest.raises(ConfigError, match="error"):
        queue.fail(token, " ")
    unknown = "0" * 32
    assert queue.heartbeat(unknown) == {"alive": False} and queue.complete(unknown, ran()) == {"accepted": False}
    assert states(queue) == {"a": "leased"}
    for bad in (0, "1", True):
        with pytest.raises(ConfigError, match="submission"):
            queue.status(bad)
    with pytest.raises(ConfigError, match="no submission 7"):
        queue.status(7)


def test_an_archive_is_stored_once_and_needs_relative_paths(queue):
    packed = job(config=yaml.safe_dump({"name": "a", "adapter": "fake", "seed": 1, "base_dir": "exp"}))
    blob = base64.b64encode(b"zip").decode()
    for _ in range(2):
        queue.submit("s", [packed], archive=blob)
    assert queue.archive(take(queue)["archive"]) == blob
    for bad in (job(), job(config=packed["config"].replace("exp", "../exp"))):
        with pytest.raises(ConfigError, match="inside the archive"):
            queue.submit("s", [bad], archive=blob)
    with pytest.raises(ConfigError, match="no such archive"):
        queue.archive(HASH)


def test_everything_a_method_returns_is_plain_json(queue):
    queue.declare({"bench": 1})
    queue.submit("s", [job(needs={"bench": 1})])
    leased = queue.lease("w", resources=["bench"])
    replies = [leased, queue.heartbeat(leased["job"]["token"]), queue.complete(leased["job"]["token"], ran()),
               queue.status(), queue.status(1)]
    assert json.loads(json.dumps(replies, allow_nan=False)) == replies


_OPEN = """
import sys, time
from pathlib import Path
from crosslayer.core.jobs.queue import JobQueue
while not Path(sys.argv[2]).exists():
    pass
JobQueue(Path(sys.argv[1]), create=True).declare({"bench": 1})
"""


def test_processes_that_make_the_same_queue_at_once_all_succeed(tmp_path):
    for n in range(4):
        args = [sys.executable, "-c", _OPEN, str(tmp_path / f"{n}.sqlite"), str(tmp_path / f"go{n}")]
        started = [subprocess.Popen(args, stderr=subprocess.PIPE, text=True) for _ in range(3)]
        time.sleep(0.5)
        (tmp_path / f"go{n}").touch()
        assert [p.communicate(timeout=60)[1] for p in started] == ["", "", ""]


def test_opening_something_that_is_not_a_queue_fails_and_leaves_it_alone(tmp_path):
    with pytest.raises(ConfigError, match="no job queue here"):
        JobQueue(tmp_path / "none.sqlite")
    assert not (tmp_path / "none.sqlite").exists()
    (tmp_path / "text").write_text("hello " * 200, encoding="utf-8")
    with pytest.raises(ConfigError, match="not a usable job queue"):
        JobQueue(tmp_path / "text", create=True)
    other = sqlite3.connect(tmp_path / "index.sqlite")
    other.execute("CREATE TABLE runs (id)")
    other.commit()
    other.close()
    with pytest.raises(ConfigError, match="not a job queue"):
        JobQueue(tmp_path / "index.sqlite", create=True)
