# CrossLayer

[![CI](https://github.com/Pranav-s79/Cross-Layer-Systems-Test-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/Pranav-s79/Cross-Layer-Systems-Test-Platform/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Status](https://img.shields.io/badge/phases%20done-14%20of%2015-green)

**Cross-stack verification for systems built by many teams.**

Components often pass their own tests and still fail together, because the
bugs live *between* them: missed deadlines, dropped data, mismatched
assumptions. CrossLayer lets you write those expectations as **contracts**,
run **experiments** (including fault injection), and get **verdicts backed by
evidence** that link to the raw log line.

```mermaid
flowchart LR
    SUT["System under test<br/>(RTL sim, RAN stack, firmware)"] -->|raw logs| A[Adapter]
    A -->|normalized events| E[Contract engine]
    C[Contracts<br/>YAML] --> E
    E --> B["Run bundle<br/>verdicts · evidence · replay"]
```

## Quick start

```sh
pip install -e ".[dev]"

crosslayer run experiments/reference/baseline.yaml            # PASS
crosslayer run experiments/reference/fault_silent_drop.yaml   # FAIL, with evidence
crosslayer compare runs/<baseline> runs/<faulty>              # regression diff
crosslayer suite experiments/reference/suite.yaml             # baseline + every fault
```

```text
verdict   FAIL
events    800 (fingerprint 0654f85f7b561e31)
faults    silent_drop

  FAIL         pipeline.rx_accounted          397/400 triggers answered within 5 ms; 3 violations, 0 unresolved
  PASS         pipeline.packet_lifecycle      397 transitions across 400 entities; 0 illegal
  ...
  FAIL         pipeline.counter_conservation  held for 0/1 events
```

Each violation in `report.md` and in [`report.html`](docs/run-bundle.md#the-run-report)
points to its raw evidence, such as `raw_artifacts/sim.log#L315`.

## A contract

```yaml
- id: pipeline.rx_accounted
  title: Every received packet is processed or explicitly dropped within 5 ms
  owner: firmware-rx
  source: sensor_rx
  destination: proc
  evidence: [{event_type: system.halt}]   # truncated log -> INCONCLUSIVE, not FAIL
  rule:
    kind: response
    trigger: {event_type: packet.received}
    response: [{event_type: packet.processed}, {event_type: packet.dropped}]
    correlate_by: packet
    within_ms: 5
```

Seven rule kinds cover deadlines, state machines, percentiles, coverage, invariants, and
step-to-step relations such as `PC + 4`. → [Contract language](docs/contract-language.md)

## What works today

- **Adapters:** any system plugs in through one interface. The core never
  imports a target (enforced by a test). Built in: RTL simulation, text logs,
  Docker Compose systems, firmware on a bench, and OpenTelemetry.
- **Contract engine:** seven rule kinds, a sandboxed expression language, and
  PASS / FAIL / INCONCLUSIVE verdicts; missing evidence is never a PASS.
- **Reproducible runs:** seeded experiments, hashed run bundles, replay, and
  repeatability checks.
- **CI-ready:** JUnit output, exit codes, regression diffs, and suites with
  dependency order and expected verdicts.
- **Contract tooling:** contract tests, a linter, JSON Schemas, versioning,
  and `crosslayer new adapter` scaffolding.
- **RTL verification:** three unmodified RV32I cores under Icarus Verilog:
  PicoRV32, FemtoRV32 Quark (no RVFI port), and a five-stage pipeline with
  forwarding, stalls, and flushes; declarative core profiles (RTL,
  testbench, mutants in YAML); RVFI, Spike commit-log, and waveform (VCD)
  trace sources; local, end-to-end, and pipeline-hazard contracts; classic
  and hazard-logic mutants, each caught where an independent model
  predicts; seeded random programs, including a hazard-heavy mix, with
  hazard coverage.
- **Wireless log analysis:** declarative profiles for Open5GS AMF/SMF and
  OCUDU gNB logs; exact NGAP UE id-pair joins with labeled time fallbacks;
  registration, PDU-session, and RRC-state contracts over synthetic fixtures.
- **Live 5G network:** a real Open5GS core with a simulated phone and base station
  in 14 containers; seven faults (loss, delay, congestion, a starved or killed
  function, a wrong key) are each caught by the contract that should.
- **Firmware:** builds, flashes and watches a device, and turns lab instruments
  within limits that are checked first and restored however the run ends.
  Shown with real firmware on an emulated Cortex-M3 board.
- **At scale:** contracts judged while the trace is written, a job queue with
  reserved benches, sharded suites, and a run index with regressions, flaky
  contracts, KPI statistics and triage.
- **For several teams:** a service with web pages, roles and teams, single sign-on
  through a proxy, a contract registry where owners approve changes, signed
  webhooks, signed bundles, retention and a hash-chained audit log.
- **Mutation testing:** small faults put into a design one by one, to measure what the
  contracts miss. In three CPU cores, all 1,442 faults not reviewed
  as harmless are caught.
- **Fault localization:** every failing run ranks where the fault most likely
  started, with evidence, counter-evidence, and a stated confidence; top-1
  29/36 and top-3 36/36 over all labeled fault experiments (and 40/40 seeds
  of the hazard sweeps). Small automatic faults are harder: 47 % first on 1,091 of
  them, 67 % with a model learned from the same designs' past faults.
- **Guided follow-up experiments:** when the evidence cannot separate the
  suspects, `crosslayer diagnose` runs the variant that best does (swap a
  component for a reference, space instructions out, trace operand values),
  chosen by expected information gain; top-1 goes from 69/76 to 73/76 with
  29% fewer runs than trying every variant.
- **From failure to test:** `shrink` reduces a failing trace to a few events and a
  contract test; `rejudge` tries a changed contract on old runs; `requirements`
  traces each requirement to contracts and the runs that prove them.

> **What is simulated.** The sensor pipeline is a deterministic simulation and the 5G
> *log* examples are labeled synthetic fixtures. The live 5G core is real, its radio is not.
> The RV32I cores are real RTL in a simulator, and the firmware runs on an emulator:
> nothing here has been tried on physical hardware.

## Roadmap

| Stage | Phases | Status |
|---|---|---|
| Foundation | Verification core · contract tooling | ✅ done |
| Real integrations | RV32I RTL · 5G RAN/core logs · live 5G · firmware HIL | ✅ done, except that no physical board has been used |
| Diagnosis | Fault localization · guided experiments · learning-assisted triage | ✅ done |
| Scale | Streaming engine · results store · distributed execution | ✅ done |
| Production | Platform service · OpenTelemetry · security and governance | ✅ built; not yet used by several teams |

→ [Full roadmap](ROADMAP.md)

## Documentation

**Start here**

| | |
|---|---|
| [Tutorial](docs/tutorial.md) | Add, test, and run your first contract |
| [Architecture](docs/architecture.md) | Layers, data flow, enforced boundaries |
| [Contract language](docs/contract-language.md) | Fields, selectors, rules, expressions, verdicts |
| [Contract tooling](docs/tooling.md) | Tests, lint, suites, versioning, waivers, requirements, shrinking a failure |

**Connect a system**

| | |
|---|---|
| [Writing an adapter](docs/writing-an-adapter.md) | Connect a new system |
| [RTL verification](docs/rtl-verification.md) | Run PicoRV32, inject mutants, and inspect lockstep evidence |
| [Log analysis](docs/log-analysis.md) | Turn text logs into events with YAML log profiles |
| [Live 5G network](docs/live-5g.md) | A real 5G core in containers, and any other Docker Compose system |
| [Firmware and instruments](docs/firmware.md) | Flash a board, watch its console, set lab instruments safely |
| [OpenTelemetry](docs/opentelemetry.md) | Contracts on distributed traces; verdicts sent to a collector |

**Find the cause**

| | |
|---|---|
| [Fault localization](docs/fault-localization.md) | Ranked hypotheses for where a failure started, their measured accuracy, and learning from past faults |
| [Guided experiments](docs/guided-experiments.md) | Follow-up runs that separate the suspects |
| [Mutation testing](docs/mutation-testing.md) | Which small faults do the contracts miss? |

**Run it at scale**

| | |
|---|---|
| [Run bundle format](docs/run-bundle.md) | What every run records |
| [Run index](docs/run-index.md) | Query runs, a contract's history, regressions, flaky contracts, and an HTML dashboard across bundles |
| [Triage](docs/triage.md) | Group failures by likely cause; compare measured numbers between builds |
| [Streaming](docs/streaming.md) | Judge a trace while it is written |
| [Distributed runs](docs/distributed.md) | Shards, the job queue, workers and reserved benches |
| [Shared service](docs/service.md) | Web pages, access, contract registry, notifications, audit log |
| [Security](docs/security.md) | Sandbox, signed bundles, and who decides what |

**Work on CrossLayer**

| | |
|---|---|
| [Testing](docs/testing.md) | How CrossLayer is tested, and where to add tests |
| [Extending](docs/extending.md) | Extension points and where the project is going |
| [Contributing](CONTRIBUTING.md) | Dev setup, checks, schemas, commit style |

## Development

```sh
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
python benchmarks/bench_core.py
```

Exit codes: `0` pass · `1` fail/regression · `2` inconclusive · `3` error · `4` config error
