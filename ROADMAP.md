# Roadmap

CrossLayer starts as a small, verified core. The goal is a production
platform that many teams use to integrate, validate, and debug independently
built hardware and software.

> ✅ done and verified · 🔜 next · 📋 planned. Anything not marked ✅ is a
> plan, not a capability.

| Stage | Phase | Focus | Status |
|---|---|---|---|
| **I. Foundation** | 1 | Verification core | ✅ |
| | 2 | Contract tooling | ✅ |
| **II. Real integrations** | 3 | RTL processor verification (RV32I) | ✅ |
| | 4 | Wireless log analysis (5G RAN + core) | ✅ |
| | 5 | Live 5G virtual radio | ✅ |
| | 6 | Firmware and hardware-in-the-loop | 🔜 |
| **III. Diagnosis** | 7 | Fault localization | ✅ |
| | 8 | Guided follow-up experiments | ✅ |
| | 9 | Learning-assisted triage | ✅ |
| **IV. Scale** | 10 | Streaming evaluation engine | ✅ |
| | 11 | Results store and regression analytics | ✅ |
| | 12 | Distributed execution | ✅ |
| **V. Production** | 13 | Platform service | ✅ |
| | 14 | Observability interoperability | ✅ |
| | 15 | Security and governance | ✅ |

The step-by-step queue for the current phases is [docs/milestones.md](docs/milestones.md).

## Principles

1. **The core never depends on a target.** Each new domain should need zero
   changes under `crosslayer/core/`.
2. **Evidence over assertions.** Every verdict links to raw artifacts; missing
   evidence is INCONCLUSIVE, never PASS.
3. **Measure before scaling.** Stage IV and V phases start only when a
   measurement shows the current design is the limit.
4. **Every phase has an exit criterion**, a fault it must catch, and a clean
   baseline it must not flag.

---

## Stage I — Foundation

### Phase 1 · Verification core ✅

**Exit criterion:** a generic adapter runs a test, records observations, and
produces a contract-based verdict.

| Requirement | Verified by |
|---|---|
| Adapter interface, plugin discovery, explicit unsupported operations | `tests/core/test_adapters.py` |
| Normalized event schema and storage | `tests/core/test_events.py` |
| Six rule kinds, safe expressions, evidence gating | `test_rules.py`, `test_expressions.py`, `test_contracts.py` |
| Same seed gives an identical event stream | `test_same_seed_is_repeatable_and_fault_runs_share_traffic` |
| Replay matches config hash and fingerprint | `test_bundled_configuration_replays_identically` |
| Tampered or added bundle files are detected | `test_tampering_is_detected`, `test_added_files_are_detected_by_verify` |
| Each fault is caught by exactly its target contracts | `test_each_fault_trips_its_contracts` |
| No false failures on the baseline | `test_baseline_passes_every_contract` |
| Truncated evidence gives INCONCLUSIVE, not FAIL | `test_truncated_log_is_inconclusive_not_failed` |
| Core independent of integrations | `tests/core/test_import_boundary.py` |
| CI on Linux and Windows with a fault-detection gate | `.github/workflows/ci.yml` |

A follow-up review fixed 13 issues, each with a regression test. The largest
was a quadratic path in the response rule (80k events: 6.6 s → 0.21 s).

**Known limits:** a `response` rule satisfies several triggers with one response unless it sets
`exclusive: true`.

### Phase 2 · Contract tooling ✅

**Exit criterion:** a new contributor writes an adapter and contracts from the
scaffold and passes conformance and contract tests without reading core code.

| Requirement | Verified by |
|---|---|
| Contract tests: traces each contract must pass and fail (reference: 25 cases, 8/8 covered) | `tests/core/test_contract_testing.py` |
| Contract tests catch a weakened contract | `test_contract_tests_catch_a_weakened_contract` |
| Linter, including misspelled events and attributes via adapter event catalogs | `tests/core/test_lint.py` |
| Event catalogs match real output | `test_event_catalog_matches_every_emitted_event` |
| JSON Schemas, never stricter than the loaders | `tests/core/test_schemas.py` |
| Suites: dependency order, expected verdicts, blocking, cycle errors, validate first | `tests/core/test_suite.py`; CI runs the reference suite |
| Versioning: unversioned changes rejected; `compare` flags changed contracts | `tests/core/test_versioning.py` |
| Scaffold passes conformance, coverage, lint, and a sample run before edits | `tests/test_scaffold.py` |

Tests show the scaffold starts green. "Without reading core code" is a
usability claim. The Phase 3 adapter followed the sensor-pipeline adapter
instead of the scaffold, so the claim is still unchecked; Phase 4 starts from
the scaffold to check it.

---

## Stage II — Real integrations

### Phase 3 · RTL processor verification (RV32I) ✅
* Adapter for Icarus Verilog running the unmodified PicoRV32 core: build
  (assemble, apply mutant, compile), run with a cycle limit, normalize the
  RVFI retirement trace.
* Structural contracts that need no model: `PC + 4` sequencing, jump and branch targets.
* Lockstep comparison with a reference ISA model, field by field, reporting
  the first divergent instruction and its source line.
* Faults as **mutant RTL** (six one-line bugs, one of them PicoRV32's own
  `TESTBUG_001`) plus a timing-only memory fault; optional waveform (VCD) in
  the bundle.
* Three cores (milestones 3.2-3.7): PicoRV32, FemtoRV32 Quark (no RVFI), and
  a five-stage pipeline whose forwarding, load-use stall, and branch flush
  are verified with hazard mutants, hazard-heavy random programs, and
  hazard coverage.

**Exit (met):** the original design passes all 10 contracts; each mutant
fails at exactly the instruction where an independent model of the same bug
first diverges; `crosslayer/core` is unchanged. See
[docs/rtl-verification.md](docs/rtl-verification.md).

### Phase 4 · Wireless log analysis (5G RAN + core) ✅
* Parsers for OCUDU RAN and Open5GS core logs, with fixture source and version recorded.
* Join RAN and core events on explicit ids (NGAP UE id pairs), with a recorded time-window fallback.
* Per-source clock metadata; contracts for registration, session setup, and RRC states.

**Exit (met):** the unmodified core runs both RTL and wireless analysis. The
Open5GS/OCUDU inputs are labeled synthetic fixtures in their source README,
experiment descriptions, manifests, and reports. Exact NGAP id-pair joins are
distinguished from low-confidence time-window joins. Clean fixtures pass all
three contracts; dropped, delayed, and reordered messages each fail only their
target contract. With two UEs and a skewed gNB clock, a registration missing
for one UE fails for that UE alone. See [docs/log-analysis.md](docs/log-analysis.md).

### Phase 5 · Live 5G virtual radio ✅
* Containerized gNB, core, and UE over a virtual radio link, with traffic and KPIs.
* Labeled impairments: loss and delay on the link, a slow or frozen core function,
  congestion, CPU starvation, a killed user plane, a wrong key.

**Exit (met):** a phone registers with a real Open5GS core, gets a session and
moves traffic; the clean run passes all 11 contracts and each of the seven
faults is caught by the contract it should be caught by. The radio is
simulated: no physical layer. See [docs/live-5g.md](docs/live-5g.md).

### Phase 6 · Firmware and hardware-in-the-loop 🔜
* The `device` adapter: build, flash, console capture, reset, by commands that the experiment names.
* Lab instruments as fault injectors: limits checked before anything runs, restored however the run ends.
* Hardware reservation: the job queue's resources (Phase 12).

**Exit (open):** a physical device runs a suite unattended, and instrument-injected
faults are detected. Done so far with real firmware on an emulated board, where
a defect, a supply dip and a stopped clock are each caught. **Next: a real
board.** See [docs/firmware.md](docs/firmware.md).

---

## Stage III — Diagnosis

### Phase 7 · Fault localization ✅
* A graph of subsystems, interfaces, and contract boundaries.
* Start at the earliest violation and trace back along dependencies,
  including to components that log nothing.
* Ranked hypotheses with evidence, **counter-evidence**, and uncertainty.

**Exit (met):** measured over all 26 labeled fault experiments: top-1 19/26,
top-3 26/26 (now 29/36 and 36/36 with the pipelined core), with every miss explained, including faults whose symptoms
appear downstream of their cause (RV32I `regfile_wrong_rd` through a commit
log). CI gates on these rates. See
[docs/fault-localization.md](docs/fault-localization.md); the HTML view is
milestone 7.2.

### Phase 8 · Guided follow-up experiments ✅
* Recommend the experiment that best separates competing hypotheses; later
  pick by expected information gain and run it automatically.

**Exit (met):** adapters declare diagnostic actions (swap a component for a
reference, space instructions out, trace operand values) with what each
suspect predicts, and `crosslayer diagnose` runs them by expected
information gain. Over 76 failing labeled runs, top-1 goes from 69 to 73,
the same as running every action, with 46 follow-up runs instead of 65. See
[docs/guided-experiments.md](docs/guided-experiments.md).

### Phase 9 · Learning-assisted triage ✅
* Cluster failures, detect flaky contracts, learn localization from past faults.

**Exit (met, within a design):** on 1,091 automatic faults in three CPU cores, the learned
ranking puts the right subsystem first for 67 % of faults it has not seen, against
47 % for Phase 7, and names the past faults behind each suspect. It does not
carry over to a core it never saw, and it is worse on the hand-written faults, so it is
opt-in. See [docs/fault-localization.md](docs/fault-localization.md#learning-from-past-faults).

---

## Stage IV — Scale

### Phase 10 · Streaming evaluation engine ✅
* Rules as incremental state machines; memory bounded by open correlations.
* One pass routes events to all contracts; expressions compiled once.
* Native code only where profiling shows it pays.

**Done:** every rule kind is an incremental state machine, with results identical to
the recorded ones; `crosslayer monitor` judges a trace while it is written. No
native code: profiling did not call for it. Memory measurements are in
[docs/streaming.md](docs/streaming.md).

### Phase 11 · Results store and regression analytics ✅
* Run index in SQLite: history, regressions, flaky contracts, triage, dashboard.
* Statistically tested KPI regressions across builds; per-owner history.

**Exit (met):** any contract's history is queryable, and a regression links to the
first run and the first build that got worse. PostgreSQL and object storage are
not built: nothing measured so far needs them. See
[docs/run-index.md](docs/run-index.md) and [docs/triage.md](docs/triage.md).

### Phase 12 · Distributed execution ✅
* A job queue with leases, workers, retries and budgets; sharded suites and campaigns.
* Simulators, benches, and devices as reservable resources.
* Waivers with an owner and an expiry date; the sandbox for untrusted experiments.

**Done:** killing a worker loses no job and never runs a bench twice, which the tests
check with real processes. A queue serves one machine; several machines share work by
shards. See [docs/distributed.md](docs/distributed.md).

---

## Stage V — Production

### Phase 13 · Platform service ✅
API and web pages (timelines, a map of the subsystems, run differences); contract
registry with ownership and review; failures routed to owning teams;
`crosslayer push` for CI. See [docs/service.md](docs/service.md).

### Phase 14 · Observability interoperability ✅
OpenTelemetry traces and logs read by an adapter; verdicts and KPIs exported as
metrics. Tried with a real collector. See [docs/opentelemetry.md](docs/opentelemetry.md).

### Phase 15 · Security and governance ✅
Single sign-on through a proxy, and per-team access; a sandbox; signed bundles;
audit log, retention, and objectives for the platform itself. See
[docs/security.md](docs/security.md).

**Stage V exit (open):** several teams use CrossLayer as a shared service with access
control, auditability, and published reliability targets. The parts are built and
tested, but nobody outside the project has used them, and there has been no outside
security review.
