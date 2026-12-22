# Triage

A nightly run with sixty failures rarely has sixty faults. `crosslayer triage`
puts the failing runs of an [index](run-index.md) into groups that probably
share one, and says why.

```bash
crosslayer index add runs
crosslayer triage [--experiment N] [--new-since DATE] [--score] [--json]
```

```
Fc6dc99e7 NEW  12 run(s), owner firmware-rx, suspect sensor_rx (rx_to_buffer)
  why       pipeline.rx_accounted failed first: packet=#: response 'packet.processed' after #, limit #
  why       top suspect sensor_rx (rx_to_buffer)
  seen      2026-12-22T22:01:33.110Z (build sim.py sha256:8009baf6c70a) .. 2026-12-22T22:01:36.883Z
  all fail  pipeline.drop_budget, pipeline.latency_p99, pipeline.rx_accounted
  in        sensor-pipeline-slow-consumer (12)
  example   runs/20261222T220136Z-dcc78a96
```

| Line | Meaning |
|---|---|
| first line | Group id, size, owner of the contract that failed first, top [localization](fault-localization.md). `NEW`: first seen on or after `--new-since`; new groups come first, then the largest. |
| `why` | What every member has in common, and no other group has |
| `seen` | First run (and its build) to last run |
| `all fail`, `some fail` | Contracts that fail in every member, or only in some, with counts |
| `example` | The newest bundle with the group's most common set of failures: start there |

It exits 0 whatever it finds; `crosslayer regressions` is the gate. A missing
index, an unknown experiment or a malformed date exits 4. Runs with the verdict
`inconclusive` are counted, not grouped.

## When two runs are one group

All of these must be equal. There is no similarity score and nothing to tune,
and the order in which runs were indexed does not matter.

| Part | Detail |
|---|---|
| Adapter | Contract ids mean something within one system only |
| The contracts violated first | All that share the earliest violation time of the run |
| What each said | Its first violation message, masked (below) |
| Top localization | Subsystem and interface of the first hypothesis |

A run that crashed before any contract was evaluated is grouped by its error.
The group id is a hash of these parts, so it stays the same as runs are added.

Masking replaces what varies between runs of one fault with `#`: numbers with
their sign and unit, hex values, UUIDs, hashes, the correlation id at the start
of a message, and paths (`<path>`). Digits inside a name (`crc8`, `rs1_val`)
stay. Only the first line of a message counts.

Later failures are listed but not compared. They are mostly consequences, and
which ones appear depends on the workload; the last two columns below show what
requiring them costs.

## How well it works

`python benchmarks/bench_triage.py` runs faults whose identity is known and
compares the groups with the labels. Triage itself never reads a label.

* **Purity**: share of runs that carry the most common fault of their group.
  Below 100%, some group mixes faults.
* **Groups per fault**: above 1, one fault is split over several groups.

| Runs of | Failing | Faults | Groups | Purity | Groups per fault (mean, max) | Same full failing set: purity | Groups per fault |
|---|---|---|---|---|---|---|---|
| reference pipeline, 12 seeds | 55 | 5 | 6 | 100% | 1.20, 2 | 100% | 1.20, 2 |
| 5G and textlog fixtures | 5 | 4 | 4 | 100% | 1.00, 1 | 100% | 1.00, 1 |
| RV32I PicoRV32, 5 programs | 31 | 7 | 8 | 87% | 1.43, 2 | 100% | 2.57, 4 |
| RV32I Quark, 5 programs | 31 | 7 | 7 | 87% | 1.29, 2 | 100% | 2.71, 4 |
| RV32I pipelined core, 5 programs | 66 | 10 | 14 | 77% | 1.90, 3 | 98% | 3.60, 7 |
| **Held out:** RTL mutants, 5 programs | 235 | 48 | 25 | **36%** | 1.62, 4 | 56% | 2.48, 5 |

The rule was chosen while looking at the first five rows, so they flatter it.
The last row was measured afterwards and changed nothing: 60 automatic mutants
of PicoRV32 and Quark, sampled with a fixed seed, 48 of which failed a run.

The 36% has a plain reason: dozens of mutants of one small core break the same
contract with the same message, and triage cannot tell them apart. With fewer
of those faults present at once (mean of 1000 random draws):

| Mutants present at once | Purity | Groups per fault |
|---|---|---|
| 2 | 95% | 1.62 |
| 3 | 91% | 1.63 |
| 5 | 83% | 1.62 |
| 10 | 68% | 1.63 |

Measured on Windows 11, 8 logical cores, Python 3.11, Icarus Verilog.

To measure your own system, label the injected faults (`faults:` or
`ground_truth:` in the experiment) and use `--score`.

## Limits

* A group is one symptom, not proof of one fault. After a fix, replay every run
  of the group (`--json` lists them); what still fails is another fault.
* One fault can start more than one group. Groups with the same owner and
  suspect are worth reading together.
* It is only as specific as the contracts. One contract that checks everything
  puts every fault in one group.
* Messages without a violation time (an incomplete run) use all failing
  contracts instead of the first.
