"""The ``compose`` adapter's parameters and faults, checked before any container starts."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from crosslayer.core.adapters.base import FaultRequest, FaultSpec
from crosslayer.core.errors import ConfigError
from crosslayer.core.yamlio import YAMLError, load_yaml

READY = "ready"
"""The moment after the ``ready`` conditions hold and before the first step."""

_PARAMETERS = {"compose_file", "variables", "ready", "steps", "sources", "joins", "subsystems", "tools_image"}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_VARIABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_WINDOW = {
    "after": "inject after this step (default: `ready`, before the first step)",
    "until": "lift the fault before this step (default: keep it to the end)",
}
_NETEM = ("delay_ms", "jitter_ms", "loss_pct", "rate_kbit")

FAULTS = (
    FaultSpec("netem", "Delay, lose or rate-limit the traffic that leaves a service.", "",
              parameters={"service": "service whose outgoing traffic is changed", "delay_ms": "added delay",
                          "jitter_ms": "random variation of the delay", "loss_pct": "packets lost, in percent",
                          "rate_kbit": "bandwidth limit", "interface": "network interface (default eth0)", **_WINDOW}),
    FaultSpec("cpu_limit", "Limit a service to a share of one or more processors.", "",
              parameters={"service": "service to limit", "cpus": "processors it may use, for example 0.1", **_WINDOW}),
    FaultSpec("pause", "Freeze every process of a service.", "",
              parameters={"service": "service to freeze", **_WINDOW}),
    FaultSpec("kill", "Kill a service; lifting the fault starts it again.", "",
              parameters={"service": "service to kill", **_WINDOW}),
    FaultSpec("variable", "Start the system with another value for a variable of its compose file.", "",
              parameters={"name": "variable the compose file reads as ${NAME}", "value": "value to use"}),
)


@dataclass(frozen=True)
class Condition:
    """A service's log has to show a line that matches ``log`` within ``timeout_s``."""

    service: str
    log: re.Pattern[str]
    timeout_s: float


@dataclass(frozen=True)
class Step:
    """Start a service (``command`` is None) or run a command in one that is running."""

    name: str
    service: str
    command: tuple[str, ...] | None
    until: re.Pattern[str] | None
    timeout_s: float

    @property
    def artifact(self) -> str:
        return f"step-{self.name}.log"


@dataclass(frozen=True)
class Config:
    compose_file: str
    variables: Mapping[str, str]
    ready: tuple[Condition, ...]
    steps: tuple[Step, ...]
    tools_image: str | None

    @property
    def workload(self) -> list[str]:
        """Services that a step starts, so they are not started with the rest."""
        return [s.service for s in self.steps if s.command is None]


@dataclass(frozen=True)
class Fault:
    name: str
    service: str | None
    values: Mapping[str, Any]
    after: str = READY
    until: str | None = None


def parse_config(parameters: Mapping[str, Any]) -> Config:
    """Check the shape of ``parameters`` (no file access)."""
    _keys(parameters, _PARAMETERS, "parameters")
    variables = parameters.get("variables", {})
    if not isinstance(variables, Mapping):
        raise ConfigError("must be a mapping of variable name to value", location="parameters.variables")
    ready = []
    for i, raw in enumerate(_list(parameters.get("ready", []), "parameters.ready")):
        loc = f"parameters.ready[{i}]"
        _keys(raw, {"service", "log", "timeout_s"}, loc)
        ready.append(Condition(_str(raw.get("service"), f"{loc}.service"), _regex(raw.get("log"), f"{loc}.log"),
                               _positive(raw.get("timeout_s", 60), f"{loc}.timeout_s")))
    steps: list[Step] = []
    for i, raw in enumerate(_list(parameters.get("steps"), "parameters.steps")):
        step = _step(raw, f"parameters.steps[{i}]")
        if any(s.name == step.name for s in steps) or step.name == READY:
            raise ConfigError(f"step name {step.name!r} is already used", location=f"parameters.steps[{i}].name")
        steps.append(step)
    if not steps:
        raise ConfigError("must list at least one step", location="parameters.steps")
    tools = parameters.get("tools_image")
    return Config(
        compose_file=_str(parameters.get("compose_file"), "parameters.compose_file"),
        variables={_variable(k, "parameters.variables"): _value(v, f"parameters.variables.{k}")
                   for k, v in variables.items()},
        ready=tuple(ready),
        steps=tuple(steps),
        tools_image=None if tools is None else _str(tools, "parameters.tools_image"),
    )


def _step(raw: Any, loc: str) -> Step:
    _keys(raw, {"name", "start", "until", "service", "command", "timeout_s"}, loc)
    name = _str(raw.get("name"), f"{loc}.name")
    if not _NAME_RE.match(name):
        raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=f"{loc}.name")
    timeout = _positive(raw.get("timeout_s", 60), f"{loc}.timeout_s")
    if ("start" in raw) == ("command" in raw):
        raise ConfigError("must either start a service or run a command in one", location=loc)
    if "start" in raw:
        if "service" in raw:
            raise ConfigError("is only for a command; start already names the service", location=f"{loc}.service")
        until = _regex(raw["until"], f"{loc}.until") if "until" in raw else None
        return Step(name, _str(raw["start"], f"{loc}.start"), None, until, timeout)
    if "until" in raw:
        raise ConfigError("is only for a step that starts a service", location=f"{loc}.until")
    command = _list(raw["command"], f"{loc}.command")
    if not command or not all(isinstance(part, (str, int, float)) and not isinstance(part, bool) for part in command):
        raise ConfigError("must be a non-empty list of strings and numbers", location=f"{loc}.command")
    return Step(name, _str(raw.get("service"), f"{loc}.service"), tuple(str(part) for part in command), None, timeout)


def load_services(config: Config, base_dir: Path) -> list[str]:
    """The compose file's services; every service that the configuration names must be one of them."""
    path = (base_dir / config.compose_file).resolve()
    if not path.is_file():
        raise ConfigError(f"file not found: {path}", location="parameters.compose_file")
    try:
        doc = load_yaml(path.read_text(encoding="utf-8"))
    except (YAMLError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid YAML: {exc}", location=str(path)) from None
    services = doc.get("services") if isinstance(doc, dict) else None
    if not isinstance(services, dict) or not services:
        raise ConfigError("must define services", location=str(path))
    for name in services:
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise ConfigError(f"service {name!r} cannot be a subsystem: use lowercase letters, digits, '_' or '-'",
                              location=str(path))
    named = [(c.service, f"parameters.ready[{i}].service") for i, c in enumerate(config.ready)]
    named += [(s.service, f"parameters.steps[{i}]") for i, s in enumerate(config.steps)]
    for service, loc in named:
        check_service(service, services, loc)
    return list(services)


def check_service(service: str, services: Mapping[str, Any] | Sequence[str], loc: str) -> None:
    if service not in services:
        raise ConfigError(f"unknown service {service!r} (the compose file has {sorted(services)})", location=loc)


def parse_fault(request: FaultRequest) -> Fault:
    loc = f"faults.{request.name}"
    params = request.params
    if request.name == "variable":
        name = _variable(params.get("name"), f"{loc}.name")
        return Fault("variable", None, {name: _value(params.get("value"), f"{loc}.value")})
    service = _str(params.get("service"), f"{loc}.service")
    values: dict[str, Any] = {}
    if request.name == "netem":
        values = {k: _positive(params[k], f"{loc}.{k}") for k in _NETEM if k in params}
        if not values:
            raise ConfigError(f"needs at least one of {list(_NETEM)}", location=loc)
        if "jitter_ms" in values and "delay_ms" not in values:
            raise ConfigError("needs delay_ms, which it varies", location=f"{loc}.jitter_ms")
        if values.get("loss_pct", 0) > 100:
            raise ConfigError("must be at most 100", location=f"{loc}.loss_pct")
        values["interface"] = _str(params.get("interface", "eth0"), f"{loc}.interface")
    elif request.name == "cpu_limit":
        values = {"cpus": _positive(params.get("cpus"), f"{loc}.cpus")}
    until = params.get("until")
    return Fault(request.name, service, values, _str(params.get("after", READY), f"{loc}.after"),
                 None if until is None else _str(until, f"{loc}.until"))


def check_fault(fault: Fault, config: Config, services: Sequence[str]) -> None:
    """Check what a fault names against the configuration, which ``validate_faults`` does not see."""
    if fault.service is None:
        return
    loc = f"faults.{fault.name}"
    check_service(fault.service, services, f"{loc}.service")
    moments = [READY, *(s.name for s in config.steps)]
    if fault.after not in moments:
        raise ConfigError(f"unknown step {fault.after!r} (one of {moments})", location=f"{loc}.after")
    if fault.until is not None and (fault.until not in moments
                                    or moments.index(fault.until) <= moments.index(fault.after)):
        raise ConfigError(f"must be a step later than {fault.after!r}", location=f"{loc}.until")
    started = {s.service: i for i, s in enumerate(config.steps, start=1) if s.command is None}
    if moments.index(fault.after) < started.get(fault.service, 0):
        raise ConfigError(f"step {moments[started[fault.service]]!r} starts service {fault.service!r}, "
                          "so the fault cannot come before it", location=f"{loc}.after")
    if fault.name == "netem" and config.tools_image is None:
        raise ConfigError("is required by the netem fault: an image that contains `tc`",
                          location="parameters.tools_image")


# -- validation helpers -------------------------------------------------------------------


def _keys(value: Any, allowed: set[str], loc: str) -> None:
    if not isinstance(value, Mapping):
        raise ConfigError("must be a mapping", location=loc)
    unknown = set(value) - allowed
    if unknown:
        raise ConfigError(f"unknown keys {sorted(map(str, unknown))} (allowed: {sorted(allowed)})", location=loc)


def _str(value: Any, loc: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("-"):  # never an option to docker
        raise ConfigError("must be a non-empty string that does not start with '-'", location=loc)
    return value


def _list(value: Any, loc: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError("must be a list", location=loc)
    return value


def _positive(value: Any, loc: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ConfigError("must be a positive number", location=loc)
    return value


def _regex(value: Any, loc: str) -> re.Pattern[str]:
    if not isinstance(value, str) or not value:
        raise ConfigError("must be a regular expression", location=loc)
    try:
        return re.compile(value)
    except re.error as exc:
        raise ConfigError(f"invalid regex: {exc}", location=loc) from None


def _variable(value: Any, loc: str) -> str:
    if not isinstance(value, str) or not _VARIABLE_RE.match(value):
        raise ConfigError(f"{value!r} is not a variable name", location=loc)
    return value


def _value(value: Any, loc: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ConfigError("must be a string or a number (quote true and false)", location=loc)
    return str(value)
