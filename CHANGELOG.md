# Changelog

All notable changes are recorded here, in the
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

**Changed behaviour**

- A violation that is already certain is now a FAIL even if the rule saw fewer events than its minimum (`min_triggers`, `min_events`, ...). It was INCONCLUSIVE, which hid it.
- `min_samples` on a `threshold` over `aggregate: count` is honoured; it was ignored.
- A crash in a contract's precondition or evidence selector is an ERROR of that contract. It ended the whole evaluation before.
- `localization.json` gained `subsystems`.

**Added**

- `crosslayer index runs --contract ID` (repeatable) lists the runs that evaluated a contract; with it `--verdict` matches the contract's own verdict, so "which runs failed this contract" is one command.
- `crosslayer mutate --junit PATH` writes one JUnit test case per mutant: survivors fail, harness errors error, excluded mutants are skipped.
- `crosslayer run --junit PATH` writes the run's JUnit XML (one test case per contract) for CI dashboards.
- `crosslayer lint --min-level error|warning|info` hides findings below a level, including from the `--strict` exit decision.
- `crosslayer schema --check DIR` names the schema files in DIR that are missing or differ from the generated ones and exits 1.
- `crosslayer replay DIR --all` replays every bundle under a directory and exits 1 if any differs; `--json` lists `bundles` with `ok`.
- `crosslayer diff-contracts --fail-on-loosened` exits 1 when a contract is removed or checks less (lower severity, relaxed `on_fail`, widened threshold, `within_ms` or `count` bound, added `precondition` or `when`); `--json` gains a `loosened` list.
- `crosslayer shrink`: reduces a failing run's trace to the few events that break a contract, and prints them as a contract test.
- `crosslayer rejudge`: evaluates changed contracts on recorded runs and lists the verdicts that would differ.
- `crosslayer requirements`: traces requirements to contracts (`tags: ["req:ID"]`) and to the runs that prove them; results of an older version of a contract do not count.
- `crosslayer new profile NAME --from LOG`: drafts a textlog profile from a sample log.
- The `device` adapter: builds and flashes firmware, watches its console, and sets lab instruments within declared limits. Instruments are restored however the run ends. `experiments/firmware` runs real firmware on an emulated Cortex-M3 board (`docs/firmware.md`). No physical board has been used yet.
- `crosslayer sign` and `verify --signers`: signed bundles with SSH keys; `serve --signers` accepts nothing else (`docs/security.md`).
- `crosslayer serve --sso`: single sign-on through a login proxy that knows a shared secret.
- `crosslayer retention`: deletes old runs from a service, with an audit entry each; keeps what is recent, still fails or is still to be announced.
- `crosslayer sandbox`: runs an experiment in a container without network, privileges or write access; a `Dockerfile` for it, for workers and for the service.
- The `otlp` adapter reads OpenTelemetry traces and logs; `crosslayer metrics --otlp URL` sends verdicts and numbers to a collector (`docs/opentelemetry.md`).
- `crosslayer learn` and `localize --model`: learn where faults are from labelled past ones. A model is written only if it beats the built-in method on faults that it has not seen.
- The `compose` adapter runs any Docker Compose system and injects network, processor and outage faults; `experiments/live-5g` is a live 5G core with a simulated phone and base station (`docs/live-5g.md`).
- `crosslayer monitor` judges a trace or a raw log while it is written; memory stays bounded by what is open, not by the length of the trace (`docs/streaming.md`).
- `crosslayer submit`, `worker` and `jobs`: a job queue with leases, reserved resources (a bench, a licence) and budgets. `suite --shard`, `mutate --shard` and `crosslayer merge` split work without a queue (`docs/distributed.md`).
- PicoRV32 is checked against the cycles per instruction that it documents (`rv32i.documented_cycles`, `lookahead_memory`), and its counter instructions are run (`program: counters`). Its testbench no longer holds read data after the answer.
- Waivers with an owner, a reason and an expiry date (`--waivers`), and `expect_contracts` in suites: a fault must be caught by the contract that is meant to catch it.

**Fixed**

- A worker that is stopped at once, and a cancelled CI job on Linux, now remove their containers. They stayed before.
- Two live runs that started in the same second shared a Compose project, and so each other's containers.
- A run that a worker dropped could stay on disk on Windows while its simulator still held a file.
- The service answers malformed requests on Python 3.13 and later; the error page crashed.

**Earlier in this version**

- Add `crosslayer serve`: one place for the runs of several teams, with web pages and an API, tokens with roles and teams, and an audit log (`docs/service.md`). It uses only the standard library.
- Add `crosslayer push`, `crosslayer token` and `crosslayer audit verify` for that service.
- Add a contract registry: `crosslayer contracts propose` and `contracts pull`; a proposal becomes active when every affected owner approves it, never its author.
- The service tells a contract's owner once by signed webhook when it starts to fail, and once when it recovers.
- Refuse references to raw evidence that point outside the bundle.
- Add `crosslayer kpi`: compares the measured values (latencies, rates, counts) of an experiment's newest build with an older one by a rank test, corrected for the number of KPIs; exit 1 on a regression, 2 when there are too few runs to judge. It names the first build that got worse.
- Add `crosslayer triage`: groups failing runs that started to fail the same way, with the reason, owner, first and last run. A group is a shared symptom, not a proven common fault; error rates are in `docs/triage.md`.
- Add `CROSSLAYER_BUILD`: names the build under test. It is recorded in the bundle and the run index; `crosslayer history --owner TEAM` lists the failures of one team's contracts.
- The run index moves to schema 2 (builds, KPIs, failure messages) and upgrades version 1 databases in place.
- The dashboard shows KPI regressions and failure groups.
- Fix `crosslayer regressions` passing when a contract disappeared or stopped being judged: `removed` and `lost_coverage` now fail the gate.
- `crosslayer flaky` compares only runs of the same build: a verdict that changed with the build is a regression, not flakiness. Findings gain `build`.
- Fix wide tables making a report page scroll sideways on a phone.
- Redesign `report.html`, the dashboard and the mutation report with one shared style. A run report now opens with the answer in one sentence, then each failed contract with the raw line behind it, the likely origin, a timeline, a map of the subsystems, all contracts and the run's details, on one page instead of six steps. The pages follow light and dark mode, reflow to a phone, print, and are tested for text contrast; no verdict is shown by color alone.
- `crosslayer dashboard` lists every experiment with its latest verdict and its last runs, failing ones first; `--json` gains `series`.
- The mutation score is no longer rounded before it is printed or compared with `--min-score`: 283 of 284 printed as 99.7% in the terminal and 99.6% in the report.
- The mutation report no longer says that mutants the harness failed on are outside the score; they count as not detected.
- Fix the exit code of a mistyped option or command: 4 (config error), not argparse's 2, which means INCONCLUSIVE here. **CI that tested for 2 on a usage error must test for 4.**
- Fix `crosslayer contracts unused` listing healthy "this never happens" contracts: a `count` that allows zero is now listed only when it names no `evidence` or that evidence is missing.
- Fix `crosslayer compare` counting only the 50 violations a bundle stores per contract; it now compares the number the rule counted.
- `crosslayer mutate` builds a mutant once more when its build timed out or crashed, as it already did for a run that timed out; one overloaded compile no longer costs a mutant its verdict.
- Fix `crosslayer lint` suggesting `on_fail: fail`; the valid value is `fail_run`.
- Add `crosslayer test-contracts --junit PATH`: one JUnit file with a test case per contract test (`contract_id::name`, owner and severity as properties); a missed expectation is a `<failure>` with the expected and actual verdict.
- Add `crosslayer verify PATH...`: verify several bundles, zips or directories of bundles in one call with a line per bundle and a total (`--json`: `ok` and `bundles`); exit 1 on any tampered bundle, 4 on an unreadable path.
- Add `crosslayer compare --fail-on-change[=verdict|any]`: exit 1 when the candidate differs from the baseline (a contract verdict, or with `any` also the run verdict, a violation count, or the event fingerprint); `--json` gains `changed`.
- Add `crosslayer contracts unused BUNDLE FILE... [--json]`: lists contracts whose rule selected no event in a bundle (or whose response trigger matched none), so vacuous passes are visible; exit 1 when any are listed.
- Add three capability items to the backlog (`contracts unused`, `compare --fail-on-change`, `run --set`).
- Add `crosslayer run --watch`: re-run an experiment into a new bundle when it, its contract files or its inputs change, printing one summary line and the changed verdicts per run.
- Add `crosslayer contracts show ID FILE... [--json]`: one contract's resolved definition (rule parameters, precondition, evidence) with the file and line it comes from.
- Add `crosslayer suite --summary-md PATH`: a Markdown table (status, verdicts, failing contract ids, top localization hypothesis per experiment, plus totals) for CI step summaries.
- Add `crosslayer contracts list FILE... [--owner NAME] [--severity S] [--json]`: a table of id, rule kind, severity, owner, boundary, and version for the contracts in one or more files.
- Add `crosslayer index summary [--json]`: run and experiment counts, date range, verdict counts, bundles gone from disk, and the ten most-failing contracts.
- Add `crosslayer run --json`: one JSON document with identity, config hash, fingerprint, per-contract verdicts and violation counts, and the top localization hypothesis; with `--dry-run` it prints the plan.
- Fix `crosslayer diagnose` score summary variable names that mypy 2.5 rejected (no behavior change).
- `crosslayer export` re-verifies the archive it wrote and, on a problem, deletes it, lists the problems and exits 1; `--no-verify` skips the check.
- Fix suite attempt timing on Windows: attempts are timed with `time.perf_counter`, so a fast experiment no longer reports 0 seconds (this made a suite test fail on Windows CI).
- Add `crosslayer suite --summary-json PATH`: one JSON file with each experiment's verdict, expected verdict, status (`ok`, `failed`, `flaky`, `skipped`), bundle path and seconds, plus totals; an unwritable path exits 4 before anything runs.
- Add `verdict_runs` to `crosslayer flaky --json` findings (and the dashboard's flaky list): the first and last run where each verdict appeared; the JSON shape is now documented in `docs/run-index.md`.
- Add three capability items to the backlog (`flaky --json`, `suite --summary-json`, `export` self-verification).
- Add `crosslayer dashboard --json`: prints the dashboard's data (suite health, failing contracts by owner, regressions, flaky findings, localization accuracy) as JSON on stdout; the HTML page is now rendered from the same structure, and an empty index gives empty lists.
- Add `crosslayer history --verdict V` and `--since DATE`: limit a contract's history to results with that contract verdict or to runs started at or after a date, as `index runs` does.
- Add `crosslayer check --json`: one document with each file's kind, `ok`, detail and the error message naming the offending field; exit codes are unchanged.
- Add `crosslayer index query --named NAME` and `--list`: vetted read-only presets (`slowest-stages`, `flaky-by-owner`, `unlocalized-failures`) over the run index, so common questions need no SQL.
- Add `crosslayer regressions --kind KIND[,KIND...]`: limits which findings (`verdict`, `contract`, `timing`, `first_violation`) fail the command, so CI can gate on timing or first-violation shifts or ignore them; `--json` gains `kinds` and `failing`.
- Add `crosslayer show --diagnosis [--json]`: prints the trail `crosslayer diagnose` wrote next to a bundle (actions run, suspect probability before and after each, final suspect); `none`/`null` when never diagnosed.
- Add `crosslayer metrics --index [DB]`: Prometheus text for the newest run of every experiment and seed in the run index, plus a flaky-contract count per configuration; `--out` writes atomically.
- Add `crosslayer suite --list [--json]`: prints a suite's plan (execution order, adapter, dependencies, expected verdict) without running anything; with `--only` or `--since-ref` it marks what would run.
- Add `crosslayer lint --fix-suggestions`: prints a suggested change under findings with an obvious remedy (a misspelled event type, attribute, correlation id or subsystem, critical-with-warn, an unreachable `final` state, a response with no deadline or evidence); `--json` gains a `suggestion` field. Files are not edited.
- Add `crosslayer suite --retries N`: re-runs an experiment that misses its expectation up to N more times; one that meets it on a retry is reported as `flaky` (counted as passed), and every attempt keeps its bundle.
- Add `crosslayer index query SQL`: runs one read-only SELECT or WITH statement against the run index and prints a table, `--json`, or `--csv`; writes and multiple statements are rejected.
- Add `crosslayer index export --csv DIR`: writes the run index tables (`runs`, `contract_results`, `hypotheses`) as CSV files with header rows, for spreadsheets and notebooks; an empty index writes headers only.
- Add `--fail-on SEVERITY` (`critical`, `major`, `minor`) to `crosslayer run` and `crosslayer suite`: a FAIL exits non-zero only when a failing contract has that severity or worse; lower failures stay in the report and bundle.
- Add `crosslayer metrics BUNDLE [--out FILE]`: a bundle's run and contract verdicts, violation counts, event count, stage timings and top localization probability as Prometheus text exposition, labeled with experiment, seed and config hash; `--out` writes atomically for a node-exporter textfile collector.
- Add `crosslayer suite --since-ref GIT_REF`: runs only the experiments whose own file, contracts, inputs, or adapter source changed since the ref (plus their dependencies) and reports the rest as skipped; a change to the suite file or `crosslayer/core` runs everything.
- Add `crosslayer index import-suite DIR`: indexes every bundle of a suite output directory, verifying each one; tampered or unreadable bundles are listed and skipped instead of aborting, and already indexed runs are counted as skipped.
- Add `crosslayer compare --explain`: for each contract whose verdict changed, prints both bundles' first finding with its evidence resolved to raw log lines (text and `--json`).
- Add `crosslayer suite --junit PATH`: one JUnit file for the whole suite with a test suite per experiment (its contract cases plus an `expectation` case); expected fault failures, blocked and skipped experiments show as skips.
- Add `crosslayer show BUNDLE --contract ID [--limit N] [--json]`: one contract's severity, owner, boundary, stats and findings, with each evidence reference resolved to its raw log line (or the event's attributes); an unknown id lists the bundle's contract ids.
- Add `crosslayer index verify [--forget]`: checks that each indexed run's bundle still exists and matches its manifest, lists missing and tampered runs (exit 1), and with `--forget` drops them from the index.
- Add `crosslayer index prune --keep-last N [--experiment N] [--dry-run]`: deletes all but the newest N runs per experiment and seed from the run index (with their contract results and hypotheses); bundles on disk are untouched.
- Test the RV32I compiled-simulation cache directly: location rules, round trip, and that an unreadable entry, unwritable target, or unusable cache root is a miss, never an error (`simcache.py` coverage 87% to 96% from its own tests, Python 3.11, Linux).
- Test `python -m crosslayer`: `--version` succeeds and a config error's exit code reaches the shell.
- Test that a timed-out system-under-test process takes its grandchildren down with it, and that an unstartable command still leaves empty log files.
- Test every `parse_experiment` error path: each message names the offending key (`core/orchestrator/experiment.py` coverage 89% to 100%).
- Add `crosslayer export BUNDLE`: packs a verified bundle and a README (verdict, top hypotheses, verify and replay commands) into one deterministic `.zip`; `crosslayer verify` accepts the archive directly.
- Add `continuation: <regex>` to textlog profiles: matching lines fold into the previous record, which stays one event (numbered by its first line) with `log.lines` and `log.continuation` attributes.
- Accept `.gz` inputs in the textlog adapter: they are decompressed into `raw_artifacts/` without the suffix so evidence line references stay valid, and each source's stats record the SHA-256 of the input and of the stored text.
- Add `crosslayer suite --only ID[,ID...]` to run a subset of a suite plus its dependencies (a sweep id selects every seed, `id@N` one seed); the rest are reported as skipped with reason `not selected`.
- Add `crosslayer run --set KEY=VALUE` to override experiment parameters from the command line; the override is recorded in the bundle's configuration and config hash, so `replay` reproduces it.
- Add `crosslayer dashboard`: writes one self-contained HTML page from the run index (suite health per day, failing contracts by owner, regressions, flaky contracts, localization accuracy), with no scripts or network resources.
- Add `crosslayer flaky`: lists contracts (and run verdicts) whose verdict differs between runs with the same experiment, seed, and config hash, with verdict counts, flips, and the first differing run; `--fail-on-flaky` exits 1.
- Add `crosslayer regressions`: compares each experiment and seed's latest run with its earlier runs (verdict flips, newly failing contracts, stage timing and first-violation shifts beyond a tolerance), links each finding to the first run where it appeared, and exits 1 on a regression.
- Add a SQLite run index (Phase 11): `crosslayer index add PATH...` records runs, contract results with first-violation time, fault labels, ground truth, timings, and top hypotheses; `crosslayer index runs` lists them and `crosslayer history CONTRACT_ID` shows one contract's verdicts over time.
- Add guided follow-up experiments (Phase 8): `SystemAdapter.diagnostic_actions` declares experiment variants with a `clears` or `observes` outcome model, and `crosslayer diagnose` runs them by expected information gain, updating the suspects by Bayes' rule, and writes the trail to `<bundle>.diagnosis/`. Over 76 failing labeled runs, top-1 goes from 69 to 73 with 46 follow-up runs (65 to run every action).
- Add reference components to the sensor-pipeline simulator (`reference_components`, `sim.py --reference`) and the actions that swap each one in.
- Add `nop_spacing` to the RV32I adapter (`asm.assemble(spacing=N)`) and the `space_instructions` and `observe_operands` actions.
- Add a third RV32I core, a five-stage pipeline with forwarding, a load-use stall, and branch flushes (learn-fpga `pipeline6.v`, BSD-3-Clause, unmodified), verified through a testbench pipeline monitor in all three trace formats, with `experiments/rv32i-pipeline/`.
- Add four hazard mutants (`no_mem_forwarding`, `no_wb_forwarding`, `no_load_use_stall`, `no_branch_flush`), each predicted by an independent pipeline model in `iss.py` (`PIPELINE_FAULTS`) and caught at the predicted instruction in every trace format and on every seed of a hazard sweep.
- Add hazard contracts for pipelined cores: `rv32i.forwarded_operands` (operands within the bypass window) and `rv32i.redirect_followed` (no wrong-path retirement); SKIPPED on cores that are not pipelined.
- Make RV32I contracts local: results, next PCs, and data accesses are checked against what the operands actually read call for (`rv.exp_*`), operands only for the same instruction, loaded values in the new `rv32i.load_data`, and the end-to-end path in the new `rv32i.reference_path`. Localization top-1 rose from 19/26 to 29/36 fault experiments (40/40 sweep seeds); top-3 stays at 100%.
- Add `SystemAdapter.describe_for(parameters, base_dir)`: localization and ground truth use the structure of the run's configuration; contracts SKIPPED by their precondition add no graph edge.
- Add hazard coverage bins (read after write at distance 1-3, load-use, branch and store dependences) and `random_mix: hazards` for random programs; the default mix is unchanged.
- Add core-profile keys `includes`, `top`, `memory_images`, and `pipeline`, and the `next_pc_inferred` trace-source flag.
- Add direct tests for adapter conformance checks: every failure branch of `check_adapter_conformance` and `check_events_against_catalog`.
- Add five backlog items (adapter conformance, experiment config errors, process failures, `python -m crosslayer`, simcache misses) found from coverage gaps.
- Add a "Locate the fault" step to `report.html` (ranked hypotheses with evidence and counter-evidence linked to contract rows) and the top three hypotheses to `crosslayer show`; older bundles render as before.
- Add the first failing event to `crosslayer show`: its raw line and observed vs reference values side by side, paired by `ref_` / `_ref` attribute names (`first_failure` in `--json`).
- Add assembler and decoder round-trip tests: seeded random RV32I instructions decode back to their operands, and reserved encodings decode as illegal.
- Add a JSON Schema for RV32I core profiles (`crosslayer schema rv32i-core-profile`); the built-in `core.yaml` files reference it for editor validation.
- Add direct tests for event selectors (each filter form, matching rules, error locations).
- Type-check the sensor-pipeline integration with mypy (two `sim.py` fixes, simulator output unchanged).
- Add fault localization: every bundle ranks subsystems (with the likely interface) from failing contracts, earliest first, with counter-evidence from passing contracts and an ambiguous/confident status with its reason (`localization.json`, `report.md`). Top-1 19/26 and top-3 26/26 over all labeled fault experiments.
- Add `ground_truth` to experiments whose fault is in their inputs, and `crosslayer localize` (one bundle, or `--score` with `--min-top1` / `--min-top3` gates).
- Describe RV32I's instruction, decode, store-data, and load-data paths in its system graph.
- Add `crosslayer suite -j N` (`-j auto`): experiments run in worker processes as soon as their dependencies finish, with reports in sequential order. The RV32I suite went from 18.4 s to 5.4 s with `-j 8` (Windows, 8 cores); CI runs suites with `-j auto`.
- Claim run bundle directories atomically, so parallel runs of one configuration never collide.
- Guard `python -m crosslayer` so worker processes can import it without running the CLI.
- Cut per-run overhead: YAML parsed with libyaml when available, core and log profiles cached until they change on disk, one adapter instance and environment record per runner, and bundle files hashed as they are written. Measured on Windows (8 cores, Python 3.11): the RV32I baseline went from 3.45 s to 0.77 s per run and a 5G log run from about 1.1 s to 0.17 s.
- Cache compiled RV32I simulations by a hash of their exact inputs (`CROSSLAYER_CACHE_DIR`, `off` to disable).
- Add a two-UE 5G fixture with a 40 ms gNB clock skew, and a variant where only one UE's registration is missing.
- Add upstream-verified log profiles and clearly labeled synthetic fixtures for Open5GS v2.8.0 AMF/SMF and OCUDU release 26.10 gNB logs.
- Add composite text-log correlation joins with exact id-pair matching, bounded unambiguous time fallback, and per-event confidence metadata.
- Add a synthetic Open5GS/OCUDU fixture suite with registration, PDU-session, and RRC-state contracts; dropped, delayed, and reordered variants each fail only their target contract.
- Add the `textlog` adapter: YAML log profiles turn line-oriented text logs into events, with one profile per input, per-source UTC offset, year and clock offset, and a synthetic two-source example in `experiments/textlog/`.
- Add seed sweeps to suites (`seeds: [..]` or `{count, start}`), with per-sweep counts and coverage bins summed across seeds.
- Add the `coverage` rule kind and a coverage section in `report.md` for adapters that report `stats.coverage` bins.
- Report RV32I ISA coverage (mnemonics, branch directions, access width and offset); add `coverage_contracts.yaml`, `isa_coverage`, and 20-seed random-program sweeps for both cores.
- Generate random RV32I programs with branches, jumps, and every load/store width and offset; fix their output register (it wrote the port address).
- Treat unknown RVFI write data in unwritten byte lanes as don't-care instead of dropping the retirement.
- `rv32i.cpi_budget` (version 3) excludes shifts, whose latency depends on the shift amount.
- Add a second RV32I core, FemtoRV32 Quark (BSD-3-Clause, no RVFI), verified through a testbench retirement monitor and its waveform, with six ported mutants and `experiments/rv32i-quark/`.
- Add the `vcd-signals` RV32I trace source: retirements sampled from a streamed waveform through a profile signal map, so a core needs no trace printing.
- Add the `commit-log` RV32I trace source (Spike `--log-commits` format), `parameters.trace`, and a `+commit_log` testbench mode; `lockstep_operands` and `cpi_budget` (version 2) are SKIPPED on traces without operand values or cycles.
- Move RV32I trace parsing behind a `TraceSource` interface (`rv32i/traces/`) that yields typed records.
- Add `docs/milestones.md`, the step-by-step queue for Phases 3 and 4.
- Add RV32I core profiles (`cores/<name>/core.yaml`): RTL sources, testbench, defines,
  provenance and mutants in YAML, selected with `parameters.core`; mutants move out of Python.
- Add `SystemAdapter.faults_for(parameters, base_dir)` so an adapter's fault catalog can depend on its configuration.
- Add direct tests for adapter discovery in `core/adapters/registry.py`.
- Add direct tests for `core/artifacts/environment.py`.
- Extend mypy checks to all of `crosslayer/core`.
- Add five new items to the backlog.
- Add a parametrized test that contract loader errors name the offending key path.
- Extend mypy checks to `crosslayer/cli.py`.
- Add `pytest-cov` to the dev extras and a CI job that reports coverage for `crosslayer/core`.
- Test that `crosslayer new adapter` writes an adapter that passes conformance.
- Add `--json` to `crosslayer replay` and `crosslayer diff-contracts`.
- Test that `crosslayer verify` names modified, missing and added bundle files, and document its exit codes.
- Add `crosslayer suite --fail-fast` to stop after the first unmet experiment and mark the rest skipped.
- Test that every subcommand exits 4 on a missing or malformed input file or bundle.
- Add `--json` to `crosslayer show` and `crosslayer verify`.
- Extend mypy checks to `core/artifacts`, `core/adapters` and `core/orchestrator`.
- Document a GitHub Actions job for running a suite in another repository's CI.
- Add `benchmarks/bench_scaling.py` to check that each rule kind scales linearly.
- Extend mypy checks to `core/contracts`.
- Add `crosslayer show` to summarize an existing run bundle without re-running it.
- Add a tutorial for writing, testing and running a first contract.
- Add mypy (strict untyped-def checks) for `core/telemetry` and `core/units.py`, with a CI step.
- Add the Phase 3 RV32I adapter for unmodified PicoRV32 under Icarus Verilog,
  with an assembler, reference ISA model, RVFI normalization, 10 contracts,
  seven injected faults, seeded random programs, and a simulator suite.
- Fix Icarus compile paths when a suite uses a relative output directory.
- Add a self-contained `report.html` to every run bundle with five-step
  navigation, contract search and filters, expandable evidence, and replay guidance.
- Add a `reorder` fault to the reference sensor pipeline simulator.
- Add the `pipeline.processing_order` contract, the `fault_reorder` experiment and its suite entry.

- Add seeded randomized tests for the expression validator.
- Add severity, boundary and contract version as properties on each JUnit test case.
- Add `--json` to `crosslayer lint` and `crosslayer test-contracts`.
- Add `exclusive: true` to the `response` rule so each response satisfies at most one trigger.
- Record per-stage timings in `timings.json` and show them in `report.md`.
- Add `crosslayer adapters --check` to run conformance checks on registered adapters.
- Add ruff (pyflakes rules only) to the dev extras and CI.
- Add `crosslayer replay` to re-run a bundle on any OS and compare config hash and fingerprint.
- Add docs on how CrossLayer is tested and how to extend it.
- Test that every subcommand's `--help` renders.
- Add optional `final` states to the `transitions` rule, with lint check CL008.
- Add CONTRIBUTING.md.
- Add this changelog.
- Add `crosslayer --version`.
- Add `crosslayer run --dry-run` to validate and print the plan without running.
- Test on Python 3.11 to 3.14 in CI and cache pip downloads.
- Tighten the README, roadmap, and docs; fix outdated notes on suites and `verify`.

## [0.1.0]

### Phase 1: verification core

- Verification core with a contract engine and reproducible run bundles.
- Fixes for defects found in the Phase 1 review.

### Phase 2: contract tooling and developer experience

- Contract tests: known-good and known-bad traces per contract.
- Contract linter with adapter event catalogs.
- JSON Schemas for contracts, experiments, and contract tests.
- Experiment suites with dependency ordering and expected verdicts.
- Contract versioning, per-owner changelogs, and change-aware comparison.
- `crosslayer new adapter` scaffolding.
- Every suite experiment is validated before any runs.
