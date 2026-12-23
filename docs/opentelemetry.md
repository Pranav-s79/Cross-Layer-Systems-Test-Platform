# OpenTelemetry

CrossLayer reads traces, logs and metrics that your services already send, and
sends its own verdicts and measurements back to the same place.

## Reading telemetry

The `otlp` adapter reads what the OpenTelemetry Collector's `file` exporter
writes (OTLP/JSON, one object per line, `.gz` allowed):

```yaml
# in the Collector's configuration
exporters:
  file: {path: /out/telemetry.jsonl}
```

```yaml
# the experiment
adapter: otlp
inputs: [telemetry.jsonl]
parameters:
  services: [checkout, {name: payment, offset_ms: 12}]
  subsystems: [bank]          # optional: parts that send nothing but that contracts name
contracts: [contracts.yaml]
```

Each listed service (its `service.name`) is a subsystem, in lowercase with `_`
for other characters. `offset_ms` is how far that service's clock is ahead.

| Event | From | Attributes |
|---|---|---|
| `span.started`, `span.ended` | a span | `otel.name`, `otel.kind`; at the end also `otel.duration_ms`, `otel.status`, `otel.status_message` |
| `span.event` | an event in a span, such as an exception | `otel.name` |
| `log.record` | a log record | `otel.body`, `otel.severity_text` |
| `metric.sample` | a gauge or sum | `otel.name`, `otel.unit`, `otel.value` |
| `metric.distribution` | a histogram or summary | `otel.name`, `otel.unit`, `otel.count`, `otel.sum`, `otel.mean`, `otel.min`, `otel.max` |

The record's own attributes keep their names: `http.response.status_code` stays,
`Retries` becomes `attr.retries`. Contracts can join events by the ids `trace`,
`span` and `parent_span`:

```yaml
- id: shop.stock_reserved
  title: Stock is reserved within 1 s of the payment
  source: checkout
  destination: inventory
  rule:
    kind: response
    trigger: {event_type: span.ended, subsystem: payment}
    response: {event_type: span.started, subsystem: inventory, where: 'e.attributes["otel.name"] == "reserve stock"'}
    correlate_by: trace
    within_ms: 1000
```

### Example

```sh
crosslayer suite experiments/otlp/suite.yaml --out runs
```

The orders are **synthetic**; they were sent to a real Collector (0.140.0), which
wrote the files. The clean capture passes all six contracts, and each fault fails
only its own:

| Capture | What is wrong | Fails |
|---|---|---|
| `slow_payment` | one card takes 900 ms | `shop.payment_fast` |
| `charged_twice` | a retry charges a card again | `shop.charged_once` |
| `stock_not_reserved` | one order never reserves stock | `shop.stock_reserved` |

[Fault localization](fault-localization.md) names the faulty service first for the
first two. For `stock_not_reserved` it puts `inventory` (0.48) before `checkout`
(0.40) and calls that ambiguous: when a call is missing, the trace does not show
whether the caller never asked or the callee never answered.

### Sampling

**A missing span looks like missing work.** If traces are sampled, or spans are
dropped under load, a `response` contract can fail although the system did its
job. Test with sampling off (`parentbased_always_on`). The adapter helps you
notice: the report lists spans whose parent is missing, listed services that sent
nothing, records of services you did not list, and lines that were cut off. Spans
that were sent twice count once.

## Sending results

```sh
crosslayer metrics runs/<bundle> --otlp http://localhost:4318      # one run
crosslayer metrics --index --otlp http://localhost:4318            # the newest run of every experiment
```

This posts the gauges listed under [metrics export](tooling.md#metrics-export) to
`/v1/metrics`, with the time each run finished. The names are the same as in the
Prometheus text, so a dashboard works with either. Credentials go in
`OTEL_EXPORTER_OTLP_HEADERS` (`name=value,...`), never in an argument. The exit
code is 3 if the receiver does not answer or refuses any point.

## Limits

- Only files, not a live OTLP receiver: let the Collector receive and write.
- Protobuf files (`format: proto`) are not read.
- Bucket counts of histograms are left out; the count, sum and extremes are kept.
- Spans arrive in the file when they end, so `crosslayer monitor --raw` does not read this format.
