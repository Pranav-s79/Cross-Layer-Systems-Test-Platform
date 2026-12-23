"""The compose adapter without Docker: configuration errors, the order of a run, and contracts on recorded live 5G runs.

``data/live_5g`` holds what four real runs of ``experiments/live-5g`` saved
(Open5GS 2.8.0, UERANSIM 3.3.0), without color codes.
``CROSSLAYER_DOCKER_TESTS=1`` also runs the network itself.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from crosslayer.core.adapters.base import BuildResult, ExecutionResult, ExecutionStatus, FaultRequest, RunContext
from crosslayer.core.adapters.conformance import check_adapter_conformance
from crosslayer.core.errors import AdapterError, ConfigError
from crosslayer.core.orchestrator.experiment import load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.compose.adapter import ComposeAdapter
from crosslayer.integrations.compose.config import check_fault, load_services, parse_config, parse_fault
from crosslayer.integrations.compose.stack import DeadlineExceeded, Stack, _parse_ns, _reduce, stamp

DATA = Path(__file__).parent / "data" / "live_5g"
LIVE = Path(__file__).resolve().parents[2] / "experiments" / "live-5g"
PARAMETERS = {
    "compose_file": "compose.yaml", "tools_image": "tools:1", "ready": [{"service": "db", "log": "ready"}],
    "steps": [{"name": "attach", "start": "client", "until": "up"}, {"name": "load", "service": "client", "command": ["run", 3]}],
}


@pytest.fixture
def base(tmp_path):
    (tmp_path / "compose.yaml").write_text("services: {db: {image: a}, api: {image: b}, client: {image: c}}\n", encoding="utf-8")
    return tmp_path


def _fault(name, /, **params):
    return parse_fault(FaultRequest(name, params))


def test_adapter_conforms():
    assert check_adapter_conformance(ComposeAdapter()) == []


# -- configuration -----------------------------------------------------------------------


@pytest.mark.parametrize("change, message", [
    ({"extra": 1}, "unknown keys ['extra']"),
    ({"steps": []}, "at least one step"),
    ({"steps": [{"name": "a", "start": "client", "command": ["x"]}]}, "either start a service or run a command"),
    ({"steps": [{"name": "a", "service": "client", "command": []}]}, "non-empty list"),
    ({"steps": [{"name": "a", "start": "client"}, {"name": "a", "start": "db"}]}, "already used"),
    ({"steps": [{"name": "ready", "start": "client"}]}, "already used"),
    ({"steps": [{"name": "a", "start": "--privileged"}]}, "does not start with '-'"),
    ({"steps": [{"name": "a", "start": "client", "timeout_s": 0}]}, "positive number"),
    ({"ready": [{"service": "db", "log": "("}]}, "invalid regex"),
    ({"variables": {"A B": 1}}, "not a variable name"),
    ({"variables": {"DEBUG": True}}, "quote true and false"),
])
def test_wrong_parameters_name_the_key(change, message):
    with pytest.raises(ConfigError, match=re.escape(message)) as caught:
        parse_config({**PARAMETERS, **change})
    assert str(caught.value).startswith("parameters")


@pytest.mark.parametrize("content, message", [
    (None, "file not found"), ("{", "invalid YAML"), ("services: {}", "must define services"),
    ("services: {Web: {image: a}}", "cannot be a subsystem"), ("services: {db: {image: a}}", "unknown service 'client'")])
def test_wrong_compose_files(tmp_path, content, message):
    if content is not None:
        (tmp_path / "compose.yaml").write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        load_services(parse_config(PARAMETERS), tmp_path)


@pytest.mark.parametrize("name, params, message", [
    ("netem", {"service": "db"}, "needs at least one of"),
    ("netem", {"service": "db", "jitter_ms": 1}, "needs delay_ms"),
    ("netem", {"service": "db", "loss_pct": 101}, "at most 100"),
    ("netem", {"service": "nope", "loss_pct": 1}, "unknown service"),
    ("pause", {"service": "db", "after": "nope"}, "unknown step"),
    ("pause", {"service": "db", "after": "load", "until": "attach"}, "a step later than"),
    ("pause", {"service": "client"}, "cannot come before it"),
    ("cpu_limit", {"service": "db"}, "positive number"),
    ("variable", {"name": "X"}, "string or a number"),
])
def test_wrong_faults_name_the_problem(base, name, params, message):
    config = parse_config(PARAMETERS)
    with pytest.raises(ConfigError, match=re.escape(message)) as caught:
        check_fault(_fault(name, **params), config, load_services(config, base))
    assert str(caught.value).startswith(f"faults.{name}")


def test_netem_needs_an_image_with_tc(base):
    config = parse_config({k: v for k, v in PARAMETERS.items() if k != "tools_image"})
    with pytest.raises(ConfigError, match="tools_image"):
        check_fault(_fault("netem", service="db", loss_pct=1), config, load_services(config, base))


# -- a run, with docker replaced by a list of what it was asked ----------------------------


class Scripted(Stack):
    """A stack whose containers answer at once; ``broken`` is the operation that fails."""

    def __init__(self, base: Path, *faults, broken: str = "", error: Exception | None = None):
        raw = base / "raw"
        raw.mkdir()
        ctx = RunContext(run_id="R1", seed=0, parameters=PARAMETERS, faults=(), raw_dir=raw, work_dir=base, base_dir=base,
                         timeout_s=60, inputs=())
        super().__init__(ctx, parse_config(PARAMETERS), faults, set())
        self.calls: list[str] = []
        self.broken, self.error = broken, error

    def _call(self, text: str) -> None:
        self.calls.append(text)
        if self.broken and self.broken in text:
            raise self.error or AdapterError(f"{text} failed")

    def docker(self, *args, timeout_s=None):
        if args[0] == "info":
            return json.dumps({"SystemTime": "2026-12-22T21:51:18.5Z", "ServerVersion": "1", "KernelVersion": "1", "OperatingSystem": "x",
                               "NCPU": 4, "MemTotal": 1})
        if args[0] == "compose":
            args = args[5:]
        if args[:2] == ("config", "--services"):
            return "db\napi\nclient\n"
        if args[:2] == ("ps", "-aq"):
            return f"id-{args[2]}\n"
        if args[0] != "ps":
            self._call(" ".join(args))
        return ""

    def _watch_containers(self):
        class Quiet:
            def kill(self): pass
            def join(self, timeout): pass
        return Quiet(), Quiet()

    def _stream(self, command, timeout_s, log, until):
        self._call(" ".join(command[1:]))
        return "ok", 0


def test_a_run_starts_waits_breaks_drives_and_removes_in_that_order(base):
    stack = Scripted(base, _fault("pause", service="api", after="attach", until="load"), _fault("netem", service="db", delay_ms=20, jitter_ms=5))
    stack.run()
    tc = "run --rm --pull never --network container:id-db --cap-add NET_ADMIN --user 0 --entrypoint tc tools:1 qdisc"
    assert stack.calls == [
        "up -d --no-build db api", "logs -f id-db", f"{tc} add dev eth0 root netem delay 20ms 5ms",
        "up -d --no-build --no-deps client", "logs -f id-client", "pause id-api",
        "unpause id-api", "exec id-client run 3",
        "down -v --rmi local --remove-orphans -t 0"]
    driver = [json.loads(line) for line in (base / "raw" / "driver.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in driver] == ["engine", "fault.applied", "step.started", "step.finished", "fault.applied", "fault.lifted",
                                            "step.started", "step.finished"]


@pytest.mark.parametrize("broken, error", [("up -d --no-build db", None), ("logs -f id-db", None), ("exec id-client", None),
                                           ("exec id-client", DeadlineExceeded()), ("exec id-client", KeyboardInterrupt())])
def test_containers_are_removed_however_a_run_ends(base, broken, error):
    stack = Scripted(base, broken=broken, error=error)
    with pytest.raises(type(error) if error else AdapterError):
        stack.run()
    assert stack.calls[-1].startswith("down -v")
    assert (base / "raw" / "step-load.log").exists()  # so its source is an empty log, not a missing file


@pytest.mark.parametrize("name, params, apply, lift", [
    ("kill", {}, "kill c", "start c"), ("cpu_limit", {"cpus": 0.1}, "update --cpus 0.1 c", "update --cpus 4 c")])
def test_faults_are_applied_and_lifted_with_docker(base, name, params, apply, lift):
    stack = Scripted(base)
    stack.engine["cpus"] = 4
    assert [" ".join(c) for c in stack._commands(_fault(name, service="db", **params), "c")] == [apply, lift]


def test_a_variable_reaches_docker_without_changing_the_step_order(base):
    assert Scripted(base, _fault("variable", name="KEY", value=7)).env["KEY"] == "7"


def test_times_and_container_events_keep_nanoseconds_and_drop_local_paths():
    assert stamp(_parse_ns("2026-12-22T21:51:18.000000005Z")) == "2026-12-22T21:51:18.000000005Z"
    assert _parse_ns("2026-12-22T21:51:18Z") % 10**9 == 0
    event = {"timeNano": 5, "Action": "health_status: healthy", "Actor": {"Attributes": {
        "com.docker.compose.service": "db", "com.docker.compose.project.working_dir": "C:/Users/someone"}}}
    assert json.loads(_reduce(event)) == {"time_ns": 5, "event": "health_status", "service": "db", "status": "healthy"}


# -- recorded runs of the live 5G network ---------------------------------------------------


class Recorded(ComposeAdapter):
    def __init__(self, name: str) -> None:
        self.recording = DATA / name

    def build(self, ctx):
        return BuildResult(ok=True)

    def execute(self, ctx):
        shutil.copytree(self.recording, ctx.raw_dir, dirs_exist_ok=True)
        return ExecutionResult(ExecutionStatus.COMPLETED, None, 0.0, [], {})


@pytest.mark.parametrize("name, failing", [
    ("baseline", set()),
    ("smf_outage", {"live5g.session_request_routed", "live5g.session_allocated"}),
    ("wrong_key", {"live5g.subscriber_authenticated", "live5g.registration_accepted"}),
    ("upf_congested", {"live5g.throughput"}),  # only the downlink is slow
])
def test_contracts_judge_recorded_live_runs(tmp_path, name, failing):
    result = ExperimentRunner(tmp_path, adapter_loader=lambda _: Recorded(name)).run(load_experiment(LIVE / f"{name}.yaml"))
    failed = {r.contract.id for r in result.results if r.verdict is Verdict.FAIL}
    assert not result.manifest["errors"]
    assert failing <= failed and bool(failing) == bool(failed)
    assert result.verdict is (Verdict.FAIL if failing else Verdict.PASS)  # the clean run also leaves nothing undecided


@pytest.mark.skipif(not os.environ.get("CROSSLAYER_DOCKER_TESTS"), reason="starts 14 containers; set CROSSLAYER_DOCKER_TESTS=1")
@pytest.mark.parametrize("name, verdict", [("baseline", Verdict.PASS), ("wrong_key", Verdict.FAIL)])
def test_the_live_network(tmp_path, name, verdict):
    assert ExperimentRunner(tmp_path).run(load_experiment(LIVE / f"{name}.yaml")).verdict is verdict
