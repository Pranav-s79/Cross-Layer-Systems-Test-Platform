# Streaming evaluation

`crosslayer monitor` evaluates contracts while the events arrive. It reports a
violation as soon as nothing can undo it, and holds only what the rules need,
not the trace. Finished runs use the same evaluator, so both give the same
result.

```sh
crosslayer monitor runs/<id>/normalized_events.jsonl --adapter sensor_pipeline
crosslayer monitor live.jsonl --contracts contracts.yaml --follow --fail-fast
my_system | crosslayer monitor - --contracts contracts.yaml --json
crosslayer monitor gnb.log --follow --raw --adapter textlog \
    --set profile=ocudu_gnb --set utc_offset=+00:00 --contracts rrc.yaml
```

## Options

| Option | Meaning |
|---|---|
| `SOURCE` | JSON lines in the format of `normalized_events.jsonl`, or `-` for standard input |
| `--contracts FILE` | Contracts to evaluate; repeatable |
| `--adapter NAME` | Also evaluate this adapter's default contracts |
| `--follow` | Wait for more when the file ends |
| `--fail-fast` | Stop as soon as a `fail_run` contract is FAIL |
| `--raw`, `--set KEY=VALUE` | `SOURCE` is a raw log that `--adapter` reads line by line, with these parameters |
| `--reorder-ms N` | Sort events that arrive up to N ms late; alerts come N ms of event time later |
| `--json` | JSON lines: `violation` and `error` objects, then one `verdict` object |

The input ends at the end of the file, when standard input closes, or on Ctrl+C
or SIGTERM. In every case the verdict table follows. A CI job can use
`timeout -s INT 60 crosslayer monitor ... --follow`.

| Exit code | Meaning |
|---|---|
| 0, 1, 2 | PASS, FAIL, INCONCLUSIVE, as for `crosslayer run` |
| 3 | A contract's check broke, or the input did after a good start |
| 4 | Wrong usage, or an input that does not start with an event |

Input that goes wrong is an error, never a verdict on what is left: a line that
does not parse, a step back in time, or a followed file that was truncated,
rotated or removed. The table then covers the events read before.

## When a violation is certain

| Rule | Reported at |
|---|---|
| `invariant`, `successive`, `transitions` | The event that breaks the rule |
| `response` with `within_ms` | The first event of any kind after the deadline |
| `count` with `max` | The event that exceeds it |
| `threshold` | The sample that breaks an upper bound on `max` or `count`, or a lower bound on `min` |
| `count` with `min`, `coverage`, `final` states, `response` without `within_ms`, other thresholds | The end of the input |

* Time is event time. If the system falls silent, no deadline passes. A
  periodic heartbeat event in the log solves that.
* A violation is held back until the contract's `precondition` was seen.
* While required `evidence` is missing, the violation is printed with a note.
  The contract is not FAIL yet, and `--fail-fast` goes on. At the end it is
  INCONCLUSIVE if the evidence never came.
* A response that comes after its deadline is not reported again. The final
  result shows how late it was.
* Each contract prints 50 violations at most. All are counted.

## What is kept in memory

| Rule | Keeps |
|---|---|
| `count`, `coverage`, `invariant` | Counters and evidence for the listed findings |
| `response` | Triggers that are still unanswered, until their deadline. Without `within_ms`, until the end. With `exclusive`, also one queue slot per missed trigger |
| `transitions` | The last state of every entity, about 460 bytes each. A finished entity stays, because a later event of it would be a violation |
| `successive` | The last event of every group, about 1.2 KB each |
| `threshold` on `max`, `min`, `count` | One sample and the evidence |
| `threshold` on `mean`, `sum` | Every value, about 50 bytes each |
| `threshold` on percentiles | Every value (exact percentiles need them), and evidence for the samples beyond the limit |

So memory is flat unless a rule groups by an id that never repeats (a packet, a
transaction), or aggregates values without bound.

Measured with `python benchmarks/bench_streaming.py` on Windows 11, 8 logical
cores, Python 3.11. Synthetic request and answer pairs, seven contracts, one per
rule kind, peak of Python allocations:

| Events | File | In memory | Streaming |
|---|---|---|---|
| 30,000 | 10 MB | 37 MB | 0.07 MB |
| 120,000 | 41 MB | 150 MB | 0.07 MB |

| Contract on its own | Growth per event, streaming |
|---|---|
| All seven above | 0 bytes |
| `transitions` grouped by transaction (2 events each) | 228 bytes |
| `successive` grouped by transaction | 631 bytes |
| `threshold` on `mean` | 25 bytes |
| `threshold` on `p99`, limit met / every sample over it | 46 / 261 bytes |

Holding the trace costs about 1.25 KB per event, so 10 million events need over
12 GB. One trace of 1,000,000 events (348 MB) as whole processes, same contracts:

| | Time | Peak memory of the process |
|---|---|---|
| Read into a list, then evaluated | 20.9 s | 1430 MB |
| `crosslayer monitor` | 25.4 s | 34 MB |

## Raw logs

`--raw` needs an adapter that implements
[`normalize_lines`](writing-an-adapter.md#3-normalize). `textlog` does. Its
parameters are those of one [source](log-analysis.md#experiment) without
`input`: `profile`, `utc_offset`, `year`, `offset_ms`. Values are YAML, so quote
an offset from `+10:00` up: `--set 'utc_offset="+10:00"'`.

* One log per monitor. Give it contracts that this log can answer; a contract
  over two logs would report the other half as missing. Joins are not applied.
* A line counts once its newline is written.
* With a `continuation` profile, a record is complete when the next one starts.
* Lines that give no event are counted, and the first is shown.

## Writing a rule kind

`Rule.start()` returns a `RuleState` for one trace:

| Method | Does |
|---|---|
| `feed(event)` | Takes the next event in time order and ignores those it does not select |
| `advance(now_ns)` | Optional, with `timed = True`: time has passed. Only live monitoring calls it for events the rule does not select |
| `finish(end_ns)` | Returns the outcome |

Put a violation in `self.found` once no later event can undo it, and it is
reported live. `Rule.evaluate(events)` feeds a list to the same state.
`selectors()` must name every selector the rule reads: a contract is only fed
the event types they accept.

`tests/core/test_rule_parity.py` compares every rule kind with recorded
outcomes. After a deliberate change, record them again with
`python -m tests.core.test_rule_parity` and review the difference.

## Limits

* The event stream is one file or pipe; there is no merging of several.
* Duplicate event ids are not detected, as they are in a run.
* Of several crashes in one contract, the first in event order is reported.
