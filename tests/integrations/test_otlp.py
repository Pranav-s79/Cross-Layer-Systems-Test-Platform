"""OpenTelemetry in and out: telemetry the real Collector wrote, holes in it, and metrics sent to a receiver."""

from __future__ import annotations

import gzip
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.adapters.base import RunContext
from crosslayer.core.adapters.conformance import check_adapter_conformance
from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator.experiment import load_experiment
from crosslayer.core.orchestrator.runner import ExperimentRunner
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.otlp import OtlpAdapter
from crosslayer.integrations.otlp.adapter import parse_services

SHOP = Path(__file__).resolve().parents[2] / "experiments" / "otlp"
TRACE, SPAN = "5B8EFFF798038103D269B633813FC60C", "EEE19B7EC3C1B174"


def resource(service: str | None) -> dict:
    return {"attributes": [{"key": "service.name", "value": {"stringValue": service}}] if service else []}


def spans(*items: dict, service: str | None = "shop") -> dict:
    return {"resourceSpans": [{"resource": resource(service), "scopeSpans": [{"spans": list(items)}]}]}


def span(**changes) -> dict:
    return {"traceId": TRACE, "spanId": SPAN, "name": "work", "kind": 2, "startTimeUnixNano": "1000000000", "endTimeUnixNano": "1002500000", **changes}


def read(tmp_path: Path, *documents, services=("shop",), text: str | None = None):
    source = tmp_path / "t.jsonl"
    source.write_text(text if text is not None else "".join(json.dumps(d) + "\n" for d in documents), encoding="utf-8")
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    ctx = RunContext(run_id="R", seed=0, parameters={"services": list(services)}, faults=(), raw_dir=raw, work_dir=tmp_path,
                     base_dir=tmp_path, timeout_s=10, inputs=(source,))
    adapter = OtlpAdapter()
    return adapter.normalize(ctx, adapter.collect(ctx, None))


def test_adapter_conforms():
    assert check_adapter_conformance(OtlpAdapter()) == []


# -- a recorded shop ---------------------------------------------------------------------------


@pytest.mark.parametrize("name, failing", [("baseline", set()), ("slow_payment", {"shop.payment_fast"}),
                                           ("charged_twice", {"shop.charged_once"}), ("stock_not_reserved", {"shop.stock_reserved"})])
def test_contracts_judge_collector_output(tmp_path, name, failing):
    result = ExperimentRunner(tmp_path).run(load_experiment(SHOP / f"{name}.yaml"))
    assert {r.contract.id for r in result.results if r.verdict is Verdict.FAIL} == failing
    assert result.verdict is (Verdict.FAIL if failing else Verdict.PASS) and not result.manifest["errors"]


def test_a_capture_without_one_service_is_not_a_pass(tmp_path):
    shutil.copytree(SHOP, tmp_path / "shop")
    capture = tmp_path / "shop" / "telemetry" / "baseline.jsonl"
    doc = [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]
    for batch in doc:
        for kind in ("resourceSpans", "resourceLogs"):
            batch[kind] = [r for r in batch.get(kind, []) if '"payment"' not in json.dumps(r["resource"])]
    capture.write_text("\n".join(map(json.dumps, doc)), encoding="utf-8")
    result = ExperimentRunner(tmp_path / "out").run(load_experiment(tmp_path / "shop" / "baseline.yaml"))
    assert result.verdict is Verdict.INCONCLUSIVE


# -- what one record becomes -------------------------------------------------------------------


def test_a_span_becomes_a_start_and_an_end(tmp_path):
    found = read(tmp_path, spans(span(
        parentSpanId="EEE19B7EC3C1B173", status={"code": 2, "message": "declined"},
        events=[{"timeUnixNano": "1001000000", "name": "exception", "attributes": [{"key": "exception.type", "value": {"stringValue": "Declined"}}]}],
        attributes=[{"key": "http.response.status_code", "value": {"intValue": "402"}}, {"key": "Retries", "value": {"doubleValue": 1.5}},
                    {"key": "tags", "value": {"arrayValue": {"values": [{"stringValue": "a"}, {"boolValue": True}]}}}])))
    started, event, ended = found.events
    assert [e.event_type for e in found.events] == ["span.started", "span.event", "span.ended"]
    assert (started.timestamp_ns, ended.timestamp_ns, ended.subsystem) == (1_000_000_000, 1_002_500_000, "shop")
    assert ended.correlation_ids == {"trace": TRACE.lower(), "span": SPAN.lower(), "parent_span": "eee19b7ec3c1b173"}
    assert ended.attributes == {"http.response.status_code": 402, "attr.retries": 1.5, "attr.tags": ["a", True], "otel.name": "work",
                                "otel.kind": "server", "otel.duration_ms": 2.5, "otel.status": "error", "otel.status_message": "declined"}
    assert str(ended.severity) == "error" and event.attributes["exception.type"] == "Declined"
    assert started.raw_artifact_ref == "raw_artifacts/t.jsonl#L1"
    assert "name a parent that is not in the capture" in found.diagnostics[0].message


def test_logs_and_metrics(tmp_path):
    record = {"observedTimeUnixNano": "7", "severityNumber": 17, "severityText": "ERROR", "body": {"stringValue": "boom"}, "traceId": TRACE}
    points = [{"name": "depth", "unit": "1", "gauge": {"dataPoints": [{"timeUnixNano": "8", "asInt": "3"}, {"timeUnixNano": "9", "flags": 1}]}},
              {"name": "took", "histogram": {"dataPoints": [{"timeUnixNano": "9", "count": "4", "sum": 10, "max": 6}]}}]
    found = read(tmp_path, {"resourceLogs": [{"resource": resource("shop"), "scopeLogs": [{"logRecords": [record]}]}],
                            "resourceMetrics": [{"resource": resource("shop"), "scopeMetrics": [{"metrics": points}]}]})
    log, gauge, histogram = found.events
    assert (log.timestamp_ns, str(log.severity), log.attributes["otel.body"]) == (7, "error", "boom")
    assert log.confidence_metadata["timestamp_source"].startswith("collector")
    assert gauge.attributes == {"otel.name": "depth", "otel.unit": "1", "otel.value": 3}
    assert histogram.attributes == {"otel.name": "took", "otel.count": 4, "otel.sum": 10.0, "otel.mean": 2.5, "otel.max": 6.0}


def test_telemetry_with_holes_is_reported_not_guessed(tmp_path):
    good = spans(span())
    found = read(tmp_path, services=("shop", "db"), text="\n".join([
        json.dumps(good), json.dumps(good),                                                      # sent twice
        json.dumps(spans(span(spanId="0" * 16), span(spanId="A" * 16, endTimeUnixNano="5"),       # no id, ends before it starts
                         span(spanId="B" * 16, attributes=[{"key": "x.y", "value": {"doubleValue": "NaN"}}]))),
        json.dumps(spans(span(), service="other")), json.dumps(spans(span(), service=None)), "[]", "{}", json.dumps(good)[:50]]))
    text = "\n".join(d.message for d in found.diagnostics)
    for expected in ("spanId of 16", "ends before it starts", "attributes left out: x.y", "not an OTLP/JSON object", "no resourceSpans",
                     "not valid JSON, for example cut off", "'other' ignored", "no service.name", "no telemetry from 'db'"):
        assert expected in text, expected
    assert found.stats["repeated_spans"] == 1 and [e.event_type for e in found.events].count("span.ended") == 2


def test_a_document_may_span_lines_or_be_compressed(tmp_path):
    assert len(read(tmp_path, text=json.dumps(spans(span()), indent=2)).events) == 2
    packed = tmp_path / "packed.jsonl.gz"
    packed.write_bytes(gzip.compress(json.dumps(spans(span())).encode()))
    (tmp_path / "x").mkdir()
    ctx = RunContext(run_id="R", seed=0, parameters={"services": [{"name": "Shop Front", "offset_ms": 0.5}]}, faults=(), raw_dir=tmp_path / "x",
                     work_dir=tmp_path, base_dir=tmp_path, timeout_s=10, inputs=(packed,))
    assert [a.name for a in OtlpAdapter().collect(ctx, None)] == ["packed.jsonl"]


def test_a_service_clock_offset_is_removed(tmp_path):
    assert read(tmp_path, spans(span()), services=({"name": "shop", "offset_ms": 1},)).events[0].timestamp_ns == 999_000_000


@pytest.mark.parametrize("parameters, message", [
    ({}, "must list the services"), ({"services": ["a"], "x": 1}, "unknown parameters"), ({"services": [3]}, "must be a name"),
    ({"services": ["a.b", "a_b"]}, "already belongs"), ({"services": [{"name": "a", "offset_ms": "1"}]}, "number of milliseconds")])
def test_wrong_parameters(parameters, message):
    with pytest.raises(ConfigError, match=message):
        parse_services(parameters)


# -- metrics out ---------------------------------------------------------------------------------


@pytest.fixture
def receiver():
    """An OTLP receiver that keeps what it gets and answers with ``reply``."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            server.got.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            status, body = server.reply
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.got, server.reply = [], (200, b"{}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def bundle(tmp_path):
    return ExperimentRunner(tmp_path / "runs").run(load_experiment(SHOP / "slow_payment.yaml")).bundle_dir


def test_verdicts_and_kpis_are_sent(bundle, receiver, monkeypatch, capsys):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-api-key=a%20b")
    assert main(["metrics", str(bundle), "--otlp", f"http://127.0.0.1:{receiver.server_port}"]) == 0
    [(path, headers, body)] = receiver.got
    assert path == "/v1/metrics" and {k.lower(): v for k, v in headers.items()}["x-api-key"] == "a b"
    metrics = {m["name"]: m["gauge"]["dataPoints"] for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]}
    labels = [{a["key"]: a["value"]["stringValue"] for a in p["attributes"]} for p in metrics["crosslayer_contract_pass"]]
    assert {r["contract"]: p["asInt"] for r, p in zip(labels, metrics["crosslayer_contract_pass"])}["shop.payment_fast"] == "0"
    assert metrics["crosslayer_run_pass"][0]["asInt"] == "0" and int(metrics["crosslayer_run_pass"][0]["timeUnixNano"]) > 1.7e18
    kpis = {a["value"]["stringValue"] for p in metrics["crosslayer_contract_kpi"] for a in p["attributes"] if a["key"] == "kpi"}
    assert "max otel.value" in kpis and "max latency" in kpis


@pytest.mark.parametrize("reply, message", [
    ((200, b'{"partialSuccess": {"rejectedDataPoints": "2", "errorMessage": "too old"}}'), "rejected 2 of"), ((401, b"no"), "HTTP 401"),
    ((302, b""), "HTTP 302"), ((200, b"<html>"), "did not answer like")])
def test_a_refusal_is_an_error(bundle, receiver, capsys, reply, message):
    receiver.reply = reply
    assert main(["metrics", str(bundle), "--otlp", f"http://127.0.0.1:{receiver.server_port}"]) == 3
    assert message in capsys.readouterr().err


def test_wrong_addresses_and_headers(bundle, monkeypatch, capsys):
    assert main(["metrics", str(bundle), "--otlp", "localhost:4318"]) == 4
    assert main(["metrics", str(bundle), "--otlp", "http://127.0.0.1:9"]) == 3
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "nonsense")
    assert main(["metrics", str(bundle), "--otlp", "http://127.0.0.1:9"]) == 4
    assert "nonsense" not in capsys.readouterr().err.replace("name=value", "")
