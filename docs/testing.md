# How CrossLayer is tested

A verification tool has to be trustworthy, so it's tested at five levels:
its own code, its contracts, a real end-to-end system, CI, and every bug fix.

## Run everything

```sh
ruff check .                         # pyflakes rules only (F, E9)
mypy                                 # everything but the RV32I and textlog adapters
python -m pytest                     # all automated tests
python -m pytest --cov=crosslayer/core --cov-report=term-missing   # same, with a coverage report
crosslayer lint experiments/reference/suite.yaml --strict
crosslayer test-contracts crosslayer/integrations/sensor_pipeline/contract_tests.yaml --require-coverage
# add --junit runs/contract-tests.xml to feed a CI test report
crosslayer suite experiments/reference/suite.yaml --out runs
# With Icarus Verilog (iverilog and vvp) installed:
crosslayer test-contracts crosslayer/integrations/rv32i/contract_tests.yaml --require-coverage
crosslayer suite experiments/rv32i/suite.yaml --out runs
# With Docker:
crosslayer suite experiments/firmware/suite.yaml --out runs     # about 40 s once the image is built
crosslayer suite experiments/live-5g/suite.yaml --out runs      # about 5 minutes, 14 containers per run
docker build -t crosslayer:test . && CROSSLAYER_DOCKER_TESTS=1 python -m pytest tests/test_sandbox.py
```

CI runs all of them on every push: ruff and mypy in the lint job, a coverage report for `crosslayer/core` (no threshold), pytest on Linux and Windows across Python
3.11–3.14, the reference, log and trace suites in a "reference experiments" job, an Ubuntu RV32I job with Icarus Verilog,
and a Docker job with the firmware suite and the sandbox. **Not in CI:** the live 5G suite and the mutation campaigns, which
take too long; run them before you change their adapters.

## 1. Unit tests (`tests/core/`)

| Area | File | What it proves |
|---|---|---|
| Events and time | `test_events.py`, `test_units.py` | Invalid events can't be built; timestamps convert exactly |
| Expressions | `test_expressions.py` | Unsafe code is rejected at load; missing data is "unresolved", not a crash; seeded random expressions raise only the documented errors |
| Rules | `test_rules.py` | Each rule kind gives PASS and FAIL on hand-built traces, including edge cases |
| Contracts | `test_contracts.py`, `test_loader_errors.py` | Loader errors name the field (one parametrized table); preconditions, evidence gating, verdict rules |
| Experiment config | `test_experiment_config_errors.py` | Every `parse_experiment` error names its key (one parametrized table) |
| Adapters | `test_adapters.py`, `test_registry.py` | Declared capabilities match the code; plugin discovery works; unknown names, duplicate entry points and bad references fail clearly |
| Processes | `test_process.py` | Timeouts kill the whole process tree |
| Environment | `test_environment.py` | Captured version, Python and platform fields; git revision and dirty flag, only at the repository root |
| Runner and bundles | `test_runner.py` | Complete bundles, tamper detection, exact replay, config errors leave no bundle |
| Flaky contracts | `test_flaky.py` | Disagreeing repeats, counts and flips, config-hash and per-seed grouping, `--min-runs`, `--fail-on-flaky` |
| Dashboard | `test_dashboard.py` | Per-day health, latest-run owner grouping, localization scoring, escaping, no scripts or URLs, byte-for-byte determinism, the JSON document matching the page, empty index, CLI errors |
| Regressions | `test_regressions.py` | Flips, newly failing contracts, timing and first-violation shifts against tolerances, first-appearance links, per-seed series, CLI exit codes |
| Watch mode | `test_watch.py` (loop, injected clock), `tests/test_run_watch.py` (real runs, scripted edits) | An edit triggers one re-run, none triggers none; a broken edit then a fix recovers; Ctrl-C returns the last code |
| Run index | `test_run_index.py` | Rows match the bundles; re-adding is a no-op; filters and ordering; a bad bundle adds nothing; foreign or newer databases are refused |
| Tooling | `test_contract_testing.py`, `test_lint.py`, `test_schemas.py`, `test_suite.py`, `test_versioning.py` | Each Phase 2 tool; schemas never stricter than the loaders |
| Architecture | `test_import_boundary.py` | The core never imports an integration or a non-approved library |

## 2. Tests for the contracts themselves

A contract never seen to fail might check nothing. Each reference contract has
a trace it must PASS and one it must FAIL
(`crosslayer/integrations/sensor_pipeline/contract_tests.yaml`).
`--require-coverage` fails if any contract is missing either case. A mutation
test loosens contracts on purpose (longer deadline, higher threshold) and
checks that these cases catch it.

## 3. End-to-end on a reference system (`tests/integrations/`)

The reference system is a simulated sensor → ring buffer → consumer pipeline
with five injectable faults, each labeled with its true location. Phase 3 adds
PicoRV32 RTL under Icarus Verilog, checked against an independent RV32I model.

| Test | What it proves |
|---|---|
| `test_baseline_passes_every_contract` | No false alarms on the healthy system |
| `test_each_fault_trips_its_contracts` | Each fault fails exactly the contracts meant to catch it |
| `test_silent_drop_evidence_points_at_raw_log` | Findings link to the right log lines |
| `test_same_seed_is_repeatable_and_fault_runs_share_traffic` | Same seed, same events; faults change only what they target |
| `test_truncated_log_is_inconclusive_not_failed` | Missing evidence gives INCONCLUSIVE, not FAIL |
| `test_event_catalog_matches_every_emitted_event` | The adapter's declared events match its real output |

The suite in CI repeats this from the command line: the baseline must pass and
each fault experiment must fail.

`test_rv32i.py` separately tests the assembler, seeded program generator,
reference model, trace parser, and the contracts without requiring a
simulator. `test_rv32i_pipeline.py` tests the reference model's pipeline
faults on small programs (a stale bypass, the stall that hides a missing
memory-stage bypass, wrong-path execution), dependence distances and hazard
bins, that each pipeline fault is first caught by a hazard contract rather
than the ALU check, and the pipelined core's profile keys; with Icarus, every
pipelined-core mutant in every trace format. When Icarus is present, it also proves that the unmodified RTL
passes and each functional mutant first differs at the instruction predicted
by the independently modeled fault.

`test_rv32i_profiles.py` checks core profiles: every built-in mutant applies
exactly once, each invalid profile field is a config error naming the field,
and a copied profile with a new mutant runs end to end (clean PASS, mutant
FAIL) without Python changes.

`test_rv32i_traces.py` runs the clean core and every mutant through each
trace source, on both PicoRV32 and FemtoRV32 Quark (which has no RVFI port).
Each source must pass the clean run (skipping only contracts
whose fields it lacks) and first fail at the instruction the model predicts
from the fields that source observes. Parser cases cover byte-lane
reconstruction, don't-care write-data lanes, malformed lines, VCD edge sampling, and unknown (x/z) or
missing signals.

`test_textlog.py` covers log profiles: each invalid profile or source field
is a config error naming the field; timestamps with UTC offsets, `%z`, and
year-less formats; first match wins; failed conversions, unmatched lines and
non-UTF-8 lines become diagnostics. It also runs the synthetic two-source
example (`experiments/textlog/`): zero diagnostics, every event's raw line
re-parses to the same event, one clock across sources, baseline PASS,
slow-reply FAIL, FAIL without the clock offset, replay, lint, and the
example's contract tests.

`tests/core/test_planner.py` checks the outcome models, expected
information gain, the Bayes update, and the diagnosis loop end to end on a
fake adapter whose consumer fault localization blames on the producer;
`test_rv32i_diagnose.py` and `test_sensor_pipeline.py` check each adapter's
actions and diagnose real Phase 7 misses.

`tests/core/test_localize.py` checks the localizer on hand-built results
(source before destination, earliest violation first, silent upstream
components, counter-evidence, interface direction, ambiguity), ground truth
validation, and `--score` gates. CI scores every suite's bundles and fails
if top-3 accuracy drops below 100% or top-1 below 50%.

`tests/test_performance_caches.py` checks that every cache added for speed
invalidates: edited core and log profiles reload, files changed after a
bundle wrote them are rehashed, the compile key changes with any compiled
input or tool, and a second build of the same RTL hits the cache.

`tests/integrations/test_compose.py`, `test_device.py` and `test_otlp.py` test the adapters for containers, firmware
and OpenTelemetry without Docker: on recorded runs, and on a fake board and power supply. They check above all how a run
ends: instruments are restored and containers removed after a failure, a timeout, and when a worker is killed.

`tests/service/` starts the real service on a free port. Its access test asks every route with no, a wrong, an
expired and a too weak credential, so a new route is covered without a new test. `docs/service.md` lists which test
shows which defence.

`tests/core/test_job_queue.py` and `test_workers.py` kill real worker processes and check that no job is lost,
done twice, or run at the same time on one bench. `tests/core/test_rule_parity.py` checks that the incremental engine
gives the same results as recorded ones for every rule kind.

## 4. CLI and scaffold (`tests/test_cli.py`, `tests/test_scaffold.py`)

Every command's exit codes and output, plus `--help` for every subcommand.
One table checks that each subcommand exits 4 on a missing or malformed input.
The scaffold test generates a new adapter project and runs *its* test suite
in a subprocess, so the template can't silently break. `crosslayer new` is also
checked end to end: exit 0, then adapter conformance on its output, and exit 4
on a second run.

## 5. Every bug gets a regression test

Each fix adds a test, confirmed to fail on the old code before the fix is
committed (for example, `test_added_files_are_detected_by_verify`).

## Where to add a test

| You changed | Add or extend |
|---|---|
| A rule kind | `tests/core/test_rules.py` (a PASS and a FAIL case) |
| Contract loading or verdicts | `tests/core/test_contracts.py` |
| A lint check | `tests/core/test_lint.py` |
| A file format | `tests/core/test_schemas.py`, then `crosslayer schema --write schemas` |
| A CLI command | `tests/test_cli.py` |
| The reference system or its contracts | `tests/integrations/test_sensor_pipeline.py` and `contract_tests.yaml` |
| The RV32I adapter, contracts, or core profiles | `tests/integrations/test_rv32i.py`, `test_rv32i_profiles.py`, `test_rv32i_roundtrip.py` (assembler/decoder round trip, reserved encodings), and `integrations/rv32i/contract_tests.yaml` |
| The textlog adapter or a log profile | `tests/integrations/test_textlog.py` and `experiments/textlog/contract_tests.yaml` |
| The compose or device adapter | `test_compose.py` or `test_device.py`; also run the live suite |
| The service | `tests/service/`; a new defence also goes into the threat model in `docs/service.md` |
| The learner | `tests/core/test_learn.py`; then measure again with `crosslayer learn` |

Performance is measured separately with `python benchmarks/bench_core.py`
(throughput) and `python benchmarks/bench_scaling.py` (time ratio at n and 4n
events per rule kind; about 4 is linear, above 8 is flagged and exits 1),
because timings vary by machine. One test,
`test_response_time_window_mode_scales_linearly`, uses a generous time limit
to stop the old quadratic slowdown from returning.
