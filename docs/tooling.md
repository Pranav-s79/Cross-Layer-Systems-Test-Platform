# Contract tooling

Tools for writing and maintaining contracts. None of them need a running system.

## Contract tests

A contract never seen to fail is untested. Contract tests give each contract
traces it must pass and traces it must fail:

```yaml
schema_version: 1
adapter: sensor_pipeline          # use this adapter's contracts
contracts: [extra_contracts.yaml] # and/or contract files
cases:
  - name: a packet that silently disappears is a violation
    contract: pipeline.rx_accounted
    expect: fail                  # pass | fail | inconclusive | skipped | error
    expect_violations: 1          # optional
    events:
      - {t_us: 0, type: system.boot, subsystem: sys}
      - {t_us: 10, type: packet.received, subsystem: sensor_rx, ids: {packet: 1}}
      - {t_us: 9000, type: system.halt, subsystem: sys}
  - name: recorded silent-drop run
    contract: pipeline.rx_accounted
    expect: fail
    trace: fixtures/silent_drop_40.jsonl   # normalized_events.jsonl from a run bundle
```

* **Inline events:** one of `t_ns`/`t_us`/`t_ms` (converted exactly), `type`,
  and optional `subsystem`, `source`, `severity`, `ids`, `attrs`.
* **Recorded traces** come from a bundle, so a real failure can become a
  permanent test.
* Cases run the whole contract (precondition and evidence included).

```sh
crosslayer test-contracts path/to/contract_tests.yaml --require-coverage
```

Add `--json` for one JSON document (`passed`, `failed_cases`, per-file `cases`
and `coverage`) instead of text. Exit codes are unchanged.

`--junit PATH` also writes one JUnit XML file: a `<testsuite>` per contract test
file and a test case per contract test, named `contract_id::test name`, with the
contract's `owner` and `severity` as properties. A case that missed its expected
verdict (or violation count) is a `<failure>` with `expected X, got Y`. A
directory or unwritable `PATH` exits 4 before any test runs.

A contract is **covered** when it has a passing `pass` case and a passing
`fail` case. The reference adapter has 27 cases covering all 9 contracts, and
a test confirms they catch deliberately weakened contracts.

## Linting

```sh
crosslayer lint experiments/reference/*.yaml --strict      # experiments
crosslayer lint contracts.yaml --adapter sensor_pipeline   # contract file + adapter
```

`--min-level error|warning|info` (default `info`) hides findings below that
level from the text and `--json` output and from the `--strict` exit decision,
so a team adopting contracts gradually can gate on errors first:
`--strict --min-level error` exits 0 while only warnings remain. Errors always
fail the run.

`--json` prints `passed` and per-target `findings` (`code`, `level`,
`contract_id`, `message`) instead of text.

`--fix-suggestions` adds a `fix:` line under findings with an obvious remedy
and a `suggestion` field in `--json` (files are never edited):

| Code | Suggestion |
|---|---|
| CL001 | the declared subsystem the name is closest to |
| CL002 | set `on_fail: fail_run`, or lower `severity` |
| CL006 | add `within_ms`, or an `evidence` selector for an end-of-run event |
| CL008 | remove the state from `final`, or add a transition into it |
| CL010 | the catalog event type a misspelled pattern is closest to |
| CL011 | the attribute or correlation id the key is closest to |

Name suggestions need a close, unambiguous match (similarity of at least 0.8
and clearly better than the runner-up); otherwise there is none.

| Code | Level | Finding |
|---|---|---|
| CL001 | error | endpoint is not a declared subsystem |
| CL002 | warning | `critical` with `on_fail: warn` can never fail the run |
| CL003 | warning | state unreachable from `initial` |
| CL004 | info | no `initial` states, so the first state is unchecked |
| CL005 | info | too few samples: below 100, nearest-rank p99 *is* the max |
| CL006 | warning | response rule with no deadline and no end-of-run evidence |
| CL007 | warning | deadline not shorter than the run timeout |
| CL008 | error | a `final` state is unreachable from `initial` |
| CL010 | error | selector matches no event type the adapter emits |
| CL011 | error | a needed attribute or id never appears on matched events |
| CL012 | warning | that key is missing on *some* matched event types |

Exit 1 on any error, or any warning with `--strict`.

**Event catalogs.** CL010–CL012 use the adapter's optional `event_catalog()`:
each event type with its subsystems, attribute keys, and ids.
`check_events_against_catalog` in the adapter's tests keeps the catalog
honest against real output.

## Editor support (JSON Schema)

```sh
crosslayer schema contracts            # print one schema
crosslayer schema --write schemas/     # regenerate the checked-in copies
crosslayer schema --check schemas/     # exit 1 if any copy is missing or stale
```

With the YAML language server (for example Red Hat YAML in VS Code), add this
first line for validation and autocomplete:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/Pranav-s79/Cross-Layer-Systems-Test-Platform/main/schemas/contracts.schema.json
```

`rv32i-core-profile` covers `core.yaml` files ([profiles](rtl-verification.md#core-profiles)).
The Python loaders stay authoritative and check more than a schema can.
Tests keep the schemas **no stricter** than the loaders, so the editor never
flags a file CrossLayer accepts.

## Experiment suites

```yaml
schema_version: 1
name: reference
experiments:
  - id: baseline
    path: baseline.yaml
  - id: silent_drop
    path: fault_silent_drop.yaml
    expect: fail                   # default: pass
    depends_on: [baseline]
  - id: random_programs
    path: random_programs.yaml
    seeds: {count: 20}             # or a list: [1, 2, 3]
    depends_on: [baseline]
```

```sh
crosslayer suite experiments/reference/suite.yaml --out runs
```

* An experiment **meets** its expectation when its verdict equals `expect`.
* `expect_contracts: [ID, ...]` on an entry with `expect: fail` names contracts
  that must be among the FAILs. Without it, any failure counts as detecting the
  fault; with it, failing only an unrelated contract is a miss. An id the
  experiment does not evaluate is a configuration error.
* If a dependency isn't met, the experiment is **blocked** (transitively). A
  fault result means nothing if the baseline already fails.
* Order is a topological sort; ties go to file order. Cycles are rejected
  with the cycle named (`a -> b -> c -> a`).
* Every experiment is validated before any runs.
* `seeds` makes an entry a **sweep**: one run per seed, ids `<id>@<seed>`
  (at most 1,000 seeds), each of which must meet `expect`. Depending on a
  sweep means every seed of it, except between two sweeps over the same
  seeds, where seed *n* depends only on seed *n*. If runs report coverage
  bins (`stats.coverage` in `normalization.json`, `{group: {bin: hits}}`
  with zero-hit bins listed), the report sums them per sweep and lists the
  bins no seed hit; `summary.json` has the totals under `sweeps`.
* `-j N` (`--jobs`, or `-j auto` for every CPU) runs up to N experiments at
  once, in worker processes, each as soon as everything it depends on has
  finished. Reports keep the sequential order, so output does not depend on
  `-j`. With `--fail-fast`, nothing new starts after a miss; runs already
  going finish.
* `--shard I/N` runs one of N parts, for N machines, and `crosslayer merge`
  combines them. `crosslayer submit` and `crosslayer worker` run a suite from a
  queue instead ([distributed.md](distributed.md)).
* `resources: {bench: 1}` on an entry names what it occupies while it runs.
  With `-j`, entries that share a resource take turns: together they never use
  more of it than the largest of them needs alone. `labels` are for queue workers.
* `--fail-on SEVERITY` (`critical`, `major`, `minor`): an experiment that
  expects PASS and got FAIL still counts as met if every failing contract is
  below that severity (see `run --fail-on` below). Experiments that expect a
  fault are judged as before. The summary shows the adjusted verdict; the bundle keeps the real one.
* `--fail-fast` stops after the first experiment that misses its expectation.
  The rest are marked `skipped` (not run) in the summary, report and JUnit.
* `--retries N` (0 to 20, default 0) re-runs an experiment that misses its
  expectation up to N more times, stopping at the first run that meets it.
  One that meets it only on a retry has status `flaky`: it counts as passed,
  does not block what depends on it, and does not trigger `--fail-fast`;
  `unmet` means every attempt missed. Every attempt keeps its own bundle;
  the entry's bundle is the last one, and `summary.json` lists all of them
  under `attempts`. `--fail-on` is applied to each attempt. Retries hide
  nothing: `flaky` is counted in the summary, report and JUnit properties
  (`attempts`), so a flaky experiment is visible and should be fixed.
* `--only ID[,ID...]` (repeatable) runs the named experiments and everything
  they depend on, transitively. A sweep's id selects every seed; `id@3` one
  seed. The rest are `skipped` (reason `not selected`) and do not fail the
  suite; an unknown id is a configuration error (exit 4) listing the valid
  ones. Only the selected experiments are validated before the run;
  `summary.json` records `only`, and each entry a `skip_reason`.
* `--since-ref GIT_REF` runs only the experiments a change since that ref can
  affect, plus what they depend on; the rest are `skipped` (reason
  `not selected`) and do not fail the suite. The change is the working tree
  against `GIT_REF` (`git diff`, including deletions) plus untracked files.
  An experiment is affected when it changes its own file, a `contracts` file,
  an `inputs` file, or anything in the directory of its adapter's source; a
  change to the suite file or to `crosslayer/core` affects all. Files opened
  through `parameters` are not tracked, so list them under `inputs`; an adapter
  whose source cannot be located is always run. Not combinable with `--only`.
  A missing `git`, a directory outside a repository, or an unknown ref is a
  configuration error (exit 4). `summary.json` records `since_ref`.
* `--list` prints the plan and runs nothing (no output directory is created):
  each experiment in execution order, sweeps expanded to `id@seed`, with its
  adapter, expected verdict, and dependencies. With `--only` or `--since-ref`
  it marks each entry `run` or `skip` and counts what would run, so the
  selection can be previewed. `--json` (only with `--list`) prints the same
  data: `suite`, `total`, `selected`, `only`, `since_ref`, and `experiments`
  (`id`, `sweep`, `seed`, `experiment`, `adapter`, `expect`, `depends_on`,
  `selected`). Experiments are not planned, so adapter or contract errors are
  found by `lint` or a real run. `--list` with `--junit` is a configuration
  error (exit 4).
* `--junit PATH` also writes one JUnit file for the whole suite: a
  `<testsuite>` per experiment holding its contract cases (from the bundle's
  `junit.xml`) and an `expectation` case that fails when the verdict missed
  `expect`. When an experiment met a non-PASS expectation, its failing
  contract cases become skips, so a fault experiment does not turn the report
  red. Blocked and skipped experiments are one `<skipped>` case. Parent
  directories are created; a directory path is a configuration error (exit 4).
* `--summary-json PATH` also writes the suite summary as JSON for CI jobs that
  post results elsewhere. `experiments` has one row per entry in execution
  order (sweeps as `id@seed`): `id`, `verdict` (null if it never ran),
  `expect`, `status`, `bundle` (path, or null), and `seconds` (wall clock over
  every attempt; 0 if it never ran). `status` is `ok` (met), `failed` (missed
  or blocked by one that did), `flaky` (met on a retry), or `skipped`
  (`--only`, `--since-ref`, `--fail-fast`). `totals` counts each status and
  gives the suite's wall-clock `seconds`; `passed`, `only`, and `since_ref`
  mirror the run. Parent directories are created; a directory or an
  unwritable path is a configuration error (exit 4) raised before anything
  runs, and `--list` with `--summary-json` is one too.
* `--summary-md PATH` also writes the summary as a Markdown table for CI step
  summaries and pull request comments: one row per entry (sweeps as
  `id@seed`) with status (as in `--summary-json`), verdict, expected verdict,
  failing contract ids and the top localization hypothesis
  (`subsystem / interface (probability)`), then a totals line. Entries that
  never ran show `-`; pipes in cell text are escaped. It follows `--only`,
  `--since-ref`, `--fail-fast` and `--retries`. Path errors and `--list` are
  configuration errors (exit 4), as for `--summary-json`. In GitHub Actions:

  ```yaml
  - run: crosslayer suite experiments/suite.yaml --out runs --summary-md summary.md
  - if: always()
    run: cat summary.md >> "$GITHUB_STEP_SUMMARY"
  ```
* Output: `runs/suite-<name>-<time>/` with `summary.json`, `report.md`,
  `junit.xml`, and each run's bundle. Exit 0 only if every experiment met its
  expectation.

## Waivers

A waiver file lists contract failures you know about and accept for a while, a
flaky contract included.

```yaml
schema_version: 1
waivers:
  - contract: pipeline.latency_p99     # exact id
    experiment: "sensor-*"             # optional shell pattern over experiment names
    reason: "Slow DMA on rev B boards, FW-1234"
    approver: "j.doe"
    expires: 2027-01-31                # required; last day it holds (UTC)
    max_violations: 3                  # optional bound
    intermittent: true                 # optional: a flaky contract
```

```sh
crosslayer suite SUITE --waivers waivers.yaml
crosslayer run EXPERIMENT --waivers waivers.yaml
crosslayer flaky --suggest-waivers > waivers.yaml   # from the run index; approvers left for you
```

A waiver changes the exit verdict and nothing else, like `--fail-on`: the
contract still runs, and the bundle still says FAIL. The text output,
`summary.json`, `report.md`, `--summary-json`, `--summary-md` and JUnit list
every waiver with its state.

| State | Meaning | Effect |
|---|---|---|
| `applied` | it excused at least one FAIL | the experiment counts as if that contract passed |
| `exceeded` | more violations than `max_violations` | the failure counts |
| `expired` | today is after `expires` | it excuses nothing, and the command fails even if all is well |
| `unused` | nothing it covers failed | warning: remove it |
| `idle` | expected to excuse nothing: an `intermittent` contract passed, or its experiments were not selected | none |

* Only a FAIL is waived, never ERROR or INCONCLUSIVE. A second failing contract
  still fails the experiment.
* Waivers apply to suite entries that expect PASS. A contract waived in a
  baseline proves nothing in the fault experiments that depend on it, so there
  its FAIL does not count as detecting the fault.
* An expired entry anywhere in the file fails the command.

## Using the suite in another repository's CI

A GitHub Actions job that runs a suite and publishes the JUnit report and
bundles. Paths such as `experiments/suite.yaml` are yours; the job fails when
any experiment misses its expectation.

```yaml
jobs:
  crosslayer:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: python -m pip install git+https://github.com/Pranav-s79/Cross-Layer-Systems-Test-Platform
      - run: crosslayer lint experiments/suite.yaml --strict
      - run: crosslayer suite experiments/suite.yaml --out runs --junit runs/junit.xml
      - if: always()
        uses: actions/upload-artifact@v4
        with:
          name: crosslayer-runs
          path: runs/
```

`runs/junit.xml` (from `--junit`) holds every experiment's contract results in
one report. Point a test-report action at it to show them in the pull request.
(`runs/suite-<name>-<time>/junit.xml` has only one case per experiment.)

To check that no bundle was altered before upload, add `crosslayer verify runs`: one
line per bundle and a total, exit 1 on a tampered bundle (see [run bundles](run-bundle.md)).

## Fault localization

```sh
crosslayer localize runs/<bundle> [--limit N] [--json]
crosslayer localize runs [more dirs] --score [--min-top1 R] [--min-top3 R] [--json]
```

The first prints a bundle's ranked hypotheses. `--score` finds every bundle
with fault labels or `ground_truth` below the paths and reports top-1 and
top-3 accuracy, interface accuracy, and how many confident calls were right;
`--min-top1` / `--min-top3` exit 1 below a rate (0-1). See
[fault-localization.md](fault-localization.md).

```sh
crosslayer learn PATH... --out model.json [--json]          # campaign results, or directories of labeled runs
crosslayer localize runs/<bundle> --model model.json        # also with --score
```

`learn` writes a model only if it beats the built-in ranking on faults it has not seen,
and exits 1 otherwise ([how, and how well](fault-localization.md#learning-from-past-faults)).

## Guided follow-up experiments

```sh
crosslayer diagnose runs/<bundle> [--budget N] [--threshold P] [--all] [--json]
crosslayer diagnose runs [more dirs] [--min-top1 R] [--json]
```

The first runs the follow-up experiments that best separate a failing run's
suspects (by expected information gain) and writes the trail to
`<bundle>.diagnosis/`. Given directories, it diagnoses every failing labeled
run below them and reports top-1 accuracy before and after, and how many
follow-up runs it took against running every action; `--min-top1` exits 1
below a rate. See [guided-experiments.md](guided-experiments.md).

## Metrics export

```sh
crosslayer metrics runs/<bundle> [--out FILE]
crosslayer metrics --index [DB] [--out FILE]
crosslayer metrics runs/<bundle> --otlp http://localhost:4318    # to an OpenTelemetry Collector
```

Prints a bundle as Prometheus text exposition, or writes it to `FILE`
(atomically, so a collector never reads half a file). Point node-exporter's
textfile collector at the directory, for example `--out /var/lib/node_exporter/crosslayer.prom`.
Nothing is re-run; the numbers come from the bundle's files.

| Metric | Extra labels | Value |
|---|---|---|
| `crosslayer_run_pass` | | 1 if the run verdict is pass, else 0 |
| `crosslayer_contract_pass` | `contract`, `severity`, `owner` | 1 if the contract passed, else 0 (fail, inconclusive, error, skipped) |
| `crosslayer_contract_violations` | `contract`, `severity`, `owner` | violation findings the contract reported |
| `crosslayer_contract_kpi` | `contract`, `kpi`, `unit` | each number the contract measured, for example a p95 latency ([KPIs](run-index.md)) |
| `crosslayer_events` | | normalized events |
| `crosslayer_stage_seconds` | `stage` | seconds per runner stage (from `timings.json`; absent in older bundles) |
| `crosslayer_localization_top_probability` | | probability of the top hypothesis (failing runs with `localization.json`) |
| `crosslayer_flaky_contracts` | | `--index` only: contracts whose verdict differs between repeats of the run's configuration |

Every sample also carries `experiment`, `seed` and `config_hash` (an absent
seed is the empty string). Label values are escaped; a bundle that is missing
or unreadable exits 4.

`--index [DB]` (default `runs/index.sqlite`) exports the newest run of every
experiment and seed in the [run index](run-index.md) instead of one bundle,
with the same families and labels, so one scrape covers a whole suite. Give
either a bundle or `--index`. An empty index prints (or writes) nothing and
exits 0; a missing index exits 4. Violation counts are read from each run's
bundle and left out when the bundle has moved or is unreadable (see
`crosslayer index verify`); everything else comes from the index.

## Dry runs

`crosslayer run EXPERIMENT --dry-run` validates the experiment (adapter,
parameters, faults, contracts) and prints the adapter, mode, faults, and
contract ids without executing anything or writing a bundle. It exits 0, or 4
on a configuration error.

`crosslayer run EXPERIMENT --json` prints one JSON document on stdout instead
of the text summary (progress and errors stay on stderr; exit codes and
`--fail-on` are unchanged):

| Key | Value |
|---|---|
| `run_id`, `experiment`, `seed`, `config_hash`, `fingerprint`, `bundle` | identity of the run and its bundle |
| `verdict`, `exit_verdict` | the real verdict, and the one the exit code reflects (differs only under `--fail-on`) |
| `faults`, `errors` | injected fault names; stage errors from the manifest |
| `contracts` | per contract `id`, `verdict`, `severity`, `violations` |
| `top_hypothesis` | the first localization hypothesis, or `null` |

With `--dry-run` it prints the plan instead (`dry_run`, `experiment`,
`adapter`, `mode`, `faults`, `overrides`, `contracts`). A configuration error
still exits 4 with the message on stderr and nothing on stdout.

`crosslayer run EXPERIMENT --junit PATH` also writes the run's JUnit XML to
PATH: one `<testcase>` per contract (classname `crosslayer.<owner>`, name = contract
id). FAIL is a `<failure>` with the first violation; INCONCLUSIVE, SKIPPED and
warn-only failures are `<skipped>`. It is a copy of the bundle's `junit.xml`. The
path is checked before the run; the exit code is unchanged. `--dry-run` and
`--watch` reject it.

## Watch mode

`crosslayer run EXPERIMENT --watch` runs once, then polls every second the
experiment file, its contract files, and its `inputs` (directories are
walked). A change of a file's modification time or size, or a file appearing or
vanishing, starts a new run into a new bundle. Each run prints one line (run
id, verdict, counts per verdict, bundle) and then the contracts whose verdict
differs from the previous run. A configuration error mid-watch is printed and
watching continues (the first run's error is printed the same way). Ctrl-C
exits with the last run's code (4 if the last attempt was a configuration
error). `--seed`, `--set` and `--fail-on` apply to every run; `--json` and
`--dry-run` are rejected (exit 4). Edits made while a run is in progress are
picked up by the next poll only if they change the files again afterwards.

## Parameter overrides

`crosslayer run EXPERIMENT --set KEY=VALUE` overrides an entry of `parameters`
(repeatable). Values are parsed as YAML (`packets=800`, `flag=true`,
`list=[a, b]`); dotted keys reach nested mappings (`cpu.depth=4`). The adapter
validates the result, so an unknown key or bad value fails before anything runs
(exit 4). The override is part of the bundle's `configuration.yaml` and config
hash, so `crosslayer replay` reproduces it. It combines with `--seed` and
`--dry-run`.

```
crosslayer run experiments/reference/baseline.yaml --set packets=800 --dry-run
```

`crosslayer replay runs --all` replays every bundle under a directory and exits 1 if any
config hash or event fingerprint differs; see [run-bundle.md](run-bundle.md).

`crosslayer run EXPERIMENT --fail-on SEVERITY` (`critical`, `major`, `minor`)
sets the exit code from failing contracts at or above that severity only.
A FAIL whose failing contracts are all lower prints `verdict FAIL` as usual
plus a `fail-on` line, and exits 0. ERROR and INCONCLUSIVE are unchanged, as
are the bundle, report and manifest. An unknown severity exits 4, like every wrong argument.

```
crosslayer run experiments/reference/fault_reorder.yaml --fail-on critical   # exit 0: only a major contract fails
```

## Unused contracts

A contract whose selectors match no event checks nothing. Most rules then say
INCONCLUSIVE; a `count` that allows zero passes, which is right only if its
`evidence` shows that the event would have been seen. After a run, gate on both:

```bash
crosslayer run experiment.yaml --out runs
crosslayer contracts unused runs/<bundle> contracts.yaml   # exit 1 lists the ones with nothing to check
```

Pass the same contract files the experiment uses. Details:
[contract language](contract-language.md).

## Contract versioning

Bump `version` when **what the contract checks** changes: `rule`, `source`,
`destination`, `precondition`, `evidence`, `severity`, or `on_fail`. Wording
and `owner` can change freely. Defaults are normalized (omitted `severity` =
`major`).

```sh
git show main:path/contracts.yaml > /tmp/old.yaml
crosslayer diff-contracts /tmp/old.yaml path/contracts.yaml             # exit 1 on problems
crosslayer diff-contracts /tmp/old.yaml path/contracts.yaml --markdown  # changelog per owner
crosslayer diff-contracts /tmp/old.yaml path/contracts.yaml --json      # {ok, changes[]}
```

Problems: a semantic change without a bump, or a version going backwards.

A bumped contract can still check less. `--fail-on-loosened` exits 1 when the
new file loosens any contract, so a pull request cannot delete a contract or
relax a bound unnoticed; tightening and additions exit 0. `--json` always has
a `loosened` list of `{contract_id, owner, reasons}`; `ok` turns false with
the flag.

| Loosening | Example |
|---|---|
| Contract removed | a renamed id counts as removed plus added |
| `severity` lowered | `critical` to `major` |
| `on_fail` relaxed | `fail_run` to `warn` |
| `precondition` added | the contract is skipped when it does not match |
| `threshold` limit widened | `p99 <= 100` to `<= 200`; `>=` limits lower |
| `response` `within_ms` raised or removed | `5` to `50` |
| `count` `min` lowered or `max` raised or removed | `max: 3` to `max: 4` |
| `successive` `when` clause added | only matching pairs are checked |

Rules whose kind, `op` or `aggregate` changed are not compared.

`crosslayer compare` marks contracts that changed between two bundles
(`[contract changed: v1 -> v2]`), so a tightened contract isn't mistaken for a
regression. The event fingerprint shows whether the system itself changed.

By default `compare` exits 1 only on a regression (pass to fail, error, or
inconclusive). To gate CI on "the candidate behaves like the baseline", add
`--fail-on-change`:

| Mode | Exit 1 when |
|---|---|
| `--fail-on-change` or `=verdict` | any contract's verdict differs, including a fix or a contract on one side only |
| `--fail-on-change=any` | also the run verdict, any contract's violation count, or the event fingerprint differs |

With the flag, text output ends with `changed (MODE): yes|no` and `--json`
gains a `changed` boolean. Without it, output and exit codes are unchanged.

## Trying a changed contract on old runs

Before a contract gets tighter, see which recorded runs it would have failed:

```sh
crosslayer rejudge runs/ --contracts contracts.yaml
```

```text
        PASS -> FAIL         pipeline.latency_p99  sensor-pipeline-baseline  20261223T052143Z-...
                 pipeline.latency_us p99 = 1791 over 406 samples (expected p99 <= 300)
6 run(s) judged, 5 verdict(s) differ
```

It evaluates the contracts on the events in each bundle. Nothing runs again and no
bundle changes. A run is judged if it had at least one of the contracts in the
files; `--all` judges every run, which a file with only new contracts needs. A bundle
that does not match its manifest is listed and not judged.

Exit 0 if no verdict differs, 1 if one does (or a new contract does not pass), 3 if a
bundle could not be read. `--json` has every verdict, not only the changed ones.

## Shrinking a failure

```sh
crosslayer shrink runs/<bundle> pipeline.rx_accounted
```

```text
800 -> 3 event(s)
  raw_artifacts/sim.log#L315  packet.received  sensor_rx
  ...
```

It throws away events as long as the contract still fails with the same evidence, and
writes what is left to `<contract id>.jsonl`, with the lines to paste into a
[contract test](#contract-tests). So a failure in the field becomes a test that takes
no time. In the reference, firmware and RV32I suites 46 of 49 failures shrink
to 4 events or fewer, out of 33 to 812.

Two kinds of failure do not explain themselves this way. A limit on an average or a
percentile needs many events to break. And if something did **not** happen, any trace
without it fails; the command says so.

## Requirements

To show which requirement is checked by what, list the requirements in a file and name
them in the `tags` of contracts:

```yaml
# requirements.yaml
schema_version: 1
requirements:
  - {id: REQ-1, title: No packet is lost silently}
```

```yaml
- id: pipeline.rx_accounted
  tags: ["req:REQ-1"]
```

```sh
crosslayer requirements requirements.yaml --contracts contracts.yaml --runs runs/
```

```text
VERIFIED   REQ-1  No packet is lost silently
           pipeline.rx_accounted
             runs     sensor-pipeline-baseline PASS, sensor-pipeline-reorder PASS
             catches  sensor-pipeline-silent-drop, sensor-pipeline-slow-consumer
```

| Status | Meaning |
|---|---|
| `verified` | every one of its contracts passed, and none failed or was inconclusive in a run without an injected fault |
| `unproven` | a contract was never run as it is now, or could not be judged |
| `failing` | a contract failed in a run without an injected fault |
| `uncovered` | no contract names it |

*catches* lists the injected faults that made the contract fail. A contract that was
"never seen to fail" may not be able to. The newest run of each experiment counts, and
only if it used the contract **as it is now**: when the rule changes, its old results
are left out and the number of them is printed. A tag for a requirement that is not in the
file is an error, so a typing mistake does not look like coverage.

Exit 0 if everything is verified, 1 if something is failing or uncovered, 2 if something is
unproven. `--markdown` prints a table for a review, `--json` everything.

## Scaffolding an adapter

```sh
crosslayer new adapter rv32i_core --dir integrations/
cd integrations/rv32i_core && pip install -e . && pytest
```

The generated project passes its tests **before any edits**:

| File | Purpose |
|---|---|
| `rv32i_core/adapter.py` | Log-only adapter with an event catalog and TODOs |
| `rv32i_core/contracts.yaml` | Two example contracts |
| `rv32i_core/contract_tests.yaml` | A pass and a fail case for each |
| `examples/sample.log`, `experiments/analyze_sample.yaml` | Sample log and experiment |
| `tests/test_rv32i_core.py` | Conformance, coverage, lint, sample run, catalog check |
| `pyproject.toml` | Registers the adapter entry point |

Its README walks through adapting it step by step. CrossLayer's CI generates a
project and runs its tests, so the scaffold can't rot.
