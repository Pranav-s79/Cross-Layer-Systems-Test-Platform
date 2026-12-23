"""A worker: lease a job, run it in a scratch directory, verify the bundle, report.

Two processes. The one you start holds the queue and renews the lease; its
child runs the experiments. So a lease is renewed however busy the experiment
is, and an experiment can be stopped at any moment: when the lease is lost,
when it hangs, or when the worker is told to stop. The child exits, and takes
its simulators with it, as soon as its parent is gone, so a killed worker does
not keep using a bench that the queue will hand to someone else.
"""

from __future__ import annotations

import multiprocessing
import os
import queue as stdlib_queue
import shutil
import signal
import tempfile
import threading
import time
from dataclasses import replace
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from crosslayer.core.artifacts.bundle import verify_bundle
from crosslayer.core.errors import ConfigError
from crosslayer.core.jobs.queue import JobQueue, policy_from_dict
from crosslayer.core.jobs.submit import unpack
from crosslayer.core.orchestrator.experiment import parse_experiment
from crosslayer.core.orchestrator.merge import entry_from_row
from crosslayer.core.orchestrator.process import kill_running
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.orchestrator.suite import _run_attempts
from crosslayer.core.yamlio import load_yaml

GRACE_S = 120.0
EXIT_WAIT_S = 60.0
"""What the child was running may have containers to remove or instruments to restore."""
DISCARD_WAIT_S = 15.0


def time_limit(job: Mapping[str, Any]) -> float:
    """Seconds after which a job is taken to hang. Adapters stop each process they start at the
    experiment's ``timeout_s``; this is for one that hangs elsewhere and would hold a bench forever."""
    return float((1 + job["policy"]["retries"]) * (4 * job["timeout_s"] + GRACE_S))


def _archive_dir(store: Path, sha256: str) -> Path:
    """Where an archive is unpacked, once for all jobs. It stays, so that their bundles can be replayed."""
    return store / "archives" / sha256


def discard(folder: Path) -> bool:
    """Delete a run that was not accepted; False if it is still there. Windows closes the files of a
    killed simulator only some time after it is gone, so one try is not enough."""
    end = time.monotonic() + DISCARD_WAIT_S
    while True:
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists() or time.monotonic() > end:
            return not folder.exists()
        time.sleep(0.1)


def run_job(runner: ExperimentRunner, job: Mapping[str, Any], folder: Path) -> list[dict[str, Any]]:
    """Run a leased job into ``folder/runs`` and return its attempts, every bundle verified."""
    doc = load_yaml(job["config"])
    if job["archive"]:
        root = _archive_dir(folder.parent, job["archive"])
        doc["base_dir"] = str(root / doc["base_dir"])
    experiment = parse_experiment(doc, base_dir=Path(doc["base_dir"]), source=f"job {job['entry']['id']}")
    if job["archive"] and any(root not in path.parents for path in experiment.inputs):
        raise ConfigError("an input is outside the archive")
    runner.output_root = folder / "runs"
    found = experiment.config_hash(runner.plan(experiment).adapter_contracts)
    if found != job["config_hash"]:
        raise ConfigError(f"an input changed since it was submitted (config hash {found[:12]}, not {job['config_hash'][:12]})")
    attempts = _run_attempts(runner, replace(entry_from_row(job["entry"]), experiment=experiment),
                             policy_from_dict(job["policy"]))
    for attempt in attempts:
        problems = verify_bundle(attempt.bundle_dir)
        if problems:
            raise ConfigError(f"its bundle does not match its manifest: {'; '.join(problems[:3])}")
    return [a.to_dict() for a in attempts]


def _serve(pipe: Connection) -> None:
    """The child: run what comes down the pipe, and exit when the other end is gone."""
    for name in ("SIGINT", "SIGBREAK"):  # Ctrl+C reaches the whole console; the parent decides
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    jobs: stdlib_queue.SimpleQueue[tuple[dict[str, Any], Path]] = stdlib_queue.SimpleQueue()

    def listen() -> None:
        try:
            while True:
                jobs.put(pipe.recv())
        except (EOFError, OSError):
            kill_running()
            os._exit(1)

    threading.Thread(target=listen, daemon=True).start()
    runner = ExperimentRunner(Path(tempfile.gettempdir()))  # run_job gives it a directory
    while True:
        job, folder = jobs.get()
        reply: dict[str, Any]
        try:
            reply = {"attempts": run_job(runner, job, folder)}
        except Exception as exc:  # noqa: BLE001 - whatever it is, the queue must hear of it
            reply = {"error": str(exc) if isinstance(exc, ConfigError) else f"{type(exc).__name__}: {exc}"}
        pipe.send(reply)


class Worker:
    """Runs jobs of ``queue`` one at a time and leaves their bundles in ``store/<lease token>/runs``."""

    def __init__(self, queue: JobQueue, store: Path, *, name: str, labels: Sequence[str] = (),
                 resources: Sequence[str] = (), ttl_s: float = 30.0, poll_s: float = 0.25,
                 on_event: Callable[[str], None] = lambda text: None) -> None:
        self.queue, self.store, self.name = queue, store.resolve(), name
        self.labels, self.resources = tuple(labels), tuple(resources)
        self.ttl_s, self.poll_s, self._say = ttl_s, poll_s, on_event
        self._stop = self._abandon = False
        self._child: tuple[Any, Connection, int] | None = None

    def stop(self, *, now: bool = False) -> None:
        """Take no more jobs. The running one is finished, or with ``now`` handed back. Safe in a signal handler."""
        self._stop = True
        self._abandon = self._abandon or now

    def run(self, *, drain: bool = False) -> int:
        """Work until ``stop``, or with ``drain`` until nothing is left that this worker could do.
        Returns how many results were accepted."""
        accepted = 0
        try:
            while not self._stop:
                reply = self.queue.lease(self.name, labels=self.labels, resources=self.resources, ttl_s=self.ttl_s)
                if reply["job"] is not None:
                    accepted += self._work(reply["job"])
                elif drain and not reply["pending"]:
                    break
                else:
                    time.sleep(self.poll_s)
        finally:
            self._end_child()
        return accepted

    def _work(self, job: dict[str, Any]) -> bool:
        token, what = job["token"], f"{job['submission']}/{job['entry']['id']}"
        folder = self.store / token
        self._say(f"run       {what} (attempt {job['attempt']})")
        started = time.monotonic()
        try:
            reply = self._supervise(job, folder)
        except ConfigError as exc:  # an archive that cannot be unpacked, or a queue that cannot be reached
            self._end_child()
            reply = {"error": str(exc)}
        except BaseException:
            self._end_child()
            discard(folder)
            raise
        if reply is None:
            accepted, outcome = False, "lost the lease; another worker may have it"
        elif reply.get("returned"):
            self.queue.release(token)
            accepted, outcome = False, "returned to the queue"
        elif "error" in reply:
            self.queue.fail(token, reply["error"])
            accepted, outcome = False, f"could not be run: {reply['error']}"
        else:
            accepted = self.queue.complete(token, reply["attempts"])["accepted"]
            verdict = reply["attempts"][-1]["verdict"].upper()
            outcome = verdict if accepted else f"{verdict}, refused: the lease had expired"
        if not accepted and not discard(folder):  # what is rejected must not lie around as evidence
            self._say(f"warning   cannot delete {folder}, which holds a run that does not count")
        self._say(f"{'done' if accepted else 'dropped':<9} {what} {outcome} ({time.monotonic() - started:.1f} s)")
        return accepted

    def _supervise(self, job: dict[str, Any], folder: Path) -> dict[str, Any] | None:
        """The child's reply for ``job``, or None if the lease was lost meanwhile."""
        started = time.monotonic()
        beat, limit = started + self.ttl_s / 3, started + time_limit(job)
        if job["archive"]:
            self._unpack(job["archive"], folder / "inputs")
        process, pipe = self._child_for(job["submission"])
        try:
            pipe.send((job, folder))
            while True:
                if self._abandon:
                    self._end_child()
                    return {"returned": True}
                now = time.monotonic()
                if now >= beat:
                    if not self.queue.heartbeat(job["token"])["alive"]:
                        self._end_child()
                        return None
                    beat = now + self.ttl_s / 3
                if now >= limit:
                    self._end_child()
                    return {"error": f"killed: still running after {time_limit(job):.0f} s"}
                if pipe.poll(min(self.poll_s, self.ttl_s / 3)):
                    reply: dict[str, Any] = pipe.recv()
                    return reply
        except (EOFError, OSError):
            self._end_child()
            return {"returned": True} if self._stop else {
                "error": f"the process running it died (exit code {process.exitcode})"}

    def _unpack(self, sha256: str, scratch: Path) -> None:
        target = _archive_dir(self.store, sha256)
        if target.is_dir():
            return
        unpack(self.queue.archive(sha256), scratch)
        target.parent.mkdir(exist_ok=True)
        try:
            scratch.rename(target)  # in one step, so another worker never sees half of it
        except OSError as exc:
            if not target.is_dir():  # so it was not another worker being first
                raise ConfigError(f"cannot be unpacked: {exc}", location="job archive") from exc

    def _child_for(self, submission: int) -> tuple[Any, Connection]:
        """A child per submission, not per job: starting one takes most of a second. Not one for ever
        either, because it would go on running the code it loaded when it started."""
        if self._child is not None and (self._child[2] != submission or not self._child[0].is_alive()):
            self._end_child()
        if self._child is None:
            spawn = multiprocessing.get_context("spawn")
            pipe, theirs = spawn.Pipe()
            process = spawn.Process(target=_serve, args=(theirs,), name=f"{self.name}-runner")
            process.start()
            theirs.close()  # or this end never sees the child die
            self._child = (process, pipe, submission)
        return self._child[0], self._child[1]

    def _end_child(self) -> None:
        if self._child is None:
            return
        process, pipe, _ = self._child
        self._child = None
        pipe.close()  # it kills its simulators and exits
        process.join(EXIT_WAIT_S)
        if process.is_alive():  # stuck in a C call that holds the interpreter
            process.kill()
            process.join()
