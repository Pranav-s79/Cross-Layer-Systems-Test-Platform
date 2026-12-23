"""Adapter for a device on a bench: firmware on a board, or on an emulator of one.

The adapter runs commands. Which board, probe, serial port and power supply they
talk to is the experiment's business, so a new bench needs no Python::

    adapter: device
    parameters:
      files: [fw/main.c, fw/board.h]          # what the firmware is made of; their hash is recorded
      build: [[make, -C, fw]]
      flash: [[esptool, --port, COM5, write_flash, "0x0", fw/app.bin]]
      console: ["{python}", serial_console.py, COM5, 115200]
      reset: [esptool, --port, COM5, run]
      steps:
        - {name: boot, until: "app ready", timeout_s: 10}
        - {name: soak, wait_s: 30}
        - {name: power, command: ["{python}", meter.py], timeout_s: 10}
      stop: [["{python}", relay.py, "off"]]
      instruments:
        supply:
          set: ["{python}", psu.py, "{volts}"]
          restore: ["{python}", psu.py, "3.3"]
          limits: {volts: [2.6, 3.6]}
      sources:
        - {profile: console.yaml}             # the console
        - {step: power, profile: meter.yaml}  # what a step's command printed
    faults:
      - {name: instrument, params: {instrument: supply, set: {volts: 2.7}, after: boot, until: power}}

* build:     the ``build`` commands
* execute:   restore the instruments that the experiment uses, ``flash``, open the console,
             ``reset``, then the steps in order with instruments set and restored between them
* collect:   ``console.log`` and ``step-<name>.log``, each line stamped on arrival,
             ``bench.log`` (what the other commands printed), ``driver.jsonl`` (steps and faults)
* normalize: logs through ``textlog`` profiles, plus ``step.*`` and ``console.ended``

**Safety.** A value outside an instrument's limits is refused before anything runs.
Every instrument is restored and every ``stop`` command is run however the run ends:
also when it fails, runs out of time, or its worker is stopped. If that does not work the
run is an ERROR that says so. Nothing can run after a power cut or ``kill -9``, so set the
limits in the instrument too.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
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
from crosslayer.integrations.compose.stack import DRIVER_LOG, DeadlineExceeded
from crosslayer.integrations.device.bench import BENCH_LOG, CONSOLE_LOG, Bench
from crosslayer.integrations.device.config import FAULTS, check_fault, parse_config, resolve_faults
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

CONTRACTS_PATH = Path(__file__).with_name("contracts.yaml")
_SUBSYSTEMS = ("device", "driver")
BUILD_TIMEOUT_S = 1800.0


class DeviceAdapter(SystemAdapter):
    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="device",
            adapter_version="0.1.0",
            system="firmware on a board or an emulator, with lab instruments around it",
            system_version=None,
            subsystems=_SUBSYSTEMS,
            description="Builds and flashes firmware, watches its console, sets lab instruments within limits and restores them.",
            external_dependencies=("the programs that the experiment's commands name",),
        )

    def describe_for(self, parameters: Mapping[str, Any], base_dir: Path) -> AdapterDescription:
        """The parts that the log profiles name, ``subsystems``, and a hash of ``files`` as the system's version."""
        named = {s for p in _profiles(parameters, base_dir) for s in p.subsystems}
        return replace(self.describe(), system_version=_version(parse_config(parameters).files, base_dir),
                       subsystems=tuple(sorted({*_SUBSYSTEMS, *named, *parse_subsystems(parameters)})))

    def capabilities(self) -> frozenset[Capability]:
        return frozenset(Capability)

    def faults(self) -> list[FaultSpec]:
        return list(FAULTS)

    def faults_for(self, parameters: Mapping[str, Any], base_dir: Path) -> list[FaultSpec]:
        """The same for every bench; called at plan time, so it also checks the files that parameters name."""
        parse_config(parameters)
        validate_joins(parse_joins(parameters), _resolve(parameters, base_dir, base_dir))
        return self.faults()

    def contracts(self) -> list[BoundaryContract]:
        return load_contracts_file(CONTRACTS_PATH)

    def event_catalog(self) -> list[EventSpec]:
        return [
            EventSpec("step.started", ("driver",), (), ("step",), "a step of the experiment began"),
            EventSpec("step.finished", ("driver",), ("step.duration_ms", "step.exit_code", "step.outcome"), ("step",),
                      "it ended: outcome ok, failed or timeout"),
            EventSpec("console.ended", ("device",), ("console.exit_code",), (), "the console command ended before the experiment did"),
        ]

    def event_catalog_for(self, parameters: Mapping[str, Any], base_dir: Path) -> list[EventSpec]:
        return self.event_catalog() + catalog(_profiles(parameters, base_dir))

    def validate_parameters(self, parameters: Mapping[str, Any]) -> None:
        parse_config(parameters)
        _sources(parameters)
        parse_joins(parameters)
        parse_subsystems(parameters)

    def validate_faults(self, faults: Sequence[FaultRequest]) -> None:
        for fault in faults:
            check_fault(fault)

    # -- lifecycle ------------------------------------------------------------------------

    def build(self, ctx: RunContext) -> BuildResult:
        bench, config = _bench(ctx), parse_config(ctx.parameters)
        bench.prepare(config.build, "build", BUILD_TIMEOUT_S)
        return BuildResult(ok=True)

    def execute(self, ctx: RunContext) -> ExecutionResult:
        bench, started = _bench(ctx), time.monotonic()
        status = ExecutionStatus.COMPLETED
        try:
            bench.run()
        except DeadlineExceeded:
            status = ExecutionStatus.TIMEOUT
        return ExecutionResult(status, None, time.monotonic() - started, list(parse_config(ctx.parameters).console))

    def collect(self, ctx: RunContext, execution: ExecutionResult | None) -> list[Artifact]:
        about = {DRIVER_LOG: "steps and faults, as the driver saw them", BENCH_LOG: "what build, flash, reset, stop and instrument commands printed",
                 CONSOLE_LOG: "the device's console, each line stamped on arrival"}
        return [Artifact(path.name, path, description=about.get(path.name, "output of a step, each line stamped on arrival"))
                for path in sorted(ctx.raw_dir.iterdir()) if path.is_file()]

    def normalize(self, ctx: RunContext, artifacts: Sequence[Artifact]) -> NormalizationResult:
        paths = {a.name: a.path for a in artifacts}
        result = read_logs(ctx, _resolve(ctx.parameters, ctx.base_dir, ctx.raw_dir), paths, parse_joins(ctx.parameters))
        result.events = order_events([*result.events, *_driver_events(ctx, paths[DRIVER_LOG])])
        result.stats["events"] = len(result.events)
        return result


def _version(files: Sequence[str], base_dir: Path) -> str | None:
    digest = hashlib.sha256()
    for i, name in enumerate(files):
        try:
            digest.update(f"{name}:{hashlib.sha256((base_dir / name).read_bytes()).hexdigest()};".encode())
        except OSError as exc:
            raise ConfigError(f"cannot read {name}: {exc.strerror}", location=f"parameters.files[{i}]") from None
    return f"sha256:{digest.hexdigest()[:12]}" if files else None


def _bench(ctx: RunContext) -> Bench:
    config = parse_config(ctx.parameters)
    return Bench(ctx, config, *resolve_faults(ctx.faults, config))


def _sources(parameters: Mapping[str, Any]) -> list[Source]:
    """The same as ``textlog`` sources, whose input is the log that this adapter stores."""
    raw = parameters.get("sources", [])
    if not isinstance(raw, list):
        raise ConfigError("must be a list", location="parameters.sources")
    steps = {s.name: s for s in parse_config(parameters).steps if s.command is not None}
    entries = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, Mapping) or "input" in entry:
            raise ConfigError("must be a mapping with profile, and step unless it is the console", location=f"parameters.sources[{i}]")
        step = entry.get("step")
        if step is not None and step not in steps:
            raise ConfigError(f"no step {step!r} runs a command (steps that do: {sorted(steps)})", location=f"parameters.sources[{i}].step")
        entries.append({**{k: v for k, v in entry.items() if k != "step"}, "input": CONSOLE_LOG if step is None else steps[step].artifact})
    return parse_sources({"sources": entries}) if entries else []


def _profiles(parameters: Mapping[str, Any], base_dir: Path) -> list[LogProfile]:
    selected = [load_profile(s.profile, base_dir, loc=f"{s.loc}.profile") for s in _sources(parameters)]
    return list({p.path: p for p in selected}.values())


def _resolve(parameters: Mapping[str, Any], base_dir: Path, raw_dir: Path) -> list[ResolvedSource]:
    return [resolve_source(s, raw_dir / s.input, base_dir) for s in _sources(parameters)]


def _driver_events(ctx: RunContext, path: Path) -> list[NormalizedEvent]:
    """No faults: they stay in the raw log, because they are ground truth, which no contract should be able to see."""
    events = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        record = json.loads(line)
        kind = record["event"]
        if kind.startswith("fault."):
            continue
        group = "console" if kind == "console.ended" else "step"
        events.append(NormalizedEvent(
            run_id=ctx.run_id, event_id=f"{DRIVER_LOG}:{lineno}", source_system="device",
            subsystem="device" if group == "console" else "driver", timestamp_ns=record["time_ns"], event_type=kind,
            severity=Severity.ERROR if group == "console" or record.get("outcome", "ok") != "ok" else Severity.INFO,
            correlation_ids={"step": record["step"]} if "step" in record else {},
            attributes={f"{group}.{key}": record[key] for key in ("outcome", "duration_ms", "exit_code") if record.get(key) is not None},
            raw_artifact_ref=ctx.raw_ref(DRIVER_LOG, lineno), confidence_metadata={"timestamp_source": "driver_clock"},
        ))
    return events
