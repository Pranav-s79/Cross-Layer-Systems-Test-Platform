"""One run of a compose project: start it, break it, drive it, save its evidence, remove it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import IO, Any, Sequence

from crosslayer.core.adapters.base import RunContext
from crosslayer.core.errors import AdapterError
from crosslayer.core.orchestrator.process import on_kill
from crosslayer.core.units import NS_PER_S
from crosslayer.integrations.compose.config import READY, Condition, Config, Fault, Step

DRIVER_LOG = "driver.jsonl"
CONTAINER_LOG = "containers.jsonl"
CONTAINER_EVENTS = ("start", "die", "oom", "pause", "unpause", "health_status")
_SERVICE_LABEL = "com.docker.compose.service"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class DeadlineExceeded(Exception):
    """The experiment's ``timeout_s`` ran out."""


def service_log(service: str) -> str:
    return f"{service}.log"


def stamp(ns: int) -> str:
    """Nanoseconds since the epoch as RFC 3339, the way a container runtime writes it."""
    seconds, fraction = divmod(ns, NS_PER_S)
    return f"{datetime.fromtimestamp(seconds, timezone.utc):%Y-%m-%dT%H:%M:%S}.{fraction:09d}Z"


def unique_name(ctx: RunContext) -> str:
    """The run id and a hash of where its bundle is. The id alone is a time in seconds and a configuration, so two
    runs that start together, by two workers for example, can share it, and would share their containers."""
    return f"{ctx.run_id.lower()}-{hashlib.sha256(str(ctx.raw_dir.resolve()).encode()).hexdigest()[:8]}"


class Stack:
    def __init__(self, ctx: RunContext, config: Config, faults: Sequence[Fault], docker_stamped: set[str]) -> None:
        self.raw_dir = ctx.raw_dir
        self.config = config
        self.faults = faults
        self.docker_stamped = docker_stamped
        """Services whose log lines get the container runtime's timestamp."""
        self.project = f"crosslayer-{unique_name(ctx)}"
        self.file = (ctx.base_dir / config.compose_file).resolve()
        self.deadline = time.monotonic() + ctx.timeout_s
        self.env = {**os.environ, **config.variables}
        for fault in faults:
            if fault.name == "variable":
                self.env.update(fault.values)
        self.clock_offset_ns = 0
        """Docker's clock minus this process's; the two are different machines under Docker Desktop."""
        self.engine: dict[str, Any] = {}
        self._containers: dict[str, str] = {}
        self._lift: dict[int, list[str]] = {}

    # -- docker ---------------------------------------------------------------------------

    def remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise DeadlineExceeded
        return left

    def docker(self, *args: str, timeout_s: float | None = None) -> str:
        """Run one docker command and return its output; ``timeout_s`` None means the run's deadline."""
        limit = self.remaining() if timeout_s is None else timeout_s
        try:
            done = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=limit,
                                  env=self.env, encoding="utf-8", errors="replace", check=False)
        except FileNotFoundError:
            raise AdapterError("docker was not found on PATH") from None
        except subprocess.TimeoutExpired:
            if timeout_s is None:
                raise DeadlineExceeded from None
            raise AdapterError(f"docker {args[0]} did not finish within {timeout_s:g} s") from None
        if done.returncode:
            raise AdapterError(f"docker {' '.join(args[:4])} ... failed: {done.stderr.strip()[-2000:]}")
        return done.stdout

    def compose(self, *args: str, timeout_s: float | None = None) -> str:
        return self.docker("compose", "-p", self.project, "-f", str(self.file), *args, timeout_s=timeout_s)

    def container(self, service: str) -> str:
        if service not in self._containers:
            ids = self.compose("ps", "-aq", service).split()
            if not ids:
                raise AdapterError(f"service {service!r} has no container")
            self._containers[service] = ids[0]
        return self._containers[service]

    # -- a run ----------------------------------------------------------------------------

    def run(self) -> None:
        """Drive the whole experiment. The containers are removed even when it fails."""
        for step in self.config.steps:
            if step.command is not None:
                (self.raw_dir / step.artifact).touch()  # a step that is never reached leaves an empty log
        with (self.raw_dir / DRIVER_LOG).open("w", encoding="utf-8", newline="\n") as driver, on_kill(self._down):
            self._driver = driver
            events: subprocess.Popen[str] | None = None
            watcher: threading.Thread | None = None
            try:
                self._read_engine()
                events, watcher = self._watch_containers()
                workload = self.config.workload
                services = self.compose("config", "--services").split()
                self.compose("up", "-d", "--no-build", *[s for s in services if s not in workload])
                for condition in self.config.ready:
                    self._await(condition)
                self._inject(READY)
                for step in self.config.steps:
                    self._lift_before(step.name)
                    self._step(step)
                    self._inject(step.name)
            finally:
                if events is not None and watcher is not None:
                    events.kill()
                    watcher.join(timeout=10)
                try:
                    self._save_logs()
                finally:
                    self._down()

    def _down(self) -> None:
        self.compose("down", "-v", "--rmi", "local", "--remove-orphans", "-t", "0", timeout_s=120)

    def _record(self, kind: str, **fields: Any) -> None:
        now = time.time_ns() + self.clock_offset_ns
        self._driver.write(json.dumps({"time_ns": now, "event": kind, **fields}, sort_keys=True) + "\n")
        self._driver.flush()

    def _read_engine(self) -> None:
        """Record the engine, and how far its clock is from ours (half the round trip bounds the error)."""
        best: tuple[int, int] | None = None
        for _ in range(3):
            before = time.time_ns()
            info = json.loads(self.docker("info", "--format", "{{json .}}"))
            after = time.time_ns()
            there = _parse_ns(info["SystemTime"])
            if best is None or after - before < best[0]:
                best = (after - before, there - (before + after) // 2)
        assert best is not None
        self.clock_offset_ns = best[1]
        self.engine = {
            "docker": info["ServerVersion"], "kernel": info["KernelVersion"], "os": info["OperatingSystem"],
            "cpus": info["NCPU"], "memory_bytes": info["MemTotal"],
            "clock_offset_ms": round(best[1] / 1e6, 3), "clock_uncertainty_ms": round(best[0] / 2e6, 3),
        }
        self._record("engine", **self.engine)

    def _watch_containers(self) -> tuple[subprocess.Popen[str], threading.Thread]:
        """Follow the containers' life events. The daemon keeps only a short history, so asking later is too late."""
        filters = [f"label=com.docker.compose.project={self.project}", "type=container",
                   *(f"event={e}" for e in CONTAINER_EVENTS)]
        proc = subprocess.Popen(
            ["docker", "events", "--format", "{{json .}}", *(part for f in filters for part in ("--filter", f))],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self.env,
            encoding="utf-8", errors="replace")

        def copy() -> None:
            assert proc.stdout is not None
            with (self.raw_dir / CONTAINER_LOG).open("w", encoding="utf-8", newline="\n") as out:
                for line in proc.stdout:
                    out.write(_reduce(json.loads(line)) + "\n")

        thread = threading.Thread(target=copy, daemon=True)
        thread.start()
        return proc, thread

    def _await(self, condition: Condition) -> None:
        outcome, _ = self._follow(condition.service, condition.log, condition.timeout_s)
        if outcome != "ok":
            raise AdapterError(f"service {condition.service!r} is not ready ({outcome}): no log line matches "
                               f"{condition.log.pattern!r}; see raw_artifacts/{service_log(condition.service)}")

    def _step(self, step: Step) -> None:
        self._record("step.started", step=step.name, service=step.service)
        started = time.monotonic()
        code: int | None = None
        if step.command is None:
            self.compose("up", "-d", "--no-build", "--no-deps", step.service)
            outcome = "ok"
            if step.until is not None:
                outcome, _ = self._follow(step.service, step.until, step.timeout_s)
        else:
            command = ["docker", "exec", self.container(step.service), *step.command]
            with (self.raw_dir / step.artifact).open("w", encoding="utf-8", newline="\n") as log:
                outcome, code = self._stream(command, step.timeout_s, log, None)
        self._record("step.finished", step=step.name, service=step.service, outcome=outcome, exit_code=code,
                     duration_ms=round((time.monotonic() - started) * 1000, 3))

    def _follow(self, service: str, until: re.Pattern[str], timeout_s: float) -> tuple[str, int | None]:
        return self._stream(["docker", "logs", "-f", self.container(service)], timeout_s, None, until)

    def _stream(
        self, command: list[str], timeout_s: float, log: IO[str] | None, until: re.Pattern[str] | None,
    ) -> tuple[str, int | None]:
        """Read a command's output line by line. The outcome is ``ok``, ``failed`` or ``timeout``.

        With ``until``, ``ok`` means that a line matched and ``failed`` that the output ended first.
        """
        # ponytail: a timeout stops the docker client; the command itself lives on until the container is removed.
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=self.env, encoding="utf-8", errors="replace")
        expired = threading.Event()

        def expire() -> None:
            expired.set()
            proc.kill()

        timer = threading.Timer(min(timeout_s, self.remaining()), expire)
        timer.start()
        matched = False
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                text = _ANSI_RE.sub("", line.rstrip("\r\n"))
                if log is not None:
                    log.write(f"{stamp(time.time_ns() + self.clock_offset_ns)} {text}\n")
                if until is not None and until.search(text):
                    matched = True
                    break
        finally:
            timer.cancel()
            if proc.poll() is None and (matched or expired.is_set()):
                proc.kill()
            code = proc.wait()
        if matched:
            return "ok", None
        if expired.is_set():
            self.remaining()  # the run's deadline, rather than the step's own limit?
            return "timeout", None
        return ("failed" if until is not None or code else "ok"), code

    # -- faults ---------------------------------------------------------------------------

    def _inject(self, moment: str) -> None:
        for i, fault in enumerate(self.faults):
            if fault.service is not None and fault.after == moment:
                apply, self._lift[i] = self._commands(fault, self.container(fault.service))
                self.docker(*apply)
                self._record("fault.applied", fault=fault.name, service=fault.service, values=dict(fault.values))

    def _lift_before(self, step: str) -> None:
        for i, fault in enumerate(self.faults):
            if fault.until == step:
                self.docker(*self._lift[i])
                self._record("fault.lifted", fault=fault.name, service=fault.service)

    def _commands(self, fault: Fault, container: str) -> tuple[list[str], list[str]]:
        """The docker arguments that apply a fault and those that lift it."""
        values = fault.values
        if fault.name == "pause":
            return ["pause", container], ["unpause", container]
        if fault.name == "kill":
            return ["kill", container], ["start", container]
        if fault.name == "cpu_limit":
            return (["update", "--cpus", f"{values['cpus']:g}", container],
                    ["update", "--cpus", str(self.engine["cpus"]), container])
        assert fault.name == "netem" and self.config.tools_image is not None
        shape: list[str] = []
        if "delay_ms" in values:
            shape += ["delay", f"{values['delay_ms']:g}ms", *([f"{values['jitter_ms']:g}ms"] if "jitter_ms" in values else [])]
        if "loss_pct" in values:
            shape += ["loss", f"{values['loss_pct']:g}%"]
        if "rate_kbit" in values:
            shape += ["rate", f"{values['rate_kbit']:g}kbit"]
        # A helper in the service's network namespace, so the service's own image needs neither `tc` nor privileges.
        helper = ["run", "--rm", "--pull", "never", "--network", f"container:{container}", "--cap-add", "NET_ADMIN",
                  "--user", "0", "--entrypoint", "tc", self.config.tools_image, "qdisc"]
        device = ["dev", values["interface"], "root"]
        return [*helper, "add", *device, "netem", *shape], [*helper, "del", *device]

    # -- evidence -------------------------------------------------------------------------

    def _save_logs(self) -> None:
        """Save every container's log, also when the run failed or its time ran out."""
        rows = self.docker("ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={self.project}",
                           "--format", f'{{{{.ID}}}} {{{{.Label "{_SERVICE_LABEL}"}}}}', timeout_s=60).splitlines()
        images: dict[str, Any] = {}
        for row in rows:
            container, service = row.split()
            stamped = ["-t"] if service in self.docker_stamped else []
            with (self.raw_dir / service_log(service)).open("ab") as out:  # replicas share the file
                subprocess.run(["docker", "logs", *stamped, container], stdin=subprocess.DEVNULL, stdout=out,
                               stderr=subprocess.STDOUT, env=self.env, timeout=60, check=False)
            image = json.loads(self.docker("inspect", "--format", "{{json .Config.Image}}", container, timeout_s=60))
            digest = self.docker("inspect", "--format", "{{.Image}}", container, timeout_s=60).strip()
            images[service] = {"image": image, "id": digest}
        self.engine["images"] = dict(sorted(images.items()))


def _parse_ns(text: str) -> int:
    """An RFC 3339 UTC time from Docker, in nanoseconds since the epoch."""
    head, _, fraction = text.rstrip("Z").partition(".")
    seconds = datetime.strptime(head, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return int(seconds.timestamp()) * NS_PER_S + int((fraction or "0").ljust(9, "0"))


def _reduce(event: dict[str, Any]) -> str:
    """Keep what matters of a Docker event; the full one names directories of this machine."""
    labels = event["Actor"]["Attributes"]
    action, _, status = event["Action"].partition(": ")
    kept = {"time_ns": event["timeNano"], "event": action, "service": labels.get(_SERVICE_LABEL)}
    if status:
        kept["status"] = status
    if "exitCode" in labels:
        kept["exit_code"] = int(labels["exitCode"])
    return json.dumps(kept, sort_keys=True)
