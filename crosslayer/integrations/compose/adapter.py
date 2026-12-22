"""Adapter for any system that runs under Docker Compose.

An experiment names a compose file, the steps that drive the system, and the
log profile that reads each service's log. The adapter starts the system,
injects the experiment's faults, runs the steps, saves every container's log,
and removes the containers. A new system needs a compose file and log profiles,
no Python::

    adapter: compose
    parameters:
      compose_file: compose.yaml
      ready: [{service: gnb, log: "NG Setup procedure is successful"}]
      steps:
        - {name: attach, start: ue, until: "PDU Session establishment is successful", timeout_s: 20}
        - {name: ping, service: ue, command: [ping, -c, 20, 10.45.0.1], timeout_s: 30}
      sources:
        - {service: ue, profile: ueransim_ue.yaml}
        - {step: ping, profile: ping.yaml}
      tools_image: gradiant/ueransim:3.3.0     # contains `tc`; only the netem fault needs it
    faults:
      - {name: netem, params: {service: ue, loss_pct: 10, after: attach}}

* build:     check the compose file, pull or build its images
* execute:   start every service that no step starts, wait for ``ready``, then
             run the steps in order with faults going in and out between them
* collect:   ``<service>.log``, ``step-<name>.log``, ``containers.jsonl`` (container
             life events), ``driver.jsonl`` (steps and faults) and the compose file
* normalize: logs through ``textlog`` profiles, plus ``step.*`` and ``container.*`` events

A service is a subsystem of the same name. All containers of one host share
its clock, so timestamps of different services are comparable; the driver's own
timestamps are shifted onto that clock, and its uncertainty is recorded.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from crosslayer.core.adapters.base import (
    AdapterDescription,
    Artifact,
    BuildResult,
    Capability,
    EventSpec,
    ExecutionResult,
    ExecutionStatus,
    FaultRequest,
    FaultSpec,
    NormalizationResult,
    RunContext,
    SystemAdapter,
)
from crosslayer.core.contracts.loader import load_contracts_file
from crosslayer.core.contracts.model import BoundaryContract
from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.events import NormalizedEvent, Severity
from crosslayer.core.telemetry.store import order_events
from crosslayer.core.yamlio import load_yaml
from crosslayer.integrations.compose.config import FAULTS, check_fault, check_service, load_services, parse_config, parse_fault
from crosslayer.integrations.compose.stack import (
    CONTAINER_EVENTS,
    CONTAINER_LOG,
    DRIVER_LOG,
    DeadlineExceeded,
    Stack,
    service_log,
)
from crosslayer.integrations.textlog.adapter import (
    ResolvedSource,
    Source,
    catalog,
    parse_joins,
    parse_sources,
    parse_subsystems,
    read_logs,
    resolve_source,
    validate_joins,
)
from crosslayer.integrations.textlog.profile import LogProfile, load_profile

SOURCE_SYSTEM = "compose"
COMPOSE_COPY = "compose.yaml"
CONTRACTS_PATH = Path(__file__).with_name("contracts.yaml")
_SUBSYSTEMS = ("containers", "driver")
_STEP_ATTRIBUTES = ("step.duration_ms", "step.exit_code", "step.outcome", "step.service")
_ERRORS = {"die", "oom"}


class ComposeAdapter(SystemAdapter):
    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="compose",
            adapter_version="0.1.0",
            system="any system that runs under Docker Compose",
            system_version=None,
            subsystems=_SUBSYSTEMS,
            description="Starts a Docker Compose system, injects network, processor and outage faults, drives it with "
                        "steps, and reads its containers' logs with textlog profiles.",
            external_dependencies=("Docker with Compose v2", "the compose file's images (ids are in the manifest)"),
        )

    def describe_for(self, parameters: Mapping[str, Any], base_dir: Path) -> AdapterDescription:
        """The compose file's services, the parts its log profiles name, and ``subsystems``."""
        described = self.describe()
        services = load_services(parse_config(parameters), base_dir)
        named = {s for p in _profiles(parameters, base_dir) for s in p.subsystems}
        return AdapterDescription(**{**described.__dict__, "subsystems": tuple(sorted(
            {*_SUBSYSTEMS, *services, *named, *parse_subsystems(parameters)}))})

    def capabilities(self) -> frozenset[Capability]:
        return frozenset(Capability)

    def faults(self) -> list[FaultSpec]:
        return list(FAULTS)

    def faults_for(self, parameters: Mapping[str, Any], base_dir: Path) -> list[FaultSpec]:
        """The same for every system; called at plan time, so it also checks the files that parameters name."""
        services = load_services(parse_config(parameters), base_dir)
        for source in _entries(parameters):
            if "service" in source:
                check_service(source["service"], services, "parameters.sources")
        validate_joins(parse_joins(parameters), _resolve(parameters, base_dir, base_dir))
        return self.faults()

    def contracts(self) -> list[BoundaryContract]:
        return load_contracts_file(CONTRACTS_PATH)

    def event_catalog(self) -> list[EventSpec]:
        return [
            EventSpec("step.started", ("driver",), ("step.service",), ("step",), "a step of the experiment began"),
            EventSpec("step.finished", ("driver",), _STEP_ATTRIBUTES, ("step",),
                      "it ended: outcome ok, failed or timeout"),
            *(EventSpec(f"container.{name}", ("containers",), ("container.service", *extra))
              for name, extra in _container_events().items()),
        ]

    def event_catalog_for(self, parameters: Mapping[str, Any], base_dir: Path) -> list[EventSpec]:
        services = tuple(sorted(load_services(parse_config(parameters), base_dir)))
        own = [spec if spec.event_type.startswith("step.") else EventSpec(spec.event_type, services, spec.attributes)
               for spec in self.event_catalog()]
        return own + catalog(_profiles(parameters, base_dir))

    def validate_parameters(self, parameters: Mapping[str, Any]) -> None:
        parse_config(parameters)
        _sources(parameters)
        parse_joins(parameters)
        parse_subsystems(parameters)

    def validate_faults(self, faults: Sequence[FaultRequest]) -> None:
        for fault in faults:
            parse_fault(fault)

    # -- lifecycle ------------------------------------------------------------------------

    def build(self, ctx: RunContext) -> BuildResult:
        """Fetch images first, so a slow download never counts against the experiment's timeout."""
        stack = self._stack(ctx)
        stack.compose("config", "-q", timeout_s=60)
        services = load_yaml(stack.file.read_text(encoding="utf-8"))["services"].values()
        built = any(isinstance(service, dict) and "build" in service for service in services)
        stack.compose("pull", "-q", "--ignore-buildable", "--policy", "missing", timeout_s=1800)
        if built:
            stack.compose("build", "-q", timeout_s=1800)
        tools = stack.config.tools_image
        if tools is not None and any(f.name == "netem" for f in stack.faults):
            if not stack.docker("images", "-q", tools, timeout_s=60).strip():
                stack.docker("pull", "-q", tools, timeout_s=1800)
        return BuildResult(ok=True, details={"compose_sha256": hashlib.sha256(stack.file.read_bytes()).hexdigest()})

    def execute(self, ctx: RunContext) -> ExecutionResult:
        stack = self._stack(ctx)
        started = time.monotonic()
        status = ExecutionStatus.COMPLETED
        try:
            stack.run()
        except DeadlineExceeded:
            status = ExecutionStatus.TIMEOUT
        return ExecutionResult(status, None, time.monotonic() - started,
                               ["docker", "compose", "up"], {"engine": stack.engine})

    def _stack(self, ctx: RunContext) -> Stack:
        if ctx.inputs:
            raise ConfigError("the compose adapter runs a live system; analyze existing logs with textlog",
                              location="inputs")
        config = parse_config(ctx.parameters)
        services = load_services(config, ctx.base_dir)
        faults = [parse_fault(f) for f in ctx.faults]
        for fault in faults:
            check_fault(fault, config, services)
        stamped = {e["service"] for e in _entries(ctx.parameters) if e.get("docker_timestamps")}
        return Stack(ctx, config, faults, stamped)

    def collect(self, ctx: RunContext, execution: ExecutionResult | None) -> list[Artifact]:
        config = parse_config(ctx.parameters)
        shutil.copyfile(ctx.base_dir / config.compose_file, ctx.raw_dir / COMPOSE_COPY)
        about = {
            DRIVER_LOG: "steps and faults, as the driver saw them",
            CONTAINER_LOG: "container life events from Docker, reduced to the fields used here",
            COMPOSE_COPY: f"copy of {config.compose_file}",
            **{s.artifact: f"output of step {s.name}, each line stamped on arrival" for s in config.steps},
        }
        return [Artifact(path.name, path, description=about.get(path.name, "container log"))
                for path in sorted(ctx.raw_dir.iterdir()) if path.is_file()]

    def normalize(self, ctx: RunContext, artifacts: Sequence[Artifact]) -> NormalizationResult:
        paths = {a.name: a.path for a in artifacts}
        result = read_logs(ctx, _resolve(ctx.parameters, ctx.base_dir, ctx.raw_dir), paths, parse_joins(ctx.parameters))
        own = [*_driver_events(ctx, paths[DRIVER_LOG]), *_container_log_events(ctx, paths[CONTAINER_LOG])]
        result.events = order_events([*result.events, *own])
        result.stats["events"] = len(result.events)
        return result


def _entries(parameters: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``parameters.sources``: which profile reads each service's log or step's output."""
    raw = parameters.get("sources", [])
    if not isinstance(raw, list):
        raise ConfigError("must be a list", location="parameters.sources")
    for i, entry in enumerate(raw):
        loc = f"parameters.sources[{i}]"
        if not isinstance(entry, Mapping) or ("service" in entry) == ("step" in entry):
            raise ConfigError("must be a mapping that names one service or one step", location=loc)
        if not isinstance(entry.get("service", entry.get("step")), str):
            raise ConfigError("must name a service or a step", location=loc)
        if not isinstance(entry.get("docker_timestamps", False), bool):
            raise ConfigError("must be true or false", location=f"{loc}.docker_timestamps")
        if "docker_timestamps" in entry and "step" in entry:
            raise ConfigError("is only for a service; step output always has them", location=f"{loc}.docker_timestamps")
    return [dict(entry) for entry in raw]


def _sources(parameters: Mapping[str, Any]) -> list[Source]:
    """The same as ``textlog`` sources, whose input is the log that this adapter saves."""
    entries = _entries(parameters)
    if not entries:
        return []
    steps = {s.name: s for s in parse_config(parameters).steps if s.command is not None}
    for i, entry in enumerate(entries):
        entry.pop("docker_timestamps", None)
        if "step" in entry:
            step = entry.pop("step")
            if step not in steps:
                raise ConfigError(f"no step {step!r} runs a command (steps that do: {sorted(steps)})",
                                  location=f"parameters.sources[{i}].step")
            entry["input"] = steps[step].artifact
        else:
            entry["input"] = service_log(entry.pop("service"))
    return parse_sources({"sources": entries})


def _profiles(parameters: Mapping[str, Any], base_dir: Path) -> list[LogProfile]:
    selected = [load_profile(s.profile, base_dir, loc=f"{s.loc}.profile") for s in _sources(parameters)]
    return list({p.path: p for p in selected}.values())


def _resolve(parameters: Mapping[str, Any], base_dir: Path, raw_dir: Path) -> list[ResolvedSource]:
    """Containers run on UTC unless told otherwise, and a live log is from this year."""
    resolved = []
    for source in _sources(parameters):
        spec = load_profile(source.profile, base_dir, loc=f"{source.loc}.profile").timestamp
        defaults: dict[str, Any] = {}
        if source.utc_offset is None and spec.utc_offset is None and not spec.has_zone:
            defaults["utc_offset"] = "+00:00"
        if source.year is None and spec.year is None and not spec.has_year:
            # ponytail: a run across New Year misdates logs without a year; take it from the driver log if that matters.
            defaults["year"] = datetime.now(timezone.utc).year
        resolved.append(resolve_source(Source(**{**source.__dict__, **defaults}), raw_dir / source.input, base_dir))
    return resolved


def _container_events() -> dict[str, tuple[str, ...]]:
    extra = {"die": ("container.exit_code",), "health_status": ("container.health",)}
    return {name: extra.get(name, ()) for name in CONTAINER_EVENTS}


def _driver_events(ctx: RunContext, path: Path) -> list[NormalizedEvent]:
    """Steps only. Faults stay in the raw log: they are ground truth, which no contract should be able to see."""
    events = []
    confidence: dict[str, Any] = {"timestamp_source": "driver_clock"}
    for lineno, record in _records(path):
        if record["event"] == "engine":
            confidence["clock_uncertainty_ms"] = record["clock_uncertainty_ms"]
        elif record["event"].startswith("step."):
            finished = record["event"] == "step.finished"
            failed = finished and record["outcome"] != "ok"
            values = {"step.service": record["service"]}
            if finished:
                values |= {f"step.{key}": record[key] for key in ("outcome", "duration_ms", "exit_code")
                           if record[key] is not None}
            events.append(NormalizedEvent(
                run_id=ctx.run_id, event_id=f"{DRIVER_LOG}:{lineno}", source_system=SOURCE_SYSTEM, subsystem="driver",
                timestamp_ns=record["time_ns"], event_type=record["event"],
                severity=Severity.ERROR if failed else Severity.INFO, correlation_ids={"step": record["step"]},
                attributes=values, raw_artifact_ref=ctx.raw_ref(DRIVER_LOG, lineno),
                confidence_metadata=dict(confidence),
            ))
    return events


def _container_log_events(ctx: RunContext, path: Path) -> list[NormalizedEvent]:
    events = []
    for lineno, record in _records(path):
        values = {"container.service": record["service"]}
        if "exit_code" in record:
            values["container.exit_code"] = record["exit_code"]
        if "status" in record:
            values["container.health"] = record["status"]
        bad = record["event"] in _ERRORS and record.get("exit_code") != 0
        events.append(NormalizedEvent(
            run_id=ctx.run_id, event_id=f"{CONTAINER_LOG}:{lineno}", source_system=SOURCE_SYSTEM,
            subsystem=record["service"], timestamp_ns=record["time_ns"], event_type=f"container.{record['event']}",
            severity=Severity.ERROR if bad else Severity.INFO, attributes=values,
            raw_artifact_ref=ctx.raw_ref(CONTAINER_LOG, lineno),
            confidence_metadata={"timestamp_source": "docker_daemon_clock"},
        ))
    return events


def _records(path: Path) -> list[tuple[int, dict[str, Any]]]:
    return [(n, json.loads(line)) for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)]
