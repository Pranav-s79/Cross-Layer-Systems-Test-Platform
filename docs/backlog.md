# Backlog

Small, self-contained improvements between roadmap phases. Each item should
fit in one commit with its tests. Larger work lives in [ROADMAP.md](../ROADMAP.md).

Work top to bottom and tick an item in the same commit that completes it. If
an item turns out to be already done or no longer sensible, strike it through
with a one-line reason and take the next one.

**Rules for every item**

* `python -m pytest` and the three reference commands from CI must pass:
  `crosslayer lint experiments/reference/suite.yaml --strict`,
  `crosslayer test-contracts crosslayer/integrations/sensor_pipeline/contract_tests.yaml --require-coverage`,
  `crosslayer suite experiments/reference/suite.yaml --out runs`.
* Regenerate schemas after any schema change: `crosslayer schema --write schemas`.
* No new runtime dependencies (`[project] dependencies`). Dev-only tools only
  where an item says so.
* `crosslayer/core` never imports `crosslayer/integrations`.
* Update the relevant page in `docs/` when behavior changes. Keep docs concise
  (short sentences, tables, no repetition) and the README short. Update
  `docs/testing.md` for a new kind of test and `docs/extending.md` for a new
  extension point.
* Numbers in docs come from runs made for that change, with the machine stated.

## Items

- [x] **CHANGELOG.md.** Keep a Changelog format. An `Unreleased` section plus
  a `0.1.0` section summarizing Phases 1 and 2 from the git history (nothing
  that is not in the history). From then on, each change adds a line under
  `Unreleased`.
- [x] **`crosslayer --version`.** Print the installed version via
  `importlib.metadata`. Test in `tests/test_cli.py`.
- [x] **CI: Python 3.12 and 3.14, pip cache.** Extend the test matrix in
  `.github/workflows/ci.yml` to 3.11–3.14 on both operating systems and enable
  `cache: pip` in `actions/setup-python`.
- [x] **`crosslayer run --dry-run`.** Call `ExperimentRunner.plan()` only and
  print what would run (adapter, mode, contracts, faults). Exit 0, or 4 on a
  config error. Test that no bundle directory is created.
- [x] **CONTRIBUTING.md.** Dev setup, running tests and the reference suite,
  regenerating schemas, adding an adapter (point to the scaffold), commit
  style. One line in the README docs table.
- [x] **`transitions`: optional `final` states.** At the end of the trace each
  group's last state must be in `final`; otherwise a violation at the group's
  last event. Loader, JSON Schema, lint (a `final` state unreachable from
  `initial` is an error), `docs/contract-language.md` (recommend pairing with
  `evidence` so a truncated log is INCONCLUSIVE), PASS and FAIL tests.
- [x] **Every subcommand's `--help` renders.** Parametrized test over the
  parser's subcommands; each exits 0 and mentions its own name.
- [x] **Cross-platform replay.** `replay.sh` needs a POSIX shell. Add
  `crosslayer replay BUNDLE [--out DIR]`: re-run the bundled
  `configuration.yaml`, then report whether the config hash and the functional
  fingerprint match the original. Mention it in `report.md` and
  `docs/run-bundle.md`. Test on a sensor-pipeline bundle.
- [x] **Ruff (pyflakes rules only).** Add `ruff` to the dev extras, select
  `F` and `E9` in `pyproject.toml`, fix what it reports, add a CI step. No
  formatting or import-order changes.
- [x] **`crosslayer adapters --check`.** Run `check_adapter_conformance` on each
  registered adapter, print problems, exit 1 if any.
- [x] **Per-stage timings.** Record monotonic durations of each runner stage
  (plan, build, execute, collect, normalize, evaluate, write) in
  `timings.json`, listed in the manifest and shown in `report.md`. Excluded
  from the functional fingerprint. Test that all stages are present and
  non-negative.
- [x] **`response`: optional `exclusive: true`.** Each response satisfies at
  most one trigger (first-in, first-out per correlation key). Default keeps
  current behavior. Update the "known limits" line in ROADMAP Phase 1, the
  schema, docs, and add tests (two triggers, one response).
- [x] **`--json` for `lint` and `test-contracts`.** Same style as
  `compare --json`. Tests parse the output.
- [x] **JUnit properties.** Add severity, boundary (`source -> destination`),
  and contract version as `<properties>` on each test case. Test by parsing
  the XML.
- [x] **Randomized tests for the expression validator.** Seeded `random`
  (no new dependency) builds small expressions, including disallowed syntax.
  Each must be rejected with `ExpressionError` at load time or evaluate
  without raising anything other than the documented errors.
- [x] **Reference fault `reorder`, part 1.** The consumer occasionally
  processes two queued packets out of order. Add the fault to `sim.py` and the
  adapter's `FaultSpec`s. With the fault off, output must stay byte-identical
  (the recorded fixtures still match); update the `sim.py` hash in
  `fixtures/README.md`.
- [x] **Reference fault `reorder`, part 2.** Find which contracts catch it. If
  none do, add one (for example processed sequence order) with contract tests.
  Add `experiments/reference/fault_reorder.yaml`, a suite entry, and extend
  `test_each_fault_trips_its_contracts`.
- [x] **Type-check `core/telemetry` and `core/units.py` with mypy.** Add mypy
  to the dev extras, config in `pyproject.toml`, fix findings, CI step for
  these paths only.
- [x] **Tutorial: your first contract.** `docs/tutorial.md`: add a contract to
  the reference pipeline, write its contract tests, lint, run, and read the
  report. Run every command in it before committing.
- [x] **`crosslayer show BUNDLE`.** Summarize an existing bundle from
  `contracts.json` and `manifest.json` (verdict, per-contract table, first
  violations) without re-running anything.
- [x] **Extend mypy to `core/contracts`.** Fix findings; keep behavior
  unchanged.
- [x] **Scaling benchmark.** `benchmarks/bench_scaling.py`: evaluate each rule
  kind at n and 4n events and print the time ratio, to catch a return of
  quadratic paths. A benchmark, not a test (timings are noisy on CI).
- [x] **Using CrossLayer in another repository's CI.** A GitHub Actions example
  in `docs/tooling.md` that runs a suite and publishes `junit.xml`.
- [x] **Extend mypy to `core/artifacts`, `core/adapters` and `core/orchestrator`.**
  Running mypy on them reports 4 errors (for example `junit.py:81` assigns an
  `int` to a `str` variable, `suite.py:294` calls `.upper()` on an optional
  verdict). Fix them and add the paths to `[tool.mypy] files`.
- [x] **`--json` for `show` and `verify`.** Every other reporting command has a
  machine-readable mode; these two print text only. Same style as `compare --json`.
  Tests parse the output.
- [x] **Test `crosslayer/cli.py` exit codes in one table.** Parametrized test
  that each subcommand returns the documented code for a missing file and a
  malformed config, so exit-code drift is caught in one place.
- [x] **Suite fail-fast option.** `crosslayer suite --fail-fast` stops after the
  first experiment whose verdict differs from its expectation and marks the
  rest as skipped in the suite summary. Test and document in `docs/tooling.md`.
- [x] **`crosslayer verify` on a tampered bundle.** Add tests that changing,
  deleting, or adding a file in a bundle makes `verify` exit non-zero and name
  the file; document the exit codes in `docs/run-bundle.md`.
- [x] **`--json` for `replay` and `diff-contracts`.** Every other reporting
  command now has a machine-readable mode; these two print text only.
- [x] **Test `crosslayer new`.** The test suite has no direct test of the CLI
  scaffold command; add one that scaffolds into a temp dir and runs
  `adapters --check`-style conformance on the result.
- [x] **Coverage in CI.** Add `pytest-cov` to the dev extras and report
  coverage for `crosslayer/core` in one CI job, so untested modules are
  visible. Report only; no threshold.
- [x] **Extend mypy to `crosslayer/cli.py`.** It is the largest module outside
  the checked paths; fix findings without changing behavior.
- [x] **Loader error-message tests.** `core/contracts/loader.py` raises many
  `ConfigError`s with locations; add a parametrized test that each names the
  offending key path so messages stay actionable.
- [x] **Extend mypy to the remaining `core` modules.** `core/schemas.py`,
  `core/errors.py` and `core/verdict.py` are outside `[tool.mypy] files`;
  `mypy crosslayer/core` reports no errors today. Add them so they stay clean.
- [x] **Test `core/artifacts/environment.py` directly.** No test file
  references it; cover the captured fields and their stability.
- [x] **Test the adapter registry directly.** No test references
  `core/adapters/registry.py`; cover lookup of an unknown adapter name and
  duplicate registration.
- [x] **Type-check the sensor-pipeline integration.** `mypy` reports two errors
  in `sim.py` (`crc8` called with a `bytearray`, `sys.stdout.reconfigure`).
  Fix them without changing simulator output; update the `sim.py` hash in
  `fixtures/README.md` and add the package to `[tool.mypy] files`.
- [x] **Direct tests for `core/contracts/selectors.py`.** Only two test files
  mention it; add parametrized cases for each selector form and its error
  messages.
- [x] **Direct tests for `core/adapters/conformance.py`.** Coverage is 84%
  (`pytest --cov=crosslayer`, Icarus not installed); the failure branches of
  `check_adapter_conformance` (lines 40-125) have no test that feeds it a broken adapter.
- [x] **`crosslayer run --set key=value`.** Override experiment `parameters`
  from the command line (repeatable; values parsed as YAML scalars, dotted keys
  for nesting). The override is recorded in the bundle's `configuration.yaml`
  and config hash, so `replay` reproduces it. Unknown keys still fail plan.
- [x] **`crosslayer suite --only ID[,ID...]`.** Run a subset of a suite plus
  the experiments they depend on (transitively), reporting the rest as
  `skipped`; sweep ids accept the base id (`random_programs`) or one seed
  (`random_programs@3`).
- [x] **Compressed log inputs for textlog.** Accept `.gz` inputs (stdlib
  `gzip`): decompress into `raw_artifacts/` under the uncompressed name so
  evidence line references stay valid; record both SHA-256 values.
- [x] **Multi-line log records for textlog.** An optional profile key
  `continuation: <regex>` appends matching lines to the previous record
  (stack traces, wrapped messages); the event keeps the first line's number
  and records how many lines it spans. Document it in `log-analysis.md`.
- [x] **`crosslayer export BUNDLE`.** Write one `.zip` with the bundle and a
  short README (verdict, top hypotheses, how to verify and replay);
  `crosslayer verify` accepts the zip directly.
- [x] **`crosslayer index prune`.** The run index only
  grows. Add `crosslayer index prune --keep-last N [--experiment NAME]` that
  deletes the runs beyond the newest N per experiment and seed (with their
  contract results and hypotheses), and `--dry-run` to list what would go.
  Bundles on disk are never touched. Tests: counts before and after, the
  dry run changes nothing, history and regressions still work afterwards.
  Document in `docs/run-index.md`.
- [x] **`crosslayer show --contract ID`.** Print one contract's full result
  from a bundle: severity, owner, boundary, every finding with its evidence
  lines resolved to the raw log text (or the trace event), without opening
  `contracts.json` by hand. Text and `--json`; an unknown id fails with the
  list of ids in the bundle. Tests on a failing sensor-pipeline bundle and a
  textlog bundle; document in `docs/run-bundle.md`.
- [x] **`crosslayer suite --junit PATH`.** Write one JUnit file for a whole
  suite, one test suite per experiment (reusing the per-bundle JUnit writer),
  so a CI system shows every experiment's contracts in one report; skipped
  experiments are `<skipped>`. Test by parsing the XML for a suite with a
  skipped entry; update the CI example in `docs/tooling.md`.
- [x] **`crosslayer compare --explain`.**
  `compare` reports that verdicts differ; add `--explain` to print, for each
  contract whose result changed, the first finding in each bundle with its
  resolved evidence lines side by side (reuse the `show --contract`
  resolver). Text and `--json`. Tests: a passing and a faulted sensor-pipeline
  bundle, and a textlog pair; document in `docs/run-bundle.md`.
- [x] **`crosslayer index import-suite DIR`.** Add every bundle under a
  suite output directory (found by `manifest.json`) to the run index in one
  command, skipping bundles already recorded and reporting counts
  (added, skipped, unreadable). Unreadable or tampered bundles are listed, not
  fatal. Tests: a suite output with a corrupt bundle; idempotent re-run;
  document in `docs/run-index.md`.
- [x] **`crosslayer suite --since-ref GIT_REF`.** Run only the experiments
  whose adapter, contract, fixture, or config files changed since a git ref
  (plus their dependencies), reporting the rest as `skipped`, so CI on a
  large repository stays fast. Uses `git diff --name-only` through
  `subprocess`; a missing git or unknown ref fails with a clear config
  error. Tests with a temporary git repository; document in `docs/tooling.md`.
- [x] **`crosslayer metrics BUNDLE`.** Print a bundle's verdicts and
  numbers in the Prometheus text exposition format (verdict as 0/1 per
  contract, violation count, stage durations, top localization probability,
  all labeled with experiment, seed, and config hash), and `--out FILE` for a
  node-exporter textfile collector. Stdlib only; metric and label names
  validated. First step of Phase 14 (metrics export). Tests: parse the output
  for a passing and a faulted bundle, label escaping, unknown bundle exits 4;
  document in `docs/tooling.md`.
- [x] **`crosslayer run --fail-on SEVERITY`.** Today any contract failure
  changes the exit code; add a threshold so CI can fail only on failures at or
  above a severity (`minor`, `major`, `critical`, as defined in the
  contract language), while lower ones still appear in the report.
  Same flag on `suite`. Unknown severities fail at parse time naming the
  valid ones. Tests: exit code per threshold on a bundle with mixed-severity
  failures; document in `docs/tooling.md`.
- [x] **`crosslayer index export --csv`.** Write the run index tables
  (runs, contract results, hypotheses) as CSV files in a directory so results
  can be opened in a spreadsheet or notebook without SQLite. Stdlib `csv`;
  one file per table with a header row; fields containing commas, quotes,
  and newlines round-trip. Tests: row counts match the index, a quoted field
  round-trips, empty index writes headers only; document in
  `docs/run-index.md`.
- [x] **`crosslayer index query --sql`.** Run a read-only SQL query against
  the run index and print the rows as a table, `--json`, or `--csv`, so ad-hoc
  questions need no separate SQLite client. Open the database read-only
  (`mode=ro` URI) and reject anything but a single `SELECT`/`WITH` statement
  with a clear error; document the table and column names in
  `docs/run-index.md`. Tests: a join over runs and contract results, a write
  statement rejected and the index unchanged, a missing index exits 4.
- [x] **`crosslayer suite --retries N`.** Re-run an experiment whose verdict
  differs from its expectation up to N more times, and report it as `flaky`
  (not failed) in the summary when a later attempt matches; every attempt
  keeps its own bundle. Default 0 keeps current behavior. Tests: a simulated
  nondeterministic adapter that fails once then passes, and one that always
  fails; document in `docs/tooling.md` next to `--fail-fast`.
- [x] **`crosslayer lint --fix-suggestions`.** For each lint finding that has
  an obvious mechanical remedy (an unused `final` state, an unknown contract
  id close to a real one, a missing `evidence` pairing), print a one-line
  suggested change after the message, without editing files. Text and
  `--json` (`suggestion` field). Tests: each suggestion kind, and no
  suggestion when there is no confident remedy; document in
  `docs/contract-language.md`.
- [x] **`crosslayer suite --list`.** Print a suite's plan without running
  anything: each experiment id (sweeps expanded to `id@seed`), its adapter,
  dependencies, and expected verdict, in execution order, as text and
  `--json`. Combine with `--only` and `--since-ref` so a user can preview what
  those filters would select. Unknown suite files exit 4. Tests: a suite with
  a dependency and a seed sweep, `--only` narrowing the list, and that no
  bundle directory is created; document in `docs/tooling.md`.
- [x] **`crosslayer index verify`.** The index records bundle paths, but
  bundles can be moved or edited after indexing. Add `crosslayer index verify`
  that checks each indexed run's bundle still exists and passes the manifest
  hash check, lists missing and tampered runs, exits 1 if any, and with
  `--forget` removes those runs from the index (never touching bundles on
  disk). Text and `--json`. Tests: an intact index, a deleted bundle, a
  modified file, and `--forget` followed by a clean verify; document in
  `docs/run-index.md`.
- [x] **`crosslayer metrics --index`.** Phase 14 asks for verdicts and KPIs
  exported as metrics. Extend `metrics` so `--index [PATH]` prints
  Prometheus text for the latest run of every experiment in the run index
  (verdict per contract, violation count, top localization probability,
  flaky-contract count), with the same labels and validation as the
  single-bundle form and `--out FILE` for a textfile collector. Tests: two
  experiments with one rerun (only the latest appears), label escaping, an
  empty index prints no samples and exits 0, a missing index exits 4;
  document in `docs/tooling.md`.
- [x] **`crosslayer regressions --json` and `--fail-on`.** The dashboard and
  `regressions` text output are for people; CI needs a machine-readable mode.
  Add `--json` (same fields as the text report: experiment, kind, first run
  where it appeared, old and new values) and `--kind KIND[,KIND...]` to limit
  the exit code to selected regression kinds (verdict flip, new failing
  contract, timing). Unknown kinds fail at parse time naming the valid ones.
  Tests: a flip and a timing change reported as JSON, `--kind` narrowing the
  exit code, an empty index; document in `docs/run-index.md`.
- [x] **`crosslayer show --diagnosis`.** `diagnose` writes its trail to
  `<bundle>.diagnosis/`, but `show` ignores it. When the directory exists,
  print the actions run, the probability before and after each, and the final
  suspect, in text and `--json`; without it, say nothing new. Tests: a bundle
  with a diagnosis trail and one without; document in `docs/run-bundle.md`.
- [x] **`crosslayer index query --named NAME`.** Ship a few vetted read-only
  queries (`slowest-stages`, `flaky-by-owner`, `unlocalized-failures`) as
  named presets over the run index so users need not write SQL, listed by
  `index query --list`. Each runs through the existing read-only path. Tests:
  every preset executes on an indexed suite output and returns the documented
  columns; an unknown name fails with the list of names; document the
  presets in `docs/run-index.md`.
- [x] **`crosslayer check --json`.** `check` is the only validation command
  without machine-readable output (`lint`, `test-contracts` and `compare` have
  it). Print one document with each file, its kind (contract or experiment),
  `ok`, and the error message naming the offending field; exit codes are
  unchanged. Tests: a valid file, an invalid contract, and an invalid
  experiment; document in `docs/contract-language.md`.
- [x] **`crosslayer history --since DATE` and `--verdict V`.** `index runs`
  filters by date and verdict, but `history` can only be limited by count. Add
  both filters (ISO date; `PASS|FAIL|INCONCLUSIVE`) with errors that name the
  bad value. Tests: each filter alone and combined, a malformed date, and an
  empty result; document in `docs/run-index.md`.
- [x] **`crosslayer dashboard --json`.** Besides the HTML page, write the
  dashboard's underlying data (suite health over time, per-owner failures,
  flaky list, localization accuracy) as JSON to stdout so CI can post it to
  other tools. The HTML and JSON must come from the same data structure. Tests:
  parse the JSON on an indexed suite output and compare key counts with the
  HTML; an empty index gives empty lists, not an error; document in
  `docs/run-index.md`.
- [x] **`crosslayer flaky --json`.** `flaky` lists contracts whose verdict
  differs between runs of the same configuration, as text only; every other
  index report has a machine-readable mode. Add `--json` with one object per
  finding (contract, experiment, config hash, verdict counts, first and last
  run where each verdict appeared), sharing the data structure with the text
  output and the dashboard's flaky list. An empty result prints an empty list
  and exits as today. Tests: a flaky contract across two runs of one config
  hash, a seed sweep compared per seed, an empty index; document in
  `docs/run-index.md`.
- [x] **`crosslayer suite --summary-json PATH`.** The suite summary is printed
  as text; CI jobs that post results elsewhere must scrape it. Write one JSON
  file with, per experiment id (sweeps as `id@seed`), the verdict, the
  expected verdict, status (`ok`, `failed`, `flaky`, `skipped`), the bundle
  path, and the wall-clock seconds, plus totals. It reflects `--only`,
  `--since-ref`, `--fail-fast` and `--retries` exactly as the text summary
  does. Tests: a suite with a skipped entry and a failing expectation, parse
  the file and compare with the text summary; an unwritable path exits 4
  before anything runs; document in `docs/tooling.md`.
- [x] **`crosslayer export --check`.** Add a way to confirm an exported zip is
  intact without extracting it by hand: `crosslayer verify` already accepts a
  zip, so make `export` end by re-verifying the file it just wrote and exit 1
  (removing the partial zip) if verification fails, and add `--no-verify` to
  skip that step for very large bundles. Tests: a normal export verifies, a
  simulated write corruption (monkeypatched writer) removes the zip and exits
  1, `--no-verify` skips the check; document in `docs/run-bundle.md`.
- [x] **`crosslayer run --json`.** `run` prints a text summary and every
  other reporting command has a machine-readable mode. Add `--json` that
  prints one document on stdout: experiment, seed, config hash, functional
  fingerprint, bundle path, overall verdict, and per-contract id, verdict,
  severity, and violation count, plus the top localization hypothesis when
  one exists. Nothing else goes to stdout (progress goes to stderr); exit
  codes and `--fail-on` are unchanged. Tests: a passing and a faulted
  sensor-pipeline run parsed as JSON, `--json` combined with `--dry-run`
  (prints the plan as JSON), a config error still exits 4 with the message on
  stderr; document in `docs/tooling.md`.
- [x] **`crosslayer index summary`.** Answering "how healthy is the index"
  needs several queries. Add `crosslayer index summary [--json]` that prints
  run count, experiment count, date range, verdict counts, bundles that no
  longer exist on disk (a plain existence check, no hashing), and the ten
  contracts with the most FAIL verdicts. A missing index exits 4; an empty
  index prints zeros. Tests: an indexed suite output with one deleted bundle,
  an empty index, JSON keys match the text; document in `docs/run-index.md`.
- [x] **`crosslayer contracts list FILE...`.** Contract files are only
  readable as YAML. Add a command that loads one or more contract files and
  prints a table of id, kind, severity, owner, boundary (`source ->
  destination`), and version, sorted by file then id, with `--json`, and
  `--owner NAME` and `--severity S` filters. Load errors name the file and
  key path and exit 4. Tests: the sensor-pipeline contracts and a textlog
  contract file, each filter alone and combined, a malformed file, an empty
  filter result; document in `docs/contract-language.md`.
- [x] **`crosslayer suite --summary-md PATH`.** CI systems show Markdown
  (GitHub step summaries, pull request comments) but the suite summary is
  plain text. Write a Markdown table with one row per experiment id (sweeps as
  `id@seed`): status, verdict, expected verdict, failing contract ids, and the
  top localization hypothesis, plus a totals line. It reflects `--only`,
  `--since-ref`, `--fail-fast` and `--retries` as `--summary-json` does, and
  escapes pipe characters in cell text. An unwritable path exits 4 before
  anything runs. Tests: a suite with a skipped entry and a failing
  expectation (parse the table rows), pipe escaping, unwritable path;
  document with a step-summary example in `docs/tooling.md`.
- [x] **`crosslayer contracts show ID FILE...`.** `contracts list` gives one
  row per contract, but reading a contract's full definition still means
  opening YAML. Print one contract's resolved definition: description,
  severity, owner, boundary, version, rule kind and its parameters, evidence
  settings, and the file and line it comes from. Text and `--json`. An unknown
  id exits 4 and lists the ids found; an id defined in two files exits 4 and
  names both. Tests: a sensor-pipeline contract and a textlog contract, an
  unknown id, a duplicate id; document in `docs/contract-language.md`.
- [x] **`crosslayer run --watch`.** Contract authoring is a loop of edit, run,
  read. Add `--watch` that runs the experiment, then polls (stdlib, 1 s
  interval) the experiment file, its contract files, and its fixture inputs,
  and re-runs into a new bundle when a file's mtime or hash changes, printing
  one summary line per run and the verdicts that changed since the previous
  one. Ctrl-C exits with the last run's code. A config error mid-watch prints
  the message and keeps watching. Not combinable with `--json`. Tests: drive
  the loop with an injected poller and a fake clock (no sleeping): an edit
  triggers one re-run, no edit triggers none, a broken edit then a fixed one
  recovers; document in `docs/tutorial.md` and `docs/tooling.md`.
- [x] **`crosslayer contracts unused`.** A contract that never sees a
  matching event passes vacuously, and nobody notices. Add
  `crosslayer contracts unused BUNDLE FILE...`: for each contract in the files,
  count how many events of the bundle its rule selects (trigger, scope, or
  watched event types), and list the contracts that selected none, with id,
  owner and file:line. Text and `--json`; exit 1 when any are listed, 0 when
  none, 4 for an unreadable bundle or file. Tests: a sensor-pipeline bundle
  with one contract that watches an event type the run never emitted, a
  fully exercised set, a missing bundle; document in
  `docs/contract-language.md` and `docs/tooling.md`.
- [x] **`crosslayer compare --fail-on-change`.** `compare` prints differences
  but always exits 0, so CI cannot gate on "candidate behaves like baseline".
  Add `--fail-on-change[=verdict|any]`: exit 1 when any contract's verdict
  differs (`verdict`, the default) or when the verdict, violation counts, or
  functional fingerprint differ (`any`). Without the flag nothing changes.
  Tests: identical bundles exit 0, a faulted candidate exits 1 under both
  modes, a fingerprint-only difference exits 0 under `verdict` and 1 under
  `any`, `--json` gains a `changed` boolean; document in `docs/tooling.md`.
- ~~**`crosslayer run --set KEY=VALUE`.**~~ Already done (see the ticked `run --set key=value` item above).
- [x] **`crosslayer verify` on many bundles.** `verify` takes exactly one
  bundle, so checking a suite output (100+ bundles in CI) needs a shell loop
  and loses the per-bundle result. Accept several bundle paths and
  directories (every bundle found under a directory, as `index add` does),
  print one line per bundle plus a total, and exit 1 if any bundle fails
  verification, 4 if a path is unreadable. `--json` prints one document with
  a `bundles` list and an `ok` boolean; a single bundle keeps today's output.
  Tests: a directory of good bundles exits 0, one tampered bundle among them
  exits 1 and is named, a missing path exits 4, a single-bundle call is
  unchanged; document in `docs/tooling.md`.
- [x] **`crosslayer test-contracts --junit PATH`.** `suite --junit` already
  feeds CI test reports, but contract tests (known-good and known-bad traces)
  only print text or `--json`. Write one JUnit XML file with a test case per
  contract test, named `contract_id::test_name`, with a failure element
  carrying the expected vs actual verdict, and the contract's owner and
  severity as properties (same style as the suite JUnit). Tests: an
  all-passing file, one failing known-bad case produces a `<failure>`, the
  XML parses with `xml.etree`, `--junit` combines with `--json`; document in
  `docs/tooling.md` and the CI example in `docs/testing.md`.
- [x] **`crosslayer diff-contracts --fail-on-loosened`.** `diff-contracts`
  reports changes but always exits 0, so a pull request that deletes a
  contract or relaxes a threshold passes CI silently. With the flag, exit 1
  when the new file removes a contract, lowers its severity, widens a numeric
  threshold or latency bound, or adds a `when` clause (dropping one tightens), and list each such
  change under a `loosened` key in `--json`. Tightening and additions exit 0.
  Tests: one case per loosening kind, one case per tightening kind, rename
  handling stays as in the existing diff; document in
  `docs/contract-language.md` and `docs/tooling.md`.

- [x] **`crosslayer replay --all DIR`.** `replay` re-runs one bundle, so
  checking that a whole `runs/` directory is reproducible means a shell loop.
  With `--all`, replay every bundle found under DIR (a directory containing
  `manifest.json`), print one line per bundle (config hash and fingerprint
  match or differ) and a total, and exit 1 if any bundle differs, 4 if DIR has
  no bundles. `--json` lists `bundles` with `ok`. Tests: two matching
  sensor-pipeline bundles exit 0, one with an edited `configuration.yaml`
  exits 1, an empty directory exits 4; document in `docs/run-bundle.md` and
  `docs/tooling.md`.
- [x] **`crosslayer schema --check DIR`.** `schema --write DIR` regenerates the
  JSON Schemas, but only the drift test tells a contributor that the committed
  copies are stale. Add `--check DIR`: compare each generated schema with the
  file in DIR, print the names of missing or differing files, and exit 1 if
  any, else 0. Tests: a freshly written directory passes, an edited schema and
  a deleted schema each exit 1 and are named; mention it in CONTRIBUTING.md
  next to the `--write` step.
- [x] **`crosslayer lint --min-level error|warning|info`.** `lint` prints every
  finding, so a team adopting contracts gradually cannot start by gating on
  errors only. Add `--min-level` (default `info`) that hides lower findings
  from the text and `--json` output and from the `--strict` exit decision.
  Tests: a file with one error and one warning under each level; `--strict`
  with `--min-level error` exits 0 when only warnings remain; document in
  `docs/tooling.md`.
- [x] **`crosslayer run --junit PATH`.** `suite` and `test-contracts` write
  JUnit XML for CI dashboards, but a single `run` cannot. Add `--junit PATH`
  that writes one `<testcase>` per contract result (classname = experiment
  name, name = contract id); FAIL becomes `<failure>` carrying the first
  violation, INCONCLUSIVE and SKIPPED become `<skipped>`. Reuse the writer
  `suite --junit` uses. Tests: a passing and a failing reference run parse as
  valid XML with the expected counts; the exit code is unchanged by the flag;
  document in `docs/tooling.md`.
- [x] **`crosslayer mutate --junit PATH`.** A CI job that gates on mutation
  score gets only an exit code today. Add `--junit PATH` with one
  `<testcase>` per mutant (name = mutant id): killed mutants pass, survivors
  are `<failure>` naming the mutant, and errored mutants are `<error>`.
  Tests: a small campaign with one survivor produces exactly one failure;
  `--min-score` still decides the exit code; document in `docs/tooling.md`.
- [x] **`crosslayer index runs --contract ID`.** `history` follows one
  contract, but `index runs` cannot answer "which runs evaluated this
  contract and failed it". Add `--contract ID` (repeatable, any match) that
  keeps only runs with a result for that id, combinable with `--verdict`
  applied to the contract's own result when `--contract` is given. Reject an
  id the index has never seen with exit 4 and a message naming it. Tests:
  filter by contract, by contract plus verdict, unknown id, and the `--json`
  output; document in `docs/tooling.md`.
- [ ] **`crosslayer regressions --junit PATH`.** `run`, `suite`, `mutate` and
  `test-contracts` write JUnit XML, but `regressions` (exit 1 on a regression)
  only prints text or JSON, so CI cannot show each regression as a failed test.
  Add `--junit PATH` with one `<testcase>` per experiment compared (name = the
  experiment): a regression is a `<failure>` whose message names the kind
  (verdict flip, newly failing contract, timing, violation time) and the first
  run where it appeared; an experiment with no regression passes. The exit
  code is unchanged. Tests: one regressed and one clean experiment give
  exactly one failure, `--kind` filtering is reflected, an unwritable path
  exits 4 naming it; document in `docs/tooling.md`.
- [ ] **`crosslayer requirements --fail-on unproven`.** `requirements` prints
  which requirements have contracts and passing runs, but always exits 0, so a
  release gate cannot require traceability. Add `--fail-on
  uncovered|unproven` (default: never fail): `uncovered` exits 1 if any
  requirement has no contract, `unproven` also exits 1 if any has no passing
  run in `--runs`. Print the offending requirement ids on stderr; reject an
  unknown level with a message listing the choices. Tests: all three levels on
  a fixture with one uncovered and one unproven requirement, `--json` still
  prints the full document, no `--runs` with `unproven` is an error naming
  the flag; document in `docs/tooling.md`.
- [ ] **`crosslayer triage --fail-on-new`.** `triage --new-since DATE` lists
  failure groups first seen on or after a date, but a nightly job cannot turn
  that into a signal. Add `--fail-on-new`, which requires `--new-since` (a
  message naming both flags otherwise) and exits 1 when at least one new group
  exists, printing each new group's id and size on stderr. Output on stdout is
  unchanged. Tests: no new groups exits 0, a new group exits 1 and is named,
  `--fail-on-new` without `--new-since` is a usage error, `--json` combined
  with the flag keeps the document intact; document in `docs/tooling.md`.

Coverage-only items below are lower priority: take them only when no
capability item above is open, and prefer folding such tests into a feature.

- [x] **Test `core/orchestrator/experiment.py` config errors.** Coverage is 87%;
  add parametrized cases for the uncovered `ConfigError` paths, asserting each
  message names the offending key.
- [x] **Test `core/orchestrator/process.py` failure paths.** Coverage is 90%;
  cover a command that exits non-zero, times out, or is missing.
- [x] **Test `python -m crosslayer`.** `crosslayer/__main__.py` is at 0%
  coverage; add a subprocess test that `python -m crosslayer --version` exits 0.
- [x] **Test `rv32i/simcache.py` misses.** Coverage is 87%; cover a corrupt or
  unreadable cache entry and `CROSSLAYER_CACHE_DIR=off`, without needing Icarus.

When the list runs out, review the code for bugs, missing tests, unclear
error messages, or documentation gaps, and add five new items here with a
one-line reason each.
