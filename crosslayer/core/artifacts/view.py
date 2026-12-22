"""A run as the pages show it: read back from a stored bundle, or straight from a run that just ended.

Hashes prove a bundle is what its author wrote, not that it has the right
shape. :func:`read_view` is the one place that reads a stored bundle's JSON for
a page: the service accepts an upload only if it gets through here, so pages
never meet a missing key or a list where a number belongs. :func:`run_view`
takes the core's own objects, which need no checking.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TypeVar

from crosslayer.core.adapters.base import AdapterDescription, InterfaceSpec
from crosslayer.core.artifacts.bundle import MANIFEST
from crosslayer.core.contracts.loader import parse_contract
from crosslayer.core.contracts.model import BoundaryContract, ContractResult
from crosslayer.core.errors import ConfigError
from crosslayer.core.verdict import Verdict

MAX_JSON_BYTES = 64 * 1024 * 1024
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STARTED = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$")
_T = TypeVar("_T")


class Malformed(ValueError):
    """The bundle's JSON does not have the documented shape."""


@dataclass(frozen=True)
class Evidence:
    event_id: str
    event_type: str
    subsystem: str
    timestamp_ns: int
    ref: str | None


@dataclass(frozen=True)
class Finding:
    kind: str
    message: str
    timestamp_ns: int | None
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class ContractView:
    id: str
    title: str
    owner: str
    source: str
    destination: str
    severity: str
    version: int | None
    verdict: Verdict
    summary: str
    error: str | None
    first_violation_ns: int | None
    findings: tuple[Finding, ...]
    parsed: BoundaryContract | None
    """The contract as this run defined it; None if this version of CrossLayer cannot parse it."""

    @property
    def violations(self) -> list[Finding]:
        return [f for f in self.findings if f.kind == "violation"]


@dataclass(frozen=True)
class Suspect:
    subsystem: str
    interface: str | None
    probability: float
    evidence: tuple[tuple[str, str], ...]
    """(contract id, role) of each failing contract that points here."""
    against: tuple[tuple[str, str], ...] = ()
    """(contract id, role) of each contract that involves it and passed."""


@dataclass(frozen=True)
class RunView:
    run_id: str
    experiment: str
    description: str
    seed: int | None
    verdict: Verdict
    started_at: str
    finished_at: str | None
    config_hash: str
    adapter: str
    event_count: int
    errors: tuple[tuple[str, str], ...]
    files: dict[str, int]
    """Every bundle file and its size, from the manifest."""
    contracts: tuple[ContractView, ...]
    localization: tuple[str, str]
    """(status, reason)."""
    suspects: tuple[Suspect, ...]
    system: AdapterDescription
    mode: str = ""
    faults: tuple[tuple[str, str], ...] = ()
    """(name, targeted subsystem or empty) of each injected fault."""
    stages: Mapping[str, float] = field(default_factory=dict)
    """Seconds each stage of the run took."""
    unweighed: tuple[str, ...] = ()
    """Contracts the localization could not use, because they were inconclusive."""

    def results(self) -> list[ContractResult]:
        """The core's own result objects, for functions that take them."""
        return [ContractResult(c.parsed, c.verdict, c.summary) for c in self.contracts if c.parsed is not None]


def _is(value: Any, kind: type[_T], what: str) -> _T:
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise Malformed(f"{what} is not a {kind.__name__}")
    return value


def _dict(value: Any, what: str) -> dict[str, Any]:
    return _is(value, dict, what)


def _list(value: Any, what: str) -> list[Any]:
    return _is(value, list, what)


def _text(value: Any, what: str) -> str:
    text = _is(value, str, what)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise Malformed(f"{what} is not valid Unicode text") from None
    return text


def _int(value: Any, what: str) -> int:
    number = _is(value, int, what)
    if not -2**63 <= number < 2**63:
        raise Malformed(f"{what} does not fit in 64 bits")
    return number


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 1e300:
        raise Malformed(f"{what} is not a number")
    return float(value)


def _maybe(check: Callable[[Any, str], _T], value: Any, what: str) -> _T | None:
    return None if value is None else check(value, what)


def _verdict(value: Any, what: str) -> Verdict:
    try:
        return Verdict(_text(value, what))
    except ValueError:
        raise Malformed(f"{what} is not a verdict") from None


def _load(bundle: Path, name: str) -> dict[str, Any]:
    path = bundle / name
    if path.stat().st_size > MAX_JSON_BYTES:
        raise Malformed(f"{name} is larger than {MAX_JSON_BYTES} bytes")
    return _dict(json.loads(path.read_text(encoding="utf-8")), name)


def _finding(raw: Any, where: str) -> Finding:
    doc = _dict(raw, where)
    evidence = tuple(
        Evidence(_text(e.get("event_id"), f"{where}.evidence.event_id"),
                 _text(e.get("event_type"), f"{where}.evidence.event_type"),
                 _text(e.get("subsystem"), f"{where}.evidence.subsystem"),
                 _int(e.get("timestamp_ns"), f"{where}.evidence.timestamp_ns"),
                 _maybe(_text, e.get("raw_artifact_ref"), f"{where}.evidence.raw_artifact_ref"))
        for e in (_dict(e, f"{where}.evidence") for e in _list(doc.get("evidence", []), f"{where}.evidence")))
    _dict(doc.get("details", {}), f"{where}.details")
    return Finding(_text(doc.get("kind"), f"{where}.kind"), _text(doc.get("message"), f"{where}.message"),
                   _maybe(_int, doc.get("timestamp_ns"), f"{where}.timestamp_ns"), evidence)


def _contract(raw: Any, where: str) -> ContractView:
    item = _dict(raw, where)
    r = _dict(item.get("result"), f"{where}.result")
    definition = _dict(item.get("definition", {}), f"{where}.definition")
    try:
        parsed = parse_contract(definition, where)
    except (ConfigError, TypeError, ValueError, AttributeError):
        parsed = None
    return ContractView(
        id=_text(r.get("contract_id"), f"{where}.contract_id"),
        title=_text(r.get("title") or "", f"{where}.title"),
        owner=_text(r.get("owner") or "", f"{where}.owner"),
        source=_text(r.get("source") or "", f"{where}.source"),
        destination=_text(r.get("destination") or "", f"{where}.destination"),
        severity=_text(r.get("severity") or "", f"{where}.severity"),
        version=_maybe(_int, r.get("version"), f"{where}.version"),
        verdict=_verdict(r.get("verdict"), f"{where}.verdict"),
        summary=_text(r.get("summary") or "", f"{where}.summary"),
        error=_maybe(_text, r.get("error"), f"{where}.error"),
        first_violation_ns=_maybe(_int, r.get("first_violation_ns"), f"{where}.first_violation_ns"),
        findings=tuple(_finding(f, f"{where}.findings[{i}]")
                       for i, f in enumerate(_list(r.get("findings", []), f"{where}.findings"))),
        parsed=parsed)


def _suspect(raw: Any, where: str) -> Suspect:
    h = _dict(raw, where)
    evidence, against = (
        tuple((_text(e.get("contract"), f"{where}.{key}.contract"), _text(e.get("role"), f"{where}.{key}.role"))
              for e in (_dict(e, f"{where}.{key}") for e in _list(h.get(key, []), f"{where}.{key}")))
        for key in ("evidence", "counter_evidence"))
    return Suspect(_text(h.get("subsystem"), f"{where}.subsystem"), _maybe(_text, h.get("interface"), f"{where}.interface"),
                   _number(h.get("probability"), f"{where}.probability"), evidence, against)


def _system(bundle: Path) -> AdapterDescription:
    doc = _dict(_load(bundle, "versions.json").get("adapter"), "versions.adapter")
    interfaces = tuple(
        InterfaceSpec(*(_text(i.get(k), f"versions.adapter.interfaces.{k}") for k in ("name", "source", "destination")))
        for i in (_dict(i, "versions.adapter.interfaces")
                  for i in _list(doc.get("interfaces", []), "versions.adapter.interfaces")))
    return AdapterDescription(
        name=_text(doc.get("name"), "versions.adapter.name"),
        adapter_version=_text(doc.get("adapter_version") or "", "versions.adapter.adapter_version"),
        system=_text(doc.get("system") or "", "versions.adapter.system"),
        system_version=_maybe(_text, doc.get("system_version"), "versions.adapter.system_version"),
        subsystems=tuple(_text(s, "versions.adapter.subsystems")
                         for s in _list(doc.get("subsystems", []), "versions.adapter.subsystems")),
        interfaces=interfaces)


def read_view(bundle: Path) -> RunView:
    """Read and check every part the service uses. Raises :class:`Malformed`."""
    try:
        return _read_view(bundle)
    except Malformed:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise Malformed(f"unreadable bundle document ({type(exc).__name__})") from exc


def _read_view(bundle: Path) -> RunView:
    manifest = _load(bundle, MANIFEST)
    run_id = _text(manifest.get("run_id"), "run_id")
    if not RUN_ID.match(run_id):
        raise Malformed("run_id has characters other than letters, digits, '.', '_' and '-', or is too long")
    started = _text(manifest.get("started_at"), "started_at")
    if not _STARTED.match(started):
        raise Malformed("started_at is not a UTC time such as 2026-11-01T12:00:00.000Z")
    dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
    experiment = _dict(manifest.get("experiment"), "experiment")
    name = _text(experiment.get("name"), "experiment.name")
    if not 0 < len(name) <= 200:
        raise Malformed("experiment.name must have 1 to 200 characters")
    events = _dict(manifest.get("events"), "events")
    _text(events.get("fingerprint"), "events.fingerprint")
    files = {_text(f.get("path"), "files.path"): _int(f.get("bytes"), "files.bytes")
             for f in (_dict(f, "files") for f in _list(manifest.get("files"), "files"))}
    faults = tuple((_text(f.get("name"), "faults.name"), _text(f.get("target_subsystem") or "", "faults.target_subsystem"))
                   for f in (_dict(f, "faults") for f in _list(manifest.get("faults") or [], "faults")))
    _maybe(_dict, manifest.get("ground_truth"), "ground_truth")

    contracts = tuple(_contract(c, f"contracts[{i}]")
                      for i, c in enumerate(_list(_load(bundle, "contracts.json").get("contracts"), "contracts")))
    if len({c.id for c in contracts}) != len(contracts):
        raise Malformed("contracts.json has two results for one contract id")
    timings = _load(bundle, "timings.json") if "timings.json" in files else {}
    stages = {stage: _number(seconds, f"timings.stages.{stage}")
              for stage, seconds in _dict(timings.get("stages", {}), "timings.stages").items()}
    localization = _load(bundle, "localization.json") if "localization.json" in files else {}
    summary = _dict(manifest.get("localization") or {}, "localization")
    for i, top in enumerate(_list(summary.get("top") or [], "localization.top")):
        _suspect(top, f"localization.top[{i}]")  # what the index stores
    return RunView(
        run_id=run_id, experiment=name, description=_text(experiment.get("description") or "", "experiment.description"),
        seed=_maybe(_int, experiment.get("seed"), "experiment.seed"),
        verdict=_verdict(manifest.get("verdict"), "verdict"), started_at=started,
        finished_at=_maybe(_text, manifest.get("finished_at"), "finished_at"),
        config_hash=_text(manifest.get("config_hash"), "config_hash"),
        adapter=_text(_dict(manifest.get("adapter"), "adapter").get("name"), "adapter.name"),
        event_count=_int(events.get("count"), "events.count"),
        errors=tuple((_text(e.get("stage") or "", "errors.stage"), _text(e.get("message") or "", "errors.message"))
                     for e in (_dict(e, "errors") for e in _list(manifest.get("errors") or [], "errors"))),
        files=files, contracts=contracts,
        localization=(_text(localization.get("status") or "not recorded", "localization.status"),
                      _text(localization.get("reason") or "", "localization.reason")),
        suspects=tuple(_suspect(h, f"localization.hypotheses[{i}]")
                       for i, h in enumerate(_list(localization.get("hypotheses") or [], "localization.hypotheses"))),
        system=_system(bundle), mode=_text(manifest.get("mode") or "", "mode"), faults=faults, stages=stages,
        unweighed=tuple(_text(c, "localization.unresolved_contracts")
                        for c in _list(localization.get("unresolved_contracts") or [], "localization.unresolved_contracts")))


def run_view(manifest: Mapping[str, Any], results: Sequence[ContractResult], timings: Mapping[str, float],
             localization: Mapping[str, Any], system: AdapterDescription) -> RunView:
    """The view of a run that just ended, from the objects its bundle is written from."""
    def contract(r: ContractResult) -> ContractView:
        c = r.contract
        findings = tuple(
            Finding(str(f.kind), f.message, f.timestamp_ns,
                    tuple(Evidence(e.event_id, e.event_type, e.subsystem, e.timestamp_ns, e.raw_artifact_ref) for e in f.evidence))
            for f in r.findings)
        return ContractView(c.id, c.title, c.owner, c.source, c.destination, str(c.severity), c.version, r.verdict, r.summary,
                            r.error, r.first_violation_ns, findings, c)

    def roles(items: Sequence[Mapping[str, Any]]) -> tuple[tuple[str, str], ...]:
        return tuple((e["contract"], e.get("role", "")) for e in items)

    experiment = manifest["experiment"]
    return RunView(
        run_id=manifest["run_id"], experiment=experiment["name"], description=experiment.get("description") or "",
        seed=experiment["seed"], verdict=Verdict(manifest["verdict"]), started_at=manifest.get("started_at") or "",
        finished_at=manifest.get("finished_at"), config_hash=manifest["config_hash"], adapter=manifest["adapter"]["name"],
        event_count=(manifest.get("events") or {}).get("count", 0),
        errors=tuple((e.get("stage", ""), e.get("message", "")) for e in manifest.get("errors") or []),
        files={}, contracts=tuple(contract(r) for r in results),
        localization=(localization.get("status", "not recorded"), localization.get("reason") or ""),
        suspects=tuple(Suspect(s["subsystem"], s.get("interface"), s["probability"], roles(s.get("evidence", [])),
                               roles(s.get("counter_evidence", []))) for s in localization.get("hypotheses", [])),
        system=system, mode=manifest.get("mode", ""),
        faults=tuple((f["name"], f.get("target_subsystem") or "") for f in manifest.get("faults") or []),
        stages=dict(timings), unweighed=tuple(localization.get("unresolved_contracts") or ()))


# Stored bundles never change, so a view read once stays right.
stored_view = lru_cache(maxsize=16)(read_view)
