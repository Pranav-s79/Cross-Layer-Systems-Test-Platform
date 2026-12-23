"""The ``device`` adapter's parameters and faults, checked before anything is switched on."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from crosslayer.core.adapters.base import FaultRequest, FaultSpec
from crosslayer.core.errors import ConfigError
from crosslayer.integrations.compose.config import _keys, _list, _NAME_RE, _positive, _regex, _str, _value, _variable

START = "start"
"""The moment after the reset and before the first step."""

Command = tuple[str, ...]
_PARAMETERS = {"files", "variables", "build", "flash", "console", "reset", "steps", "stop", "instruments", "sources", "joins", "subsystems"}
_BUILT_IN = {"python", "run"}
"""``{python}``: this interpreter. ``{run}``: a name that no other run has, for example for a container."""
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

FAULTS = (
    FaultSpec("instrument", "Set a lab instrument to a value within its limits, and restore it afterwards.", "",
              parameters={"instrument": "one of parameters.instruments", "set": "value for each of the instrument's limits",
                          "after": "apply after this step (default: `start`, before the first step)",
                          "until": "restore before this step (default: at the end of the run)"}),
    FaultSpec("variable", "Run with another value for one of parameters.variables, for example to build a defect in.", "",
              parameters={"name": "the variable", "value": "value to use"}),
)


@dataclass(frozen=True)
class Step:
    """Exactly one of: wait for a console line, let time pass, run a command."""

    name: str
    timeout_s: float
    until: re.Pattern[str] | None = None
    wait_s: float | None = None
    command: Command | None = None

    @property
    def artifact(self) -> str:
        return f"step-{self.name}.log"


@dataclass(frozen=True)
class Instrument:
    name: str
    set: Command
    restore: Command
    limits: Mapping[str, tuple[float, float]]
    starts_safe: bool = False
    """It is part of an emulator, so it is gone with the device and every run finds it restored."""


@dataclass(frozen=True)
class Config:
    files: tuple[str, ...]
    variables: Mapping[str, str]
    build: tuple[Command, ...]
    flash: tuple[Command, ...]
    console: Command
    reset: Command | None
    steps: tuple[Step, ...]
    stop: tuple[Command, ...]
    instruments: Mapping[str, Instrument]


@dataclass(frozen=True)
class Fault:
    instrument: Instrument
    values: Mapping[str, str]
    after: str
    until: str | None


def fill(command: Command, values: Mapping[str, str]) -> list[str]:
    """Put values in place of ``{name}``. Part by part, and never through a shell, so no value can add an argument."""
    return [_PLACEHOLDER_RE.sub(lambda m: values[m[1]], part) for part in command]


def parse_config(parameters: Mapping[str, Any]) -> Config:
    """Check the shape of ``parameters`` (no file access)."""
    _keys(parameters, _PARAMETERS, "parameters")
    raw = parameters.get("variables", {})
    if not isinstance(raw, Mapping):
        raise ConfigError("must be a mapping of variable name to value", location="parameters.variables")
    variables = {_variable(k, "parameters.variables"): _value(v, f"parameters.variables.{k}") for k, v in raw.items()}
    if taken := set(variables) & _BUILT_IN:
        raise ConfigError(f"{sorted(taken)} already have a meaning", location="parameters.variables")
    known = set(variables) | _BUILT_IN

    def commands(key: str) -> tuple[Command, ...]:
        return tuple(_command(c, f"parameters.{key}[{i}]", known) for i, c in enumerate(_list(parameters.get(key, []), f"parameters.{key}")))

    steps: list[Step] = []
    for i, entry in enumerate(_list(parameters.get("steps"), "parameters.steps")):
        step = _step(entry, f"parameters.steps[{i}]", known)
        if step.name in {START, *(s.name for s in steps)}:
            raise ConfigError(f"step name {step.name!r} is already used", location=f"parameters.steps[{i}].name")
        steps.append(step)
    if not steps:
        raise ConfigError("must list at least one step", location="parameters.steps")
    instruments = parameters.get("instruments", {})
    if not isinstance(instruments, Mapping):
        raise ConfigError("must be a mapping of name to {set, restore, limits}", location="parameters.instruments")
    files = _list(parameters.get("files", []), "parameters.files")
    return Config(
        tuple(_str(f, f"parameters.files[{i}]") for i, f in enumerate(files)), variables, commands("build"), commands("flash"), _command(parameters.get("console"), "parameters.console", known),
        _command(parameters["reset"], "parameters.reset", known) if "reset" in parameters else None,
        tuple(steps), commands("stop"),
        {name: _instrument(name, entry, f"parameters.instruments.{name}", known) for name, entry in instruments.items()},
    )


def _command(raw: Any, loc: str, known: set[str]) -> Command:
    parts = _list(raw, loc)
    if not parts or not all(isinstance(p, (str, int, float)) and not isinstance(p, bool) for p in parts):
        raise ConfigError("must be a non-empty list of strings and numbers", location=loc)
    command = tuple(str(p) for p in parts)
    if unknown := _placeholders(command) - known:
        raise ConfigError(f"unknown placeholders {sorted(unknown)} (known: {sorted(known)})", location=loc)
    return command


def _placeholders(command: Command) -> set[str]:
    return {name for part in command for name in _PLACEHOLDER_RE.findall(part)}


def _step(raw: Any, loc: str, known: set[str]) -> Step:
    _keys(raw, {"name", "until", "wait_s", "command", "timeout_s"}, loc)
    name = _str(raw.get("name"), f"{loc}.name")
    if not _NAME_RE.match(name):
        raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=f"{loc}.name")
    if len({"until", "wait_s", "command"} & set(raw)) != 1:
        raise ConfigError("must have exactly one of until (a console line), wait_s and command", location=loc)
    if "wait_s" in raw and "timeout_s" in raw:
        raise ConfigError("is not for a step that only waits", location=f"{loc}.timeout_s")
    return Step(
        name, _positive(raw.get("timeout_s", 60), f"{loc}.timeout_s"),
        _regex(raw["until"], f"{loc}.until") if "until" in raw else None,
        _positive(raw["wait_s"], f"{loc}.wait_s") if "wait_s" in raw else None,
        _command(raw["command"], f"{loc}.command", known) if "command" in raw else None)


def _instrument(name: Any, raw: Any, loc: str, known: set[str]) -> Instrument:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ConfigError("must be lowercase letters, digits, '_' or '-'", location=loc)
    _keys(raw, {"set", "restore", "limits", "starts_safe"}, loc)
    limits: dict[str, tuple[float, float]] = {}
    declared = raw.get("limits", {})
    if not isinstance(declared, Mapping):
        raise ConfigError("must be a mapping of value name to [lowest, highest]", location=f"{loc}.limits")
    for key, pair in declared.items():
        where = f"{loc}.limits.{key}"
        if _variable(key, where) in known:
            raise ConfigError("already is a variable", location=where)
        if not isinstance(pair, list) or len(pair) != 2 or not all(map(_is_number, pair)) or not pair[0] <= pair[1]:
            raise ConfigError("must be [lowest, highest]", location=where)
        limits[key] = (pair[0], pair[1])
    apply = _command(raw.get("set"), f"{loc}.set", known | set(limits))
    if unused := set(limits) - _placeholders(apply):
        raise ConfigError(f"does not use {sorted(unused)}, which has limits", location=f"{loc}.set")
    if "restore" not in raw:
        raise ConfigError("is required: the command that makes the instrument safe again", location=f"{loc}.restore")
    if not isinstance(raw.get("starts_safe", False), bool):
        raise ConfigError("must be true or false", location=f"{loc}.starts_safe")
    return Instrument(name, apply, _command(raw["restore"], f"{loc}.restore", known), limits, raw.get("starts_safe", False))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < float("inf")


def check_fault(request: FaultRequest) -> None:
    """What can be checked of a fault without the parameters."""
    loc, params = f"faults.{request.name}", request.params
    if request.name == "variable":
        _variable(params.get("name"), f"{loc}.name")
        _value(params.get("value"), f"{loc}.value")
        return
    _str(params.get("instrument"), f"{loc}.instrument")
    if not isinstance(params.get("set", {}), Mapping):
        raise ConfigError("must be a mapping of value name to number", location=f"{loc}.set")


def resolve_faults(requests: Sequence[FaultRequest], config: Config) -> tuple[dict[str, str], list[Fault]]:
    """The variables to run with, and the instrument faults, every value within its limits."""
    variables = dict(config.variables)
    faults: list[Fault] = []
    moments = [START, *(s.name for s in config.steps)]
    for request in requests:
        check_fault(request)
        loc, params = f"faults.{request.name}", request.params
        if request.name == "variable":
            if params["name"] not in variables:
                raise ConfigError(f"unknown variable {params['name']!r} (there are {sorted(variables)})", location=f"{loc}.name")
            variables[params["name"]] = _value(params["value"], f"{loc}.value")
            continue
        instrument = config.instruments.get(params["instrument"])
        if instrument is None:
            raise ConfigError(f"unknown instrument {params['instrument']!r} (there are {sorted(config.instruments)})", location=f"{loc}.instrument")
        given = params.get("set", {})
        if set(given) != set(instrument.limits):
            raise ConfigError(f"must give exactly {sorted(instrument.limits)}", location=f"{loc}.set")
        for key, value in given.items():
            low, high = instrument.limits[key]
            if not _is_number(value) or not low <= value <= high:
                raise ConfigError(f"{value!r} is outside the limits of instrument {instrument.name!r}, {low} to {high}", location=f"{loc}.set.{key}")
        after, until = params.get("after", START), params.get("until")
        if after not in moments:
            raise ConfigError(f"unknown step {after!r} (one of {moments})", location=f"{loc}.after")
        if until is not None and (until not in moments or moments.index(until) <= moments.index(after)):
            raise ConfigError(f"must be a step later than {after!r}", location=f"{loc}.until")
        if any(f.instrument is instrument for f in faults):
            raise ConfigError(f"instrument {instrument.name!r} is already used by another fault", location=loc)
        faults.append(Fault(instrument, {k: str(v) for k, v in given.items()}, after, until))
    return variables, faults
