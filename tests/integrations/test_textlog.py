"""textlog: declarative log profiles, multi-source normalization, and the
SYNTHETIC two-source example in experiments/textlog/."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import re
import shutil
import warnings
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

from crosslayer.core.adapters import RunContext, check_adapter_conformance, check_events_against_catalog
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator import ExperimentRunner, load_experiment, parse_experiment
from crosslayer.core.telemetry import read_events_jsonl
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.textlog import TextLogAdapter
from crosslayer.integrations.textlog.profile import (
    PROFILES_DIR,
    TimestampParser,
    builtin_profiles,
    load_profile,
)

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments" / "textlog"
CONTRACTS = {"demo.request_answered", "demo.request_flow", "demo.server_status_ok"}
UTC = dt.timezone.utc


def _ns(*args: int, us: int = 0) -> int:
    """Nanoseconds since the epoch for a UTC wall-clock time."""
    return int(dt.datetime(*args, tzinfo=UTC).timestamp()) * 1_000_000_000 + us * 1_000


def _profile_doc() -> dict[str, Any]:
    """A minimal valid profile for a custom (path) profile."""
    return {
        "schema_version": 1,
        "name": "custom",
        "source_system": "custom-app",
        "subsystem": "client",
        "timestamp": {"group": "ts", "format": "%Y-%m-%d %H:%M:%S.%f", "utc_offset": "+00:00"},
        "clock": {"source": "test clock"},
        "rules": [{
            "name": "hello",
            "match": r"^(?P<ts>\S+ \S+) hello id=(?P<id>\S+) n=(?P<n>\S+)(?: tag=(?P<tag>\w+))?$",
            "event_type": "app.hello",
            "attributes": {"app.n": {"group": "n", "type": "int"}, "app.tag": "tag"},
            "correlation": {"item": "id"},
        }],
    }


def _write_profile(directory: Path, doc: dict[str, Any], name: str = "custom.yaml") -> Path:
    path = directory / name
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return path


def _normalize(tmp_path: Path, sources: list[dict[str, Any]], files: dict[str, bytes | str]):
    """Validate, collect and normalize like the runner does, without a bundle."""
    base = tmp_path / "exp"
    base.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        data = content.encode("utf-8") if isinstance(content, str) else content
        (base / name).parent.mkdir(parents=True, exist_ok=True)
        (base / name).write_bytes(data)
    params = {"sources": sources}
    adapter = TextLogAdapter()
    adapter.validate_parameters(params)
    assert adapter.faults_for(params, base) == []
    raw = tmp_path / "raw"
    raw.mkdir()
    ctx = RunContext(run_id="t", seed=0, parameters=params, faults=(), raw_dir=raw, work_dir=tmp_path,
                     base_dir=base, timeout_s=10, inputs=tuple((base / s["input"]).resolve() for s in sources))
    return adapter.normalize(ctx, adapter.collect(ctx, None))


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    out = tmp_path_factory.mktemp("runs")
    runner = ExperimentRunner(out)
    return {name: runner.run(load_experiment(EXPERIMENTS / f"{name}.yaml")) for name in ("baseline", "slow_reply")}


# -- adapter -----------------------------------------------------------------------------


def test_adapter_conforms_and_is_analyze_only():
    adapter = TextLogAdapter()
    assert check_adapter_conformance(adapter) == []
    assert {str(c) for c in adapter.capabilities()} == {"collect", "normalize"}
    assert adapter.faults() == [] and adapter.contracts() == []
    assert adapter.describe().subsystems == ("amf", "client", "gnb", "ngap", "rrc", "server", "smf", "ue")


def test_builtin_profiles_load():
    assert builtin_profiles() == [
        "ocudu_gnb", "open5gs_amf", "open5gs_smf", "synthetic_client", "synthetic_server",
        "ueransim_gnb", "ueransim_ue",
    ]
    for name in builtin_profiles():
        profile = load_profile(name)
        assert profile.builtin and profile.name == name and len(profile.sha256) == 12


def test_builtin_profile_copied_to_a_path_loads_as_custom(tmp_path):
    shutil.copyfile(PROFILES_DIR / "synthetic_client.yaml", tmp_path / "mine.yaml")
    profile = load_profile("mine.yaml", tmp_path)
    assert not profile.builtin and profile.name == "synthetic_client"


# -- profile validation ------------------------------------------------------------------


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    """Change one dotted path in a profile document; None deletes it."""
    def change(doc: dict[str, Any]) -> None:
        *parents, last = path.split(".")
        target: Any = doc
        for key in parents:
            target = target[int(key)] if isinstance(target, list) else target[key]
        if value is None:
            del target[last]
        else:
            target[last] = value
    return change


def _rule(**fields: Any) -> Callable[[dict[str, Any]], None]:
    def change(doc: dict[str, Any]) -> None:
        doc["rules"][0].update(fields)
    return change


@pytest.mark.parametrize(
    "change, match",
    [
        (_set("surprise", 1), r"custom\.yaml: unknown keys \['surprise'\]"),
        (_set("name", None), r"custom\.yaml: name: is required"),
        (_set("schema_version", 2), r"schema_version: unsupported schema_version"),
        (_set("name", "My Profile"), r"name: must be lowercase"),
        (_set("source_system", ""), r"source_system: must be a non-empty string"),
        (_set("subsystem", "GPU 0"), r"subsystem: must be lowercase letters"),
        (_set("timestamp", "iso"), r"timestamp: must be a mapping"),
        (_set("timestamp.zone", "UTC"), r"timestamp: unknown keys \['zone'\]"),
        (_set("timestamp.group", None), r"timestamp\.group: must be a non-empty string"),
        (_set("timestamp.format", "%Y-%m-%d %H:%M:%S %Z"), r"timestamp\.format: %Z is not supported"),
        (_set("timestamp.format", "%Y-%m-%d %Q"), r"timestamp\.format: invalid strptime format"),
        (_set("timestamp.format", "%H:%M:%S %"), r"timestamp\.format: ends with a lone '%'"),
        (_set("timestamp.year", 2026), r"timestamp\.year: must be omitted: the format already has a year"),
        (_set("timestamp.utc_offset", "UTC"), r"timestamp\.utc_offset: must be a fixed offset"),
        (_set("timestamp.utc_offset", "+24:00"), r"timestamp\.utc_offset: must be a fixed offset"),
        (_set("timestamp.format", "%Y-%m-%dT%H:%M:%S%z"), r"timestamp\.utc_offset: must be omitted"),
        (_set("clock", None), r"clock: is required"),
        (_set("clock", {}), r"clock: must be a non-empty mapping"),
        (_set("clock", {"synced": dt.date(2026, 1, 1)}), r"clock: must hold only strings"),
        (_set("skip", ["("]), r"skip\[0\]: invalid regex"),
        (_set("unmatched", "drop"), r"unmatched: must be one of \['diagnostic', 'ignore'\]"),
        (_set("derived_correlation", "ngap_ue"), r"derived_correlation: must be a list"),
        (_set("derived_correlation", ["NGAP-UE"]), r"derived_correlation\[0\]: correlation id key 'NGAP-UE'"),
        (_set("derived_correlation", ["ngap_ue", "ngap_ue"]),
         r"derived_correlation: must not repeat a correlation id"),
        (_set("rules", []), r"rules: must list at least one rule"),
        (_rule(when="always"), r"rules\[0\]: unknown keys \['when'\]"),
        (_rule(name="Hello"), r"rules\[0\]\.name: must be lowercase"),
        (_rule(match="(?P<ts>"), r"rules\[0\]\.match: invalid regex"),
        (_rule(match=r"^(?P<time>\S+) hello id=(?P<id>\d+) n=(?P<n>\d+)$"),
         r"rules\[0\]\.match: has no named group 'ts'"),
        (_rule(event_type="App Hello"), r"rules\[0\]\.event_type: event_type 'App Hello' must be dotted lowercase"),
        (_rule(subsystem="GPU 0"), r"rules\[0\]\.subsystem: must be lowercase letters"),
        (_rule(severity="loud"), r"rules\[0\]\.severity: must be one of"),
        (_rule(attributes={"app.n": "nope"}), r"rules\[0\]\.attributes\.app\.n\.group: names group 'nope'"),
        (_rule(attributes={"app.n": {"group": "n", "type": "bool"}}),
         r"rules\[0\]\.attributes\.app\.n\.type: must be one of \['str', 'int', 'hex', 'float'\]"),
        (_rule(attributes={"app.n": {"group": "n", "unit": "ms"}}), r"rules\[0\]\.attributes\.app\.n: unknown keys"),
        (_rule(attributes={"count": "n"}), r"rules\[0\]\.attributes\.count: attribute key 'count' must be namespaced"),
        (_rule(attributes={"log.source": "n"}), r"rules\[0\]\.attributes\.log\.source: 'log\.source' is reserved"),
        (_rule(attributes={"log.lines": "n"}), r"attributes\.log\.lines: 'log\.lines' is reserved"),
        (_rule(attributes={"log.continuation": "n"}), r"attributes\.log\.continuation: 'log\.continuation' is reserved"),
        (lambda doc: doc.update(continuation="(unclosed"), r"continuation: invalid regex"),
        (lambda doc: doc.update(continuation=5), r"continuation: must be a non-empty string"),
        (_rule(correlation={"Item": "id"}), r"rules\[0\]\.correlation\.Item: correlation id key 'Item'"),
        (_rule(correlation={"item": {"group": "id", "type": "float"}}),
         r"rules\[0\]\.correlation\.item\.type: must be one of \['str', 'int', 'hex'\]"),
        (_rule(correlation={"item": "missing"}), r"rules\[0\]\.correlation\.item\.group: names group 'missing'"),
        (lambda doc: doc["rules"].append(dict(doc["rules"][0])), r"rules\[1\]\.name: duplicate rule name 'hello'"),
    ],
)
def test_invalid_profiles_name_the_offending_field(tmp_path, change, match):
    doc = _profile_doc()
    change(doc)
    _write_profile(tmp_path, doc)
    (tmp_path / "app.log").write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        TextLogAdapter().faults_for({"sources": [{"input": "app.log", "profile": "custom.yaml"}]}, tmp_path)


def test_year_less_profile_needs_a_year_somewhere(tmp_path):
    doc = _profile_doc()
    doc["timestamp"]["format"] = "%b %d %H:%M:%S"
    _write_profile(tmp_path, doc)
    (tmp_path / "app.log").write_text("", encoding="utf-8")
    source = {"input": "app.log", "profile": "custom.yaml"}
    with pytest.raises(ConfigError, match=r"parameters\.sources\[0\]\.year: is required"):
        TextLogAdapter().faults_for({"sources": [source]}, tmp_path)
    TextLogAdapter().faults_for({"sources": [{**source, "year": 2026}]}, tmp_path)
    doc["timestamp"]["year"] = 1800
    _write_profile(tmp_path, doc)
    with pytest.raises(ConfigError, match=r"timestamp\.year: must be a year between 1970 and 9999"):
        TextLogAdapter().faults_for({"sources": [source]}, tmp_path)


# -- source parameters -------------------------------------------------------------------


def _client(**extra: Any) -> dict[str, Any]:
    return {"input": "a.log", "profile": "synthetic_client", **extra}


def _server(**extra: Any) -> dict[str, Any]:
    return {"input": "b.log", "profile": "synthetic_server", "utc_offset": "+01:00", "year": 2026, **extra}


@pytest.mark.parametrize(
    "parameters, match",
    [
        ({}, r"parameters\.sources: must be a non-empty list"),
        ({"sources": []}, r"parameters\.sources: must be a non-empty list"),
        ({"sources": [_client()], "profiles": []}, r"parameters: unknown parameters \['profiles'\]"),
        ({"sources": ["a.log"]}, r"parameters\.sources\[0\]: must be a mapping"),
        ({"sources": [_client(offset=1)]}, r"parameters\.sources\[0\]: unknown keys \['offset'\]"),
        ({"sources": [{"profile": "synthetic_client"}]}, r"parameters\.sources\[0\]\.input: must be a non-empty"),
        ({"sources": [_client(profile=3)]}, r"parameters\.sources\[0\]\.profile: must be a non-empty"),
        ({"sources": [_client(offset_ms="250")]}, r"parameters\.sources\[0\]\.offset_ms: must be a number"),
        ({"sources": [_client(offset_ms=True)]}, r"parameters\.sources\[0\]\.offset_ms: must be a number"),
        ({"sources": [_client(offset_ms=1e-7)]}, r"parameters\.sources\[0\]\.offset_ms: .*whole number"),
        ({"sources": [_client(utc_offset="+1")]}, r"parameters\.sources\[0\]\.utc_offset: must be a fixed offset"),
        ({"sources": [_server(year="2026")]}, r"parameters\.sources\[0\]\.year: must be a year"),
        ({"sources": [_client(), _client()]}, r"parameters\.sources\[1\]\.input: input 'a\.log' already has a source"),
        ({"sources": [_client(profile="nope")]}, r"parameters\.sources\[0\]\.profile: unknown profile 'nope'"),
        ({"sources": [_client(input="missing.log")]}, r"parameters\.sources\[0\]\.input: file not found"),
        ({"sources": [_client(input="x/app.log"), _client(input="y/app.log")]},
         r"parameters\.sources\[1\]\.input: file name 'app\.log' is also used"),
        ({"sources": [_client(), _client(input="./a.log")]}, r"parameters\.sources\[1\]\.input: same file as"),
        ({"sources": [_server(year=None)]}, r"parameters\.sources\[0\]\.year: is required"),
        ({"sources": [_server(utc_offset=None)]}, r"parameters\.sources\[0\]\.utc_offset: is required"),
        ({"sources": [_client(year=2026)]},
         r"parameters\.sources\[0\]\.year: profile 'synthetic_client' reads the year from the timestamp"),
        ({"sources": [_client()], "subsystems": "db"}, r"parameters\.subsystems: must be a list"),
        ({"sources": [_client()], "subsystems": ["DB"]}, r"parameters\.subsystems\[0\]: must be lowercase"),
        ({"sources": [_client()], "joins": "ngap_ue"}, r"parameters\.joins: must be a list"),
        ({"sources": [_client()], "joins": [{}]}, r"parameters\.joins\[0\]: missing required keys"),
        ({"sources": [_client()], "joins": [{"name": "NGAP-UE", "keys": ["a", "b"],
                                               "fallback_window_ms": 1}]},
         r"parameters\.joins\[0\]\.name: must be a lowercase snake_case"),
        ({"sources": [_client()], "joins": [{"name": "ngap_ue", "keys": ["a", "a"],
                                               "fallback_window_ms": 1}]},
         r"parameters\.joins\[0\]\.keys: must be two distinct"),
        ({"sources": [_client()], "joins": [{"name": "ngap_ue", "keys": ["a", "b"],
                                               "fallback_window_ms": 0}]},
         r"parameters\.joins\[0\]\.fallback_window_ms: must be a positive"),
    ],
)
def test_invalid_sources_name_the_offending_field(tmp_path, parameters, match):
    for name in ("a.log", "b.log", "x/app.log", "y/app.log"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    for source in parameters.get("sources", []):
        if isinstance(source, dict):
            for key in [k for k, v in source.items() if v is None]:
                del source[key]
    adapter = TextLogAdapter()
    with pytest.raises(ConfigError, match=match):
        adapter.validate_parameters(parameters)
        adapter.faults_for(parameters, tmp_path)


def test_plan_rejects_bad_sources_before_any_bundle_exists(tmp_path):
    doc = yaml.safe_load((EXPERIMENTS / "baseline.yaml").read_text(encoding="utf-8"))
    doc["parameters"]["sources"][1]["profile"] = "synthetic_sever"
    config = parse_experiment(doc, base_dir=EXPERIMENTS, source="test")
    with pytest.raises(ConfigError, match=r"parameters\.sources\[1\]\.profile: unknown profile 'synthetic_sever'"):
        ExperimentRunner(tmp_path / "runs").run(config)
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    "inputs, sources, message",
    [
        (["logs/client.log", "logs/server.log"], [0], r"input 'server\.log' has no entry in parameters\.sources"),
        (["logs/client.log"], [0, 1], r"parameters\.sources\[1\]\.input: 'logs/server\.log' is not listed in inputs"),
    ],
)
def test_every_input_needs_exactly_one_source(tmp_path, inputs, sources, message):
    doc = yaml.safe_load((EXPERIMENTS / "baseline.yaml").read_text(encoding="utf-8"))
    doc["inputs"] = inputs
    doc["parameters"]["sources"] = [doc["parameters"]["sources"][i] for i in sources]
    result = ExperimentRunner(tmp_path).run(parse_experiment(doc, base_dir=EXPERIMENTS, source="test"))
    assert result.verdict is Verdict.ERROR
    [error] = result.manifest["errors"]
    assert error["stage"] == "collect"
    assert re.search(message, error["message"])


# -- timestamps --------------------------------------------------------------------------


def test_timestamps_apply_the_utc_offset_exactly():
    iso = TimestampParser("%Y-%m-%d %H:%M:%S.%f", "+02:00", None)
    assert iso.parse("2026-11-17 11:00:00.250") == _ns(2026, 11, 17, 9, 0, 0, us=250_000)
    assert iso.parse("2026-11-17 11:00:00.000001") - iso.parse("2026-11-17 11:00:00.0") == 1_000
    west = TimestampParser("%Y-%m-%d %H:%M:%S", "-05:30", None)
    assert west.parse("2026-11-17 03:30:00") == _ns(2026, 11, 17, 9, 0, 0)
    zoned = TimestampParser("%Y-%m-%dT%H:%M:%S.%f%z", None, None)
    assert zoned.parse("2026-11-17T10:00:00.5+01:00") == _ns(2026, 11, 17, 9, 0, 0, us=500_000)
    assert zoned.parse("2026-11-17T09:00:00.5Z") == _ns(2026, 11, 17, 9, 0, 0, us=500_000)


def test_year_less_timestamps_use_the_configured_year():
    syslog = TimestampParser("%b %d %H:%M:%S.%f", "+00:00", 2024)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # Python 3.13+ warns about year-less strptime formats
        assert syslog.parse("Feb 29 12:00:00.5") == _ns(2024, 2, 29, 12, 0, 0, us=500_000)
        assert syslog.parse("Nov  7 08:00:00.0") == _ns(2024, 11, 7, 8, 0, 0)


def test_bad_or_pre_epoch_timestamps_raise_value_error():
    parser = TimestampParser("%Y-%m-%d %H:%M:%S", "+00:00", None)
    with pytest.raises(ValueError):
        parser.parse("2026-13-45 00:00:00")
    with pytest.raises(ValueError, match="before 1970"):
        parser.parse("1969-12-31 23:59:59")


def test_offset_ms_and_source_overrides_shift_timestamps(tmp_path):
    doc = _profile_doc()
    _write_profile(tmp_path, doc)
    line = "2026-11-17 09:00:00.000 hello id=1 n=5\n"
    result = _normalize(tmp_path / "run", [
        {"input": "a.log", "profile": str(tmp_path / "custom.yaml"), "offset_ms": 250.5},
        {"input": "b.log", "profile": str(tmp_path / "custom.yaml"), "utc_offset": "+01:00", "offset_ms": -1000},
    ], {"a.log": line, "b.log": line})
    by_id = {e.event_id: e for e in result.events}
    assert by_id["a.log:1"].timestamp_ns == _ns(2026, 11, 17, 9, 0, 0) - 250_500_000
    assert by_id["b.log:1"].timestamp_ns == _ns(2026, 11, 17, 8, 0, 0) + 1_000_000_000
    assert by_id["b.log:1"].confidence_metadata == {
        "timestamp_source": "log_text", "utc_offset": "+01:00", "offset_ms": -1000, "clock": {"source": "test clock"}}


# -- line matching -----------------------------------------------------------------------


def test_first_matching_rule_wins(tmp_path):
    doc = _profile_doc()
    special = dict(doc["rules"][0], name="hello_zero", event_type="app.hello_zero", severity="warning",
                   match=r"^(?P<ts>\S+ \S+) hello id=(?P<id>\S+) n=(?P<n>0)$", attributes={})
    doc["rules"].insert(0, special)
    _write_profile(tmp_path, doc)
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}], {
        "a.log": "2026-11-17 09:00:00.0 hello id=1 n=0\n2026-11-17 09:00:01.0 hello id=2 n=7\n"})
    assert [(e.event_type, str(e.severity)) for e in result.events] == [
        ("app.hello_zero", "warning"), ("app.hello", "info")]
    assert result.diagnostics == []


def test_values_are_typed_and_optional_groups_are_omitted(tmp_path):
    doc = _profile_doc()
    doc["rules"][0]["correlation"] = {"item": {"group": "id", "type": "hex"}}
    _write_profile(tmp_path, doc)
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}], {
        "a.log": "2026-11-17 09:00:00.0 hello id=0x1F n=-3 tag=x\n2026-11-17 09:00:01.0 hello id=1f n=4\n"})
    first, second = result.events
    assert first.attributes == {"app.n": -3, "app.tag": "x", "log.source": "custom"}
    assert first.correlation_ids == {"item": "31"} == second.correlation_ids  # hex ids join across spellings
    assert "app.tag" not in second.attributes


def test_conversion_failures_become_diagnostics(tmp_path):
    doc = _profile_doc()
    doc["rules"][0]["correlation"] = {"item": {"group": "id", "type": "int"}}
    _write_profile(tmp_path, doc)
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}], {
        "a.log": "\n".join([
            "2026-11-17 09:00:00.0 hello id=1 n=five",
            "2026-11-17 09:00:01.0 hello id=one n=5",
            "2026-13-45 09:00:02.0 hello id=3 n=5",
            "2026-11-17 09:00:03.0 hello id=4 n=5",
        ]) + "\n"})
    assert [e.event_id for e in result.events] == ["a.log:4"]
    assert [(d.artifact, d.line) for d in result.diagnostics] == [("a.log", 1), ("a.log", 2), ("a.log", 3)]
    assert "attribute 'app.n' = 'five' is not int" in result.diagnostics[0].message
    assert "correlation id 'item' = 'one' is not int" in result.diagnostics[1].message
    assert "timestamp '2026-13-45 09:00:02.0'" in result.diagnostics[2].message


@pytest.mark.parametrize("unmatched, diagnostics", [("diagnostic", 2), ("ignore", 1)])
def test_unmatched_lines_are_diagnostics_unless_ignored(tmp_path, unmatched, diagnostics):
    doc = _profile_doc()
    doc["unmatched"] = unmatched
    doc["skip"] = [r"^#"]
    _write_profile(tmp_path, doc)
    content = (b"\xef\xbb\xbf2026-11-17 09:00:00.0 hello id=1 n=1\n"   # UTF-8 byte order mark on line 1
               b"# a comment\n\n"
               b"something else entirely\n"
               b"2026-11-17 09:00:01.0 hello id=\xff n=2\n"           # not UTF-8: always a diagnostic
               b"2026-11-17 09:00:02.0 hello id=3 n=3\r\n")
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}],
                        {"a.log": content})
    assert [e.event_id for e in result.events] == ["a.log:1", "a.log:6"]
    assert len(result.diagnostics) == diagnostics
    assert "not valid UTF-8" in result.diagnostics[-1].message and result.diagnostics[-1].line == 5
    [stats] = result.stats["sources"]
    assert (stats["lines"], stats["blank"], stats["skipped"], stats["unmatched"]) == (6, 1, 1, 1)


# -- multi-line records -------------------------------------------------------------------


def _multiline(tmp_path, content, **profile):
    doc = {**_profile_doc(), "continuation": r"^\s", **profile}
    _write_profile(tmp_path, doc)
    return _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}],
                      {"a.log": content})


def test_continuation_lines_fold_into_the_previous_record(tmp_path):
    result = _multiline(tmp_path, "\n".join([
        "2026-11-17 09:00:00.0 hello id=1 n=1",
        "    at frame one",
        "    at frame two",
        "2026-11-17 09:00:01.0 hello id=2 n=2",
        "2026-11-17 09:00:02.0 hello id=3 n=3\r",
        "  tail\r",
    ]) + "\n")
    assert result.diagnostics == []
    first, second, third = result.events
    assert (first.event_id, first.raw_artifact_ref.endswith("#L1")) == ("a.log:1", True)
    assert first.attributes["log.lines"] == 3
    assert first.attributes["log.continuation"] == "    at frame one\n    at frame two"
    assert first.attributes["app.n"] == 1  # the rule still reads the first line only
    assert "log.lines" not in second.attributes and "log.continuation" not in second.attributes
    assert (third.event_id, third.attributes["log.lines"], third.attributes["log.continuation"]) == ("a.log:5", 2, "  tail")
    [stats] = result.stats["sources"]
    assert (stats["lines"], stats["continuation"], stats["events"], stats["unmatched"]) == (6, 3, 3, 0)


def test_profile_without_continuation_is_unchanged(tmp_path):
    _write_profile(tmp_path, _profile_doc())
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}], {
        "a.log": "2026-11-17 09:00:00.0 hello id=1 n=1\n    at frame one\n"})
    assert len(result.events) == 1 and "log.lines" not in result.events[0].attributes
    assert [d.line for d in result.diagnostics] == [2]  # an indented line is just unmatched
    assert result.stats["sources"][0]["continuation"] == 0


@pytest.mark.parametrize("unmatched, diagnostics", [("diagnostic", 1), ("ignore", 0)])
def test_continuation_without_a_record_is_unmatched(tmp_path, unmatched, diagnostics):
    result = _multiline(tmp_path, "  orphan\n2026-11-17 09:00:00.0 hello id=1 n=1\n", unmatched=unmatched)
    assert [e.event_id for e in result.events] == ["a.log:2"]
    assert "log.lines" not in result.events[0].attributes
    assert len(result.diagnostics) == diagnostics
    if diagnostics:
        assert result.diagnostics[0].line == 1 and "no record before it" in result.diagnostics[0].message
    assert result.stats["sources"][0]["unmatched"] == 1


def test_blank_and_skipped_lines_end_a_record(tmp_path):
    result = _multiline(tmp_path, "2026-11-17 09:00:00.0 hello id=1 n=1\n  a\n\n  b\n"
                        "2026-11-17 09:00:01.0 hello id=2 n=2\n# c\n  d\n", skip=[r"^#"])
    assert [(e.attributes.get("log.lines")) for e in result.events] == [2, None]
    assert [d.line for d in result.diagnostics] == [4, 7]  # both stranded lines are orphans


def test_continuation_of_a_failed_record_is_dropped_with_it(tmp_path):
    result = _multiline(tmp_path, "2026-11-17 09:00:00.0 hello id=1 n=five\n  detail\n"
                        "2026-11-17 09:00:01.0 hello id=2 n=2\n")
    assert [e.event_id for e in result.events] == ["a.log:3"]
    assert [d.line for d in result.diagnostics] == [1]  # the detail line adds no second diagnostic
    assert result.stats["sources"][0]["continuation"] == 1


def test_invalid_utf8_continuation_ends_the_record(tmp_path):
    result = _multiline(tmp_path, b"2026-11-17 09:00:00.0 hello id=1 n=1\n  a\n \xff\n  b\n")
    [event] = result.events
    assert event.attributes["log.lines"] == 2
    assert [d.line for d in result.diagnostics] == [3, 4]  # bad UTF-8, then an orphan


def test_continuation_attributes_are_in_the_event_catalog(tmp_path, monkeypatch):
    from crosslayer.integrations.textlog import adapter as adapter_module

    plain = {a for spec in TextLogAdapter().event_catalog() for a in spec.attributes}
    assert "log.lines" not in plain  # no built-in profile folds lines
    _write_profile(tmp_path, {**_profile_doc(), "continuation": r"^\s"})
    monkeypatch.setattr(adapter_module, "_builtins", lambda: [load_profile(str(tmp_path / "custom.yaml"))])
    [spec] = TextLogAdapter().event_catalog()
    assert {"log.lines", "log.continuation", "log.source"} <= set(spec.attributes)


# -- the synthetic two-source example ----------------------------------------------------


def test_two_source_fixture_normalizes_with_zero_diagnostics(runs):
    result = runs["baseline"]
    assert result.manifest["events"]["parse_diagnostics"] == 0
    assert result.manifest["events"]["count"] == 24
    events = read_events_jsonl(result.bundle_dir / "normalized_events.jsonl")
    assert {e.source_system for e in events} == {"synthetic-client", "synthetic-server"}
    assert check_events_against_catalog(events, TextLogAdapter().event_catalog()) == []


def test_every_event_links_to_its_raw_line(runs):
    for result in runs.values():
        events = read_events_jsonl(result.bundle_dir / "normalized_events.jsonl")
        assert events
        for event in events:
            name, _, line = event.event_id.rpartition(":")
            assert event.raw_artifact_ref == f"raw_artifacts/{name}#L{line}"
            raw = (result.bundle_dir / "raw_artifacts" / name).read_text(encoding="utf-8").splitlines()[int(line) - 1]
            profile = load_profile(event.attributes["log.source"])
            assert name.startswith(profile.name.removeprefix("synthetic_"))
            parsed = profile.match(raw)
            assert parsed is not None and not isinstance(parsed, str)
            assert parsed.rule.event_type == event.event_type


def test_events_from_both_sources_are_ordered_on_one_clock(runs):
    events = read_events_jsonl(runs["baseline"].bundle_dir / "normalized_events.jsonl")
    assert [e.timestamp_ns for e in events] == sorted(e.timestamp_ns for e in events)
    flow = [(e.subsystem, e.event_type) for e in events if e.correlation_ids.get("request") == "1001"]
    assert flow == [("client", "request.sent"), ("server", "request.received"),
                    ("server", "response.sent"), ("client", "response.received")]
    by_id = {e.event_id: e for e in events}
    # server.log line 5 reads "Nov 17 10:00:00.370" local (UTC+01:00) on a clock 250 ms ahead
    assert by_id["server.log:5"].timestamp_ns == _ns(2026, 11, 17, 9, 0, 0, us=120_000)
    assert by_id["server.log:5"].confidence_metadata["assumed_year"] == 2026
    assert events[0].event_id == "server.log:3"  # the server started before the client session


def test_baseline_passes_and_slow_reply_fails_its_target_contract(runs):
    baseline = runs["baseline"]
    assert baseline.verdict is Verdict.PASS
    assert {r.contract.id: r.verdict for r in baseline.results} == dict.fromkeys(CONTRACTS, Verdict.PASS)

    slow = runs["slow_reply"]
    assert slow.verdict is Verdict.FAIL
    assert {r.contract.id for r in slow.results if r.verdict is Verdict.FAIL} == {"demo.request_answered"}
    [answered] = [r for r in slow.results if r.contract.id == "demo.request_answered"]
    [finding] = answered.findings
    refs = [ref.raw_artifact_ref for ref in finding.evidence]
    assert "raw_artifacts/client_slow_reply.log#L8" in refs
    for ref in refs:
        path, _, line = ref.partition("#L")
        assert "1003" in (slow.bundle_dir / path).read_text(encoding="utf-8").splitlines()[int(line) - 1]


def test_without_the_clock_offset_the_cross_source_contracts_fail(tmp_path):
    doc = yaml.safe_load((EXPERIMENTS / "baseline.yaml").read_text(encoding="utf-8"))
    del doc["parameters"]["sources"][1]["offset_ms"]
    result = ExperimentRunner(tmp_path).run(parse_experiment(doc, base_dir=EXPERIMENTS, source="test"))
    by_id = {r.contract.id: r for r in result.results}
    assert by_id["demo.request_answered"].verdict is Verdict.FAIL
    assert by_id["demo.request_answered"].stats["violations"] == 5
    assert by_id["demo.request_flow"].verdict is Verdict.FAIL
    assert by_id["demo.server_status_ok"].verdict is Verdict.PASS


def test_a_team_profile_brings_its_own_subsystems_and_events(tmp_path):
    from crosslayer.core.orchestrator.lint import lint_experiment

    doc = {**_profile_doc(), "subsystem": "checkout"}
    _write_profile(tmp_path, doc)
    (tmp_path / "a.log").write_text("2026-11-17 09:00:00.0 hello id=1 n=2\n", encoding="utf-8")

    def experiment(event_type: str = "app.hello", **parameters: Any) -> Any:
        return parse_experiment({
            "schema_version": 1, "name": "own-profile", "adapter": "textlog", "seed": 1, "inputs": ["a.log"],
            "parameters": {"sources": [{"input": "a.log", "profile": "custom.yaml"}], **parameters},
            "contracts": [{"id": "own.hello", "title": "Checkout says hello", "owner": "shop",
                           "source": "checkout", "destination": "database", "rule": {"kind": "count", "select": {"event_type": event_type}, "min": 1}}],
        }, base_dir=tmp_path, source="test")

    with pytest.raises(ConfigError, match=r"references subsystems \['database'\]"):  # no log speaks for it
        ExperimentRunner(tmp_path / "runs").run(experiment())
    good = experiment(subsystems=["database"])
    assert ExperimentRunner(tmp_path / "runs").run(good).verdict is Verdict.PASS
    assert lint_experiment(good) == []
    assert [f.code for f in lint_experiment(experiment("app.helo", subsystems=["database"]))] == ["CL010"]


def test_replay_reproduces_the_bundle(runs, tmp_path):
    original = runs["baseline"]
    replay = ExperimentRunner(tmp_path).run(load_experiment(original.bundle_dir / "configuration.yaml"))
    assert replay.manifest["config_hash"] == original.manifest["config_hash"]
    assert replay.manifest["events"]["fingerprint"] == original.manifest["events"]["fingerprint"]


def test_example_experiments_have_no_lint_errors_or_warnings():
    from crosslayer.core.contracts.lint import LintLevel
    from crosslayer.core.orchestrator.lint import lint_experiment

    for name in ("baseline", "slow_reply"):
        findings = lint_experiment(load_experiment(EXPERIMENTS / f"{name}.yaml"))
        assert [f for f in findings if f.level is not LintLevel.INFO] == [], name


def test_contract_tests_pass_with_full_coverage():
    from crosslayer.core.contracts.testing import run_contract_tests

    report = run_contract_tests(EXPERIMENTS / "contract_tests.yaml")
    assert report.passed, [r.problems for r in report.results if not r.passed]
    assert report.uncovered() == []


# -- compressed inputs ---------------------------------------------------------------------

_GZ_LINE = "2026-11-17 09:00:00.0 hello id=1 n=2\n2026-11-17 09:00:01.0 hello id=2 n=3\n"


def _gz_params(tmp_path: Path) -> list[dict[str, Any]]:
    _write_profile(tmp_path, _profile_doc())
    return [{"input": "a.log.gz", "profile": str(tmp_path / "custom.yaml")}]


def test_gz_input_is_decompressed_under_its_uncompressed_name(tmp_path):
    sources = _gz_params(tmp_path)
    compressed = gzip.compress(_GZ_LINE.encode(), mtime=0)
    result = _normalize(tmp_path / "run", sources, {"a.log.gz": compressed})
    assert [e.event_id for e in result.events] == ["a.log:1", "a.log:2"]
    assert all(e.raw_artifact_ref.startswith("raw_artifacts/a.log#L") for e in result.events)
    assert (tmp_path / "run" / "raw" / "a.log").read_text() == _GZ_LINE
    stats = result.stats["sources"][0]
    assert stats["artifact"] == "a.log"
    assert stats["input_sha256"] == hashlib.sha256(compressed).hexdigest()
    assert stats["artifact_sha256"] == hashlib.sha256(_GZ_LINE.encode()).hexdigest()


def test_plain_input_records_equal_hashes(tmp_path):
    _write_profile(tmp_path, _profile_doc())
    result = _normalize(tmp_path / "run", [{"input": "a.log", "profile": str(tmp_path / "custom.yaml")}],
                        {"a.log": _GZ_LINE})
    stats = result.stats["sources"][0]
    assert stats["input_sha256"] == stats["artifact_sha256"]


@pytest.mark.parametrize("content", [b"not gzip at all", gzip.compress(_GZ_LINE.encode())[:-12]],
                         ids=["not-gzip", "truncated"])
def test_bad_gz_input_names_the_field(tmp_path, content):
    sources = _gz_params(tmp_path)
    with pytest.raises(ConfigError, match=r"parameters\.sources\[0\]\.input: cannot decompress"):
        _normalize(tmp_path / "run", sources, {"a.log.gz": content})


def test_gz_and_plain_input_with_same_artifact_name_conflict(tmp_path):
    _write_profile(tmp_path, _profile_doc())
    profile = str(tmp_path / "custom.yaml")
    with pytest.raises(ConfigError, match="file name 'a.log' is also used by"):
        _normalize(tmp_path / "run", [{"input": "a.log", "profile": profile},
                                      {"input": "x/a.log.gz", "profile": profile}],
                   {"a.log": _GZ_LINE, "x/a.log.gz": gzip.compress(_GZ_LINE.encode())})


def test_gz_input_needs_a_name_besides_the_suffix(tmp_path):
    with pytest.raises(ConfigError, match=r"sources\[0\]\.input: '\.gz' has no file name"):
        TextLogAdapter().validate_parameters({"sources": [{"input": ".gz", "profile": "synthetic_client"}]})


# -- read line by line, for crosslayer monitor --------------------------------


def _live(tmp_path: Path, lines: list[str], **profile: Any):
    """Each item with the number of lines read when it came out."""
    _write_profile(tmp_path, {**_profile_doc(), **profile})
    read = [0]

    def source():
        for read[0], line in enumerate(lines, start=1):
            yield line.encode()

    items = TextLogAdapter().normalize_lines(source(), "logs/a.log", {"profile": "custom.yaml"}, tmp_path)
    return [(read[0], item) for item in items]


def test_a_live_event_does_not_wait_for_the_next_line(tmp_path):
    lines = ["2026-01-02 03:04:05.000001 hello id=1 n=1\n", "noise\n", "2026-01-02 03:04:05.000002 hello id=2 n=2"]
    (at1, first), (at2, noise), (at3, last) = _live(tmp_path, lines)
    assert (at1, at2, at3) == (1, 2, 3)
    assert (first.event_id, first.raw_artifact_ref) == ("a.log:1", "logs/a.log#L1")
    assert "matches" in noise.message and last.attributes["app.n"] == 2


def test_a_live_record_with_continuation_lines_ends_with_the_next_record(tmp_path):
    lines = ["2026-01-02 03:04:05.000001 hello id=1 n=1\n", "  more\n", "2026-01-02 03:04:05.000002 hello id=2 n=2\n"]
    (at1, first), (_, second) = _live(tmp_path, lines, continuation=r"^\s")
    assert at1 == 3 and first.attributes["log.lines"] == 2 and second.event_id == "a.log:3"


@pytest.mark.parametrize("name, parameters, message", [
    ("a.log", {}, "profile"),
    ("a.log", {"profile": "ocudu_gnb"}, "parameters.utc_offset: is required"),
    ("a.log", {"profile": "ocudu_gnb", "utc_offset": 600}, "utc_offset"),
    ("a.log.gz", {"profile": "synthetic_client"}, "decompress it first"),
])
def test_live_parameters_are_checked_before_the_first_line(tmp_path, name, parameters, message):
    with pytest.raises(ConfigError, match=message):
        TextLogAdapter().normalize_lines(iter(()), name, parameters, tmp_path)
