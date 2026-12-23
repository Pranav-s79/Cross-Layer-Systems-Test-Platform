"""Adapter for OpenTelemetry traces, logs and metrics saved as OTLP/JSON.

Analyze mode only. It reads what the OpenTelemetry Collector's ``file`` exporter
writes (one JSON object per line), or any single OTLP/JSON document::

    adapter: otlp
    inputs: [telemetry.jsonl]
    parameters:
      services: [checkout, {name: payment, offset_ms: 12}]
      subsystems: [bank]            # parts that send no telemetry but that contracts name

A service is a subsystem of the same name, in lowercase with ``_`` for every other
character; ``collector`` stands for the telemetry pipeline itself. Each record becomes one event, a span two:

* ``span.started``, ``span.ended`` and ``span.event`` (what a span recorded on the way)
* ``log.record``
* ``metric.sample`` (gauge or sum) and ``metric.distribution`` (histogram or summary)

Facts of the record itself are attributes under ``otel.``; the record's own
attributes keep their names in lowercase, under ``attr.`` if they have no dot.
``trace``, ``span`` and ``parent_span`` are correlation ids.

Telemetry is evidence with holes: it is sampled, dropped and sent twice. Repeated
spans count once. Spans whose parent is missing, services that sent nothing and
services that are not listed are reported as diagnostics.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from crosslayer.core.adapters.base import (
    AdapterDescription,
    Artifact,
    Capability,
    EventSpec,
    ExecutionResult,
    NormalizationResult,
    ParseDiagnostic,
    RunContext,
    SystemAdapter,
)
from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.events import NormalizedEvent, Severity
from crosslayer.core.telemetry.store import order_events
from crosslayer.core.units import ms_to_ns
from crosslayer.integrations.textlog.adapter import parse_subsystems

_PARAMETERS = {"services", "subsystems"}
_KINDS = {1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer"}
_STATUS = {1: "ok", 2: "error"}
_SEVERITIES = ((21, Severity.CRITICAL), (17, Severity.ERROR), (13, Severity.WARNING), (9, Severity.INFO), (1, Severity.DEBUG))
_TRACE_ID, _SPAN_ID = re.compile(r"^(?!0+$)[0-9a-f]{32}$"), re.compile(r"^(?!0+$)[0-9a-f]{16}$")
_IDS = ("trace", "span", "parent_span")


def subsystem_of(service: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "_", service.lower())


def parse_services(parameters: Mapping[str, Any]) -> dict[str, tuple[str, int]]:
    """Each service's name -> (subsystem, clock offset in ns)."""
    unknown = set(parameters) - _PARAMETERS
    if unknown:
        raise ConfigError(f"unknown parameters {sorted(unknown)} (allowed: {sorted(_PARAMETERS)})", location="parameters")
    raw = parameters.get("services")
    if not isinstance(raw, list) or not raw:
        raise ConfigError("must list the services to read, by their service.name", location="parameters.services")
    services: dict[str, tuple[str, int]] = {}
    for i, item in enumerate(raw):
        loc = f"parameters.services[{i}]"
        entry = {"name": item} if isinstance(item, str) else item
        if not isinstance(entry, Mapping) or set(entry) - {"name", "offset_ms"}:
            raise ConfigError("must be a name, or a mapping with name and offset_ms", location=loc)
        name, offset = entry.get("name"), entry.get("offset_ms", 0)
        if not isinstance(name, str) or not re.match(r"[A-Za-z0-9]", name):
            raise ConfigError("must be a service name that starts with a letter or digit", location=loc)
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ConfigError("must be a number of milliseconds", location=f"{loc}.offset_ms")
        subsystem = subsystem_of(name)
        if subsystem in {s for s, _ in services.values()}:
            raise ConfigError(f"subsystem {subsystem!r} already belongs to another service", location=loc)
        try:
            services[name] = (subsystem, ms_to_ns(offset))
        except ValueError as exc:
            raise ConfigError(str(exc), location=f"{loc}.offset_ms") from None
    return services


class OtlpAdapter(SystemAdapter):
    def describe(self) -> AdapterDescription:
        return AdapterDescription(
            name="otlp", adapter_version="0.1.0", system="any system that sends OpenTelemetry", system_version=None,
            subsystems=("collector",),
            description="Analyze mode only: turns OTLP/JSON traces, logs and metrics into events, one subsystem per service.")

    def describe_for(self, parameters: Mapping[str, Any], base_dir: Path) -> AdapterDescription:
        named = [s for s, _ in parse_services(parameters).values()]
        return replace(self.describe(), subsystems=tuple(sorted({"collector", *named, *parse_subsystems(parameters)})))

    def capabilities(self) -> frozenset[Capability]:
        return frozenset({Capability.COLLECT, Capability.NORMALIZE})

    def validate_parameters(self, parameters: Mapping[str, Any]) -> None:
        parse_services(parameters)
        parse_subsystems(parameters)

    def event_catalog(self) -> list[EventSpec]:
        return []

    def event_catalog_for(self, parameters: Mapping[str, Any], base_dir: Path) -> list[EventSpec]:
        subsystems = tuple(sorted(s for s, _ in parse_services(parameters).values()))
        own = {
            "span.started": ("otel.name", "otel.kind"),
            "span.ended": ("otel.name", "otel.kind", "otel.duration_ms", "otel.status", "otel.status_message"),
            "span.event": ("otel.name",),
            "log.record": ("otel.body", "otel.severity_text"),
            "metric.sample": ("otel.name", "otel.unit", "otel.value"),
            "metric.distribution": ("otel.name", "otel.unit", "otel.count", "otel.sum", "otel.mean", "otel.min", "otel.max"),
        }
        # "*": the records' own attributes are whatever the system under test sends.
        return [EventSpec(name, subsystems, (*attributes, "*"), () if name.startswith("metric") else _IDS)
                for name, attributes in own.items()]

    def collect(self, ctx: RunContext, execution: ExecutionResult | None) -> list[Artifact]:
        if not ctx.inputs:
            raise ConfigError("list at least one OTLP/JSON file", location="inputs")
        artifacts: list[Artifact] = []
        for given in ctx.inputs:
            name = given.name[:-3] if given.suffix.lower() == ".gz" else given.name
            if any(a.name == name for a in artifacts):
                raise ConfigError(f"two files are named {name!r}; raw artifacts are stored by file name, so rename one", location="inputs")
            try:
                data = given.read_bytes()
                data = gzip.decompress(data) if given.suffix.lower() == ".gz" else data
            except (OSError, EOFError) as exc:
                raise ConfigError(f"cannot read {given}: {exc}", location="inputs") from None
            target = ctx.raw_dir / name
            target.write_bytes(data)
            artifacts.append(Artifact(name, target, description="OTLP/JSON telemetry"))
        return artifacts

    def normalize(self, ctx: RunContext, artifacts: Sequence[Artifact]) -> NormalizationResult:
        reader = _Reader(ctx, parse_services(ctx.parameters))
        for artifact in artifacts:
            reader.read(artifact)
        return reader.result()


class _Reader:
    def __init__(self, ctx: RunContext, services: Mapping[str, tuple[str, int]]) -> None:
        self.ctx, self.services = ctx, services
        self.events: list[NormalizedEvent] = []
        self.diagnostics: list[ParseDiagnostic] = []
        self.ignored: Counter[str] = Counter()
        self.seen: Counter[str] = Counter()
        self.spans: set[tuple[str, str]] = set()
        self.parents: list[tuple[str, str]] = []
        self.repeated = 0
        self.at: tuple[str, int] = ("", 0)

    def problem(self, message: str) -> None:
        self.diagnostics.append(ParseDiagnostic(*self.at, message))

    # -- files, batches, records ------------------------------------------------------

    def read(self, artifact: Artifact) -> None:
        for line, doc in self._documents(artifact):
            self.at = (artifact.name, line)
            if not isinstance(doc, dict):
                self.problem("not an OTLP/JSON object")
                continue
            found = False
            for group, scope, kind, handle in (("resourceSpans", "scopeSpans", "spans", self._span),
                                               ("resourceLogs", "scopeLogs", "logRecords", self._log),
                                               ("resourceMetrics", "scopeMetrics", "metrics", self._metric)):
                found |= group in doc
                for resource in _maps(doc.get(group)):
                    attributes, _ = _attributes(_map(resource.get("resource")).get("attributes"))
                    service = str(attributes.get("service.name") or "")
                    records = [r for s in _maps(resource.get(scope)) for r in _maps(s.get(kind))]
                    if service not in self.services:
                        self.ignored[service] += len(records)
                        continue
                    self.seen[service] += len(records)
                    for record in records:
                        try:
                            handle(service, record)
                        except (ValueError, TypeError, OverflowError) as exc:
                            self.problem(f"{service}: {kind[:-1]} {str(record.get('name', ''))[:80]!r}: {exc}")
            if not found:
                self.problem("no resourceSpans, resourceLogs or resourceMetrics")

    def _documents(self, artifact: Artifact) -> Iterator[tuple[int, Any]]:
        """One document per line; a file whose first line is not one is a single document."""
        bad: list[tuple[int, str]] = []
        with artifact.path.open("rb") as fh:
            for number, line in enumerate(fh, start=1):
                if not line.strip():
                    continue
                try:
                    doc = json.loads(line)
                except (ValueError, RecursionError) as exc:
                    if number == 1:
                        break
                    bad.append((number, f"not valid JSON, for example cut off: {exc}"))
                    continue
                yield number, doc
            else:
                self.diagnostics += [ParseDiagnostic(artifact.name, n, text) for n, text in bad]
                return
        try:
            yield 1, json.loads(artifact.path.read_bytes())
        except (ValueError, RecursionError) as exc:
            self.diagnostics.append(ParseDiagnostic(artifact.name, 1, f"not valid JSON: {exc}"))

    # -- one record -> events ----------------------------------------------------------

    def _emit(self, service: str, event_type: str, time_ns: int, own: Mapping[str, Any], raw: Any, *,
              ids: Mapping[str, str] | None = None, severity: Severity = Severity.INFO, clock: str = "service") -> None:
        attributes, dropped = _attributes(raw)
        if dropped:
            self.problem(f"{service}: {event_type}: attributes left out: {', '.join(dropped)}")
        subsystem, offset = self.services[service]
        self.events.append(NormalizedEvent(
            run_id=self.ctx.run_id, event_id=f"E{len(self.events) + 1:06d}", source_system=service, subsystem=subsystem,
            timestamp_ns=time_ns - offset, event_type=event_type, severity=severity, correlation_ids=ids or {},
            attributes={**attributes, **{f"otel.{k}": v for k, v in own.items() if v is not None}},
            raw_artifact_ref=self.ctx.raw_ref(*self.at),
            confidence_metadata={"timestamp_source": clock, "offset_ms": offset / 1e6}))

    def _span(self, service: str, span: Mapping[str, Any]) -> None:
        trace, own_id = str(span.get("traceId", "")).lower(), str(span.get("spanId", "")).lower()
        if not _TRACE_ID.match(trace) or not _SPAN_ID.match(own_id):
            raise ValueError("needs a traceId of 32 and a spanId of 16 hexadecimal digits")
        if (trace, own_id) in self.spans:
            self.repeated += 1
            return
        start, end = _time(span, "startTimeUnixNano"), _time(span, "endTimeUnixNano")
        if not start:
            raise ValueError("has no start time")
        self.spans.add((trace, own_id))
        ids = {"trace": trace, "span": own_id}
        if parent := str(span.get("parentSpanId") or "").lower():
            ids["parent_span"] = parent
            self.parents.append((trace, parent))
        about = {"name": str(span.get("name", "")), "kind": _KINDS.get(_int(span.get("kind", 0)), "unspecified")}
        self._emit(service, "span.started", start, about, span.get("attributes"), ids=ids)
        for event in _maps(span.get("events")):
            self._emit(service, "span.event", _time(event, "timeUnixNano") or start, {"name": str(event.get("name", ""))},
                       event.get("attributes"), ids=ids)
        if end < start:
            raise ValueError("ends before it starts" if end else "has no end time")
        status = _map(span.get("status"))
        code = _STATUS.get(_int(status.get("code", 0)), "unset")
        self._emit(service, "span.ended", end, {**about, "duration_ms": (end - start) / 1e6, "status": code,
                                                "status_message": status.get("message") or None},
                   span.get("attributes"), ids=ids, severity=Severity.ERROR if code == "error" else Severity.INFO)

    def _log(self, service: str, record: Mapping[str, Any]) -> None:
        time_ns, observed = _time(record, "timeUnixNano"), _time(record, "observedTimeUnixNano")
        if not time_ns and not observed:
            raise ValueError("has no time")
        number = _int(record.get("severityNumber", 0))
        severity = next((s for least, s in _SEVERITIES if number >= least), Severity.INFO)
        ids = {name: str(record[key]).lower() for name, key in (("trace", "traceId"), ("span", "spanId")) if record.get(key)}
        self._emit(service, "log.record", time_ns or observed,
                   {"body": _value(record.get("body")), "severity_text": record.get("severityText") or None}, record.get("attributes"),
                   ids=ids, severity=severity, clock="service" if time_ns else "collector (observed time)")

    def _metric(self, service: str, metric: Mapping[str, Any]) -> None:
        about = {"name": str(metric.get("name", "")), "unit": metric.get("unit") or None}
        for kind in ("gauge", "sum", "histogram", "exponentialHistogram", "summary"):
            for point in _maps(_map(metric.get(kind)).get("dataPoints")):
                if _int(point.get("flags", 0)) & 1:  # "no recorded value"
                    continue
                time_ns = _time(point, "timeUnixNano")
                if not time_ns:
                    raise ValueError("has no time")
                if kind in ("gauge", "sum"):
                    value = _int(point["asInt"]) if "asInt" in point else _float(point.get("asDouble"))
                    self._emit(service, "metric.sample", time_ns, {**about, "value": value}, point.get("attributes"))
                else:
                    count = _int(point.get("count", 0))
                    numbers: dict[str, float] = {k: _float(point[k]) for k in ("sum", "min", "max") if k in point}
                    mean = numbers["sum"] / count if count and "sum" in numbers else None
                    self._emit(service, "metric.distribution", time_ns, {**about, "count": count, "mean": mean, **numbers},
                               point.get("attributes"))

    def result(self) -> NormalizationResult:
        def note(message: str) -> None:
            self.diagnostics.append(ParseDiagnostic("services", None, message))

        orphans = sum(parent not in self.spans for parent in self.parents)
        if orphans:
            note(f"{orphans} span(s) name a parent that is not in the capture: part of the trace was sampled out, lost, "
                 "or belongs to a service that is not listed")
        for service, count in sorted(self.ignored.items()):
            note(f"{count} record(s) of {service!r} ignored: not in parameters.services" if service
                 else f"{count} record(s) ignored: their resource has no service.name")
        for service in self.services:
            if not self.seen[service]:
                note(f"no telemetry from {service!r}")
        return NormalizationResult(order_events(self.events), self.diagnostics, {
            "events": len(self.events), "spans": len(self.spans), "repeated_spans": self.repeated, "orphan_spans": orphans,
            "records": dict(self.seen), "ignored": dict(self.ignored), "diagnostics": len(self.diagnostics)})


# -- OTLP/JSON values ------------------------------------------------------------------------


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _maps(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _int(value: Any) -> int:
    """64-bit integers are strings in OTLP/JSON."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{value!r} is not an integer")
    return int(value)


def _float(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not math.isfinite(number := float(value)):
        raise ValueError(f"{value!r} is not a finite number")
    return number


def _time(record: Mapping[str, Any], key: str) -> int:
    return _int(record.get(key) or 0)


def _value(value: Any) -> Any:
    """An ``AnyValue``: a mapping with one key that names the type."""
    for kind, inner in _map(value).items():
        if kind == "intValue":
            return _int(inner)
        if kind == "doubleValue":
            return _float(inner)
        if kind == "arrayValue":
            return [_value(v) for v in _maps(_map(inner).get("values"))]
        if kind == "kvlistValue":
            return {str(v.get("key")): _value(v.get("value")) for v in _maps(_map(inner).get("values"))}
        if kind == "bytesValue":
            return base64.b64decode(str(inner)).hex()
        if kind in ("stringValue", "boolValue"):
            return inner
    return None


def _attributes(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """``KeyValue`` list -> attributes with valid names, and the names of those that could not be kept."""
    found: dict[str, Any] = {}
    dropped: list[str] = []
    for item in _maps(raw):
        key = str(item.get("key", ""))
        name = re.sub(r"[^a-z0-9_.]", "_", key.lower())
        name = name if "." in name else f"attr.{name}"
        try:
            value = _value(item.get("value"))
        except (ValueError, TypeError, RecursionError):
            dropped.append(key)
            continue
        if name in found or not re.match(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$", name):
            dropped.append(key)
            continue
        found[name] = value
    return found, dropped
