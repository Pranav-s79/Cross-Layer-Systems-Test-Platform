# Run index

Bundles stay the source of truth. `crosslayer index` copies what cross-run
questions need into one SQLite file (standard library `sqlite3`), so nothing
has to walk directories.

```bash
crosslayer suite experiments/reference/suite.yaml --out runs
crosslayer index add runs                     # bundles or directories; default runs/index.sqlite
crosslayer index runs --verdict fail --since 2026-11-01
crosslayer history pipeline.rx_accounted --experiment sensor-pipeline-silent-drop
```

| Command | Does |
|---|---|
| `index add PATH... [--db FILE] [--json]` | Indexes each bundle, or every bundle under a directory (found by `manifest.json`). A run id that is already indexed is left unchanged. Every bundle is read before any row is written, so one unreadable bundle adds nothing. Follow-up runs inside `<bundle>.diagnosis/` are skipped. |
| `index import-suite DIR [--db FILE] [--json]` | Indexes every bundle under a suite output directory, one bundle at a time. Each bundle is verified (as `crosslayer verify`) and read first; a tampered, incomplete, or unreadable bundle is listed with its reason and the others are still indexed (unlike `index add`, which indexes nothing if one bundle is unreadable). Bundles whose run id is already indexed are skipped, so a re-run changes nothing. Prints the added, skipped and unreadable counts and exits 0 even with unreadable bundles; a missing directory, a file, or a directory with no bundle is a config error (exit 4). Follow-up runs inside `<bundle>.diagnosis/` are skipped. |
| `index export --csv DIR [--db FILE] [--json]` | Writes `runs.csv`, `contract_results.csv`, `hypotheses.csv` and `kpis.csv` into DIR (created if missing; files of those names are replaced). Each has a header row with the table's columns (see [What is recorded](#what-is-recorded)), UTF-8, rows ordered by start time and run id (then contract id, rank or KPI). `faults`, `ground_truth`, `timings` and `errors` stay JSON text; NULL becomes an empty field. Commas, quotes and newlines in a field are quoted per RFC 4180 and read back by any CSV reader. An empty index writes headers only. A missing index or a DIR that is a file exits 4. |
| `index query SQL [--json\|--csv] [--db FILE]` | Runs one `SELECT` or `WITH` statement and prints the rows as an aligned table (default), one JSON document, or CSV with a header row. The query runs on a separate connection opened read-only (`mode=ro`) whose authorizer allows reading only, so the index cannot change. Any other statement (`INSERT`, `DELETE`, `PRAGMA`, an empty string) or a second statement is a config error (exit 4), as are an SQL error and a missing index. Tables and columns: [What is recorded](#what-is-recorded). |
| `index query --named NAME [--json\|--csv] [--db FILE]`, `index query --list [--json]` | Runs a vetted preset instead of SQL, through the same read-only path and output formats. `--list` prints each preset with its columns and needs no index. Exactly one of SQL, `--named`, `--list` is allowed; an unknown name (message lists the valid ones) or a combination is a config error (exit 4). Presets: [below](#named-queries). |
| `index prune --keep-last N [--experiment N] [--dry-run] [--db FILE] [--json]` | Keeps the newest N runs of each experiment and seed (by start time) and deletes the rest from the index, with their contract results and hypotheses, in one transaction. `--dry-run` lists them and changes nothing. Bundles on disk are never touched, and a pruned bundle can be indexed again with `index add`. No runs (or none for `--experiment`) is a config error (exit 4). |
| `index verify [--forget] [--db FILE] [--json]` | Checks every indexed run's `bundle_path`: `missing` (no `manifest.json` there), `tampered` (files modified, missing, or added since, as `crosslayer verify`), or `unreadable` (the manifest cannot be read). Lists each with its details and exits 1 if any; an index with only intact bundles, or no runs, exits 0. `--forget` deletes those runs from the index (with contract results and hypotheses, one transaction), never touching bundles on disk, and exits 0 because the index is consistent again; a re-run of `index add` re-indexes a restored bundle. |
| `index summary [--db FILE] [--json]` | One screen of index health: run and experiment counts, first and last start time, run verdict counts, bundles whose `manifest.json` is gone (a plain existence check, no hashing; `index verify` does the hash check), and the ten contracts with the most `fail` results (failures, runs, id). An empty index prints zeros and no dates. A missing index exits 4. `--json` keys: `db`, `runs`, `experiments`, `first_started_at`, `last_started_at`, `verdicts`, `missing_bundles` (`run_id`, `experiment`, `bundle_path`), `top_failing_contracts` (`contract_id`, `failures`, `runs`). Exits 0 whatever it finds. |
| `index runs [--experiment N] [--contract ID]... [--verdict V] [--since D] [--limit N] [--json]` | Runs, newest first. `--since` takes `YYYY-MM-DD` or an ISO date-time (UTC unless it names a zone). `--contract` (repeatable, any match) keeps runs with a result for that id; `--verdict` (`pass`, `fail`, `inconclusive`, `skipped`, `error`; any case) then matches that contract's own verdict, not the run's, e.g. `index runs --contract pipeline.rx_accounted --verdict fail`. An id the index has never seen is a config error (exit 4) naming it. |
| `history CONTRACT_ID [--experiment N] [--verdict V] [--since D] [--limit N] [--json]` | That contract's verdict in each run, newest first, with the first-violation time of failures. `--verdict` (`pass`, `fail`, `inconclusive`, `skipped`, `error`; any case) matches the contract's own verdict, not the run's; `--since` is as for `index runs`. An unknown verdict is rejected at parse time naming the valid ones; a malformed date is a config error (exit 4). An id the index has never seen is a config error (exit 4); a filter that matches nothing is an empty list. |
| `history --owner NAME [--experiment N] [--since D] [--limit DAYS] [--json]` | One owner's contracts per UTC day: verdict counts, and the median of each [KPI](#kpis-did-a-build-make-a-number-worse) over that day's runs, oldest first. KPIs whose median never moved are listed once at the end. An unknown owner exits 4 and lists the known ones. |

```bash
crosslayer index query "SELECT experiment, count(*) AS runs, sum(verdict = 'fail') AS failed FROM runs GROUP BY experiment"
```

## Named queries

| Preset | Columns | Answers |
|---|---|---|
| `slowest-stages` | experiment, stage, runs, mean_seconds, max_seconds | Which runner stage took longest per experiment (top 20 by maximum; runs without `timings.json` are left out) |
| `flaky-by-owner` | owner, flaky_contracts, distinct_contracts, runs_involved | Contracts whose verdict differs between runs of one experiment, seed, config hash, and build, per owner; the grouping of `crosslayer flaky`, minus its run-verdict subject |
| `unlocalized-failures` | started_at, experiment, seed, verdict, localization, failing_contracts, run_id | `fail` or `error` runs whose localization is not `confident` (`ambiguous`, `no_failures`, or `missing` when the bundle had no `localization.json`), newest first |

```bash
crosslayer index query --named slowest-stages
crosslayer index query --named unlocalized-failures --json
```

`index runs`, `index query`, `history`, `regressions`, `kpi`, `triage`, and `flaky` never create the database; without one they exit 4.

## Regressions

```bash
crosslayer regressions --db runs/index.sqlite [--experiment N] [--kind K[,K]] [--json]
```

Runs of one experiment and seed form a series ordered by start time (a seed
sweep is compared per seed). For each series the latest run is compared with the
earlier ones; with one run there is nothing to compare. Every finding names the
first run where it appeared: the oldest run of the unbroken streak that ends at
the latest run. The baseline is the run just before that streak, so a failure
that has lasted five runs is still reported until a run passes.

| Finding | Reported when | Class |
|---|---|---|
| `verdict` | the run verdict differs from the last different one | regression if it became `fail` or `error` from something else |
| `contract` | a contract's verdict differs likewise, or a contract new to the series is `fail`/`error` | same rule |
| `lost_coverage` | a contract that passed in an earlier run is now `inconclusive` or `skipped` and has not passed since; compared with its last pass, so a further change of verdict does not hide it | regression |
| `removed` | a contract of an earlier run is not in the latest one (deleted or renamed) | regression, or change if it was only ever `skipped` or `inconclusive` |
| `first_violation` | a contract fails in the latest and previous run and its first-violation time moved by more than `--violation-tolerance` (default 0.1, relative) | change |
| `timing` | a stage took more than `--timing-tolerance` (default 0.5) over the median of earlier runs **and** at least `--min-seconds` (default 0.05) more | change |

Exit code 1 only when a regression exists; changes (recoveries, moves between
`fail` and `error`, timing, first-violation shifts) are listed but exit 0.
Timings are wall-clock seconds and vary between machines, so they never fail a
run unless you opt in with `--kind timing`. A series whose config hash differs from the previous run's is marked
`[config changed]`: a difference may come from the configuration, not the code.
`--kind KIND[,KIND...]` (`verdict`, `contract`, `lost_coverage`, `removed`,
`timing`, `first_violation`) limits what fails the command. The first four still
need the regression class (a recovery never fails); naming `timing` or `first_violation`
makes those findings fail it. Findings of other kinds are still listed. An
unknown kind is rejected at parse time and names the valid ones. `--json` prints
`regression` (the exit decision), `kinds` (null when unset), `failing` (count of
failing findings), and per-series `findings` with `kind`, `severity`, `before`,
`after`, `first_seen_run` and `first_seen_at`.

`lost_coverage` and `removed` are the terms `crosslayer compare` uses (there a
removed contract is listed without failing the command). Like a failure, a removal is reported until the contract returns. To accept a
deliberate one, forget the runs that had it (`crosslayer index prune
--keep-last N`) or leave `removed` out of `--kind`. A run that evaluated no
contract (it crashed first) is reported by its run verdict and never counts as
removing contracts.

The index records no threshold attributes of contract expressions, so
first-violation time is the attribute compared.

## KPIs: did a build make a number worse?

A contract can pass in every run while the number it measures creeps towards
its limit. `crosslayer kpi` compares the numbers of two builds and exits 1 only
if the newer one is worse by more than noise explains.

```bash
export CROSSLAYER_BUILD=$(git rev-parse --short HEAD)   # stored and hashed in every bundle
for s in $(seq 10); do crosslayer run experiments/reference/baseline.yaml --seed $s --out runs --quiet; done
crosslayer index add runs
crosslayer kpi [--experiment N] [--contract ID] [--baseline BUILD] [--candidate BUILD] [--min-change R] [--alpha P] [--json]
```

```
sensor-pipeline-baseline: build build-4 (8 runs) vs build-1 (8 runs)
  REGRESSION pipeline.latency_p99 [p99 pipeline.latency_us], owner firmware-proc
    median 1700 us -> 2136 us, worse by 382.5 us (22.5%), p = 7.8e-05, adjusted 0.00023
    first bad build build-3: run 20261203T001700Z-3fcefbc8 at 2026-12-03T00:17:00.000Z; last good build-2
```

That is the reference pipeline with its service time raised by 15% in build-3;
every contract still passes in all 32 runs.

| Exit | When |
|---|---|
| 0 | every KPI was judged and none regressed |
| 1 | at least one regression |
| 2 | no regression, but a KPI or an experiment could not be judged; the reason is printed |
| 4 | unknown build, experiment or contract; no index |

**What is measured.** Nothing new to configure: the index keeps the values
contracts already compute.

| Rule | KPIs | Better |
|---|---|---|
| `threshold` | the aggregate | lower for `<`, `<=`; higher for `>`, `>=`; closer to the limit for `==` |
| `response` | max and mean latency, late answers included; violation rate | lower |
| `count` | the count | lower with only `max`, higher with only `min`; with both it is recorded but not compared |
| `coverage` | bins covered | higher |
| `invariant`, `successive`, `transitions` | violations per event checked | lower |

An inconclusive or skipped result measures nothing.

**Which builds.** A build is `CROSSLAYER_BUILD` if set, else the version the
adapter reports for the system. Builds are ordered by their first run in the
experiment. The candidate is the newest. The baseline is the **oldest**, so a
regression stays reported until it is fixed or accepted by moving `--baseline`.
A KPI that improved and then fell back to its first level needs `--baseline`.

**How it decides.**

| Step | Method |
|---|---|
| Samples | Runs of one build with identical events count once: ten repeats of a deterministic run are one sample. |
| Test | One-sided Mann-Whitney U with midranks for ties. Exact up to 60 values in both builds together, normal approximation with tie and continuity correction above. |
| Many KPIs | Holm's correction over every KPI of the report that has enough runs to reach significance (Tarone), so `--alpha` (default 0.05) bounds the chance of *any* false regression. |
| Size | Hodges-Lehmann shift. A significant change below `--min-change` (default 0.05 of the baseline median) is listed as a small change and does not fail. A slowdown in only some runs counts by its mean. |
| Not significant | Prints the largest change the data has not ruled out ("worse by at most ..."). |
| Too few runs | INCONCLUSIVE with the number of runs each build needs. So is a KPI that some candidate runs could not measure. |
| First bad build | Walking back from the candidate: a build is bad if it is significantly worse than the baseline by at least half as much as the candidate, good if the candidate is significantly worse than it. Builds that are neither are named as possible starts. |

**How often it is wrong.** `python benchmarks/bench_kpi.py`: the p99 latency of
400 simulated pipeline runs (961 to 2113 us, median 1695 us); each build draws
its runs from them at random and the values of slower builds are multiplied.
1000 trials per cell, seeded; Windows 11, 8 logical cores, Python 3.11.

| Runs per build | False alarms, 1 KPI | 10 KPIs | Finds +10% | +20% | +30% | +50% |
|---|---|---|---|---|---|---|
| 5 | 4.3% | 3.5% | 28% (9%) | 62% (22%) | 81% (43%) | 98% (78%) |
| 10 | 5.2% | 5.1% | 44% (17%) | 86% (56%) | 98% (85%) | 100% (99.6%) |
| 20 | 5.5% | 3.6% | 75% (41%) | 99.5% (94%) | 100% (99.6%) | 100% (100%) |

Detection is for one KPI; in brackets, one slower KPI among ten. The p99 of this
pipeline varies by a factor of two between seeds, so five runs per build miss a
20% slowdown four times in ten: use ten or more.

Six builds, 20% slower from the fourth on. Of the regressions found, the first
bad build was:

| Runs per build | Named correctly | Listed as a possible start | Too early | Too late |
|---|---|---|---|---|
| 5 | 57.5% | 28.5% | 4.2% | 9.8% |
| 10 | 82.9% | 9.3% | 2.2% | 5.5% |
| 20 | 97.7% | 0.5% | 0.5% | 1.3% |

Limits: the samples are treated as unpaired even when both builds ran the same
seeds, which costs sensitivity, not correctness. Runs of one build must be
comparable: `[config changed]` marks builds whose configuration differs for the
same seed. The correction covers one report, not a report every night.

## Failure groups

`crosslayer triage` groups failing runs that look like one fault:
[triage](triage.md).

## Flaky contracts

```bash
crosslayer flaky --db runs/index.sqlite [--experiment N] [--min-runs N] [--fail-on-flaky] [--json | --suggest-waivers]
```

Runs with the same experiment, seed, config hash, and build are repeats of one
test. A contract (or the run verdict, subject `run`) whose verdict
differs between them is flaky. Each finding gives the verdict counts, the
number of flips between consecutive runs, the latest verdict, and the first run
whose verdict differed from the one before it. A seed sweep is compared per
seed, and a changed config hash or build starts a new group, so a verdict that
moved because the configuration or the system under test moved is a regression
question, not a flaky one. A CI job that runs each build once therefore has no
repeats to compare; repeat some runs of one build to look for flakiness.

| Option | Effect |
|---|---|
| `--min-runs N` | Repeats a group needs before it is checked (default 2, minimum 2) |
| `--fail-on-flaky` | Exit 1 when anything is flaky; the default exit is 0 |
| `--suggest-waivers` | Print a [waiver file](tooling.md#waivers) for the contracts that sometimes FAIL, valid for 14 days once someone fills in the approver |

`--json` prints `{"flaky", "series_checked", "findings"}`. Each finding has
`experiment`, `seed`, `config_hash`, `build`, `subject`, `run_count`, `counts`, `flips`,
`latest_run`, `latest_verdict`, `first_flip_run`, `first_flip_at`, `runs`
(oldest first), and `verdict_runs`, which gives for each verdict the first and
last run where it appeared. `crosslayer dashboard --json` carries the same
findings under `flaky`. No findings prints an empty list.

The report ends with how many repeated configurations were checked, so zero
flaky is distinguishable from nothing to compare. Repeated runs of a
deterministic experiment normally agree; a finding means a contract depends on
something the configuration does not pin (wall-clock timing, ordering, an
unseeded source).

## Dashboard

```bash
crosslayer dashboard --db runs/index.sqlite --out runs/dashboard.html [--experiment N] [--title T] [--json]
```

Writes one HTML page from the index alone (bundles are not read). It has no
scripts and loads nothing from the network; charts are inline SVG with the same
numbers in a table beside them. The same index gives the same bytes: the page
never reads the clock.

| Section | Shows |
|---|---|
| Regressions | Findings of `crosslayer regressions` that made the latest run worse, each with the run where it first appeared |
| Failing contracts by owner | Failing and erroring contracts in the latest run of each experiment and seed, grouped by contract owner |
| Experiments | Every experiment and seed with its latest verdict and its last 12 verdicts, failing ones first |
| Suite health | Runs per UTC day by verdict, and the pass rate; a chart from the third day on |
| KPI regressions | Findings of `crosslayer kpi` (default settings), and how many KPIs could not be judged |
| Failure groups | The 20 largest groups of `crosslayer triage`: size, reason, owner, first and last seen, an example run |
| Flaky contracts | Findings of `crosslayer flaky` (default settings) |
| Localization accuracy | Per day, runs with ground truth or a labeled fault whose true subsystem was the top hypothesis, or within the top three |

Localization is scored from the three hypotheses the index keeps, by the rule
`crosslayer localize --score` uses for subsystems, so top-3 is the widest rank
available. Runs without a label or without a `localization.json` are not scored.
An empty index, or an `--experiment` that matches nothing, exits 4 and writes
nothing.

`--json` still writes the page and prints the data it was built from as one JSON
document on stdout (nothing else), for CI to post elsewhere. The page is
rendered from that document, so they cannot disagree. Keys: `title`, `summary`
(`runs`, `series`, `failing_series`, `regressions`, `flaky`, `data_through`),
`series` (each experiment and seed: latest run and verdict, `runs`, and `history`,
its last 12 verdicts from old to new), `health` (per day: `day` and a count per
verdict), `failing_by_owner`, `regressions`, `kpi` (`tested`, `inconclusive`,
`not_compared`, `regressions`), `failure_groups` (as `crosslayer triage --json`),
`flaky` (`checked`, `findings` as `crosslayer flaky --json`), and `localization`
(`scored`, `top1`, `top3`, `days`). With `--json` an empty
index or unmatched `--experiment` is not an error: the lists are empty, the
counts zero, and exit is 0.

## What is recorded

| Table | One row per | Columns |
|---|---|---|
| `runs` | run | run id, bundle path, experiment, adapter, mode, config hash, seed, verdict, start and finish time, event count and fingerprint, localization status, fault labels and ground truth (JSON, as in the manifest), stage timings (JSON), build, errors (JSON, masked) |
| `contract_results` | run and contract | contract id, version, owner, severity, verdict, first violation (ns), summary, message (first violation, masked as [triage](triage.md) describes) |
| `hypotheses` | run and rank | the top three: subsystem, interface, probability |
| `kpis` | run, contract and KPI | value, unit, better (`lower`, `higher`, `target` or null), bound (the contract's limit) |

Values are read from `manifest.json`, `contracts.json`, `timings.json`, and
`localization.json` as the run wrote them. `timings.json` is optional (older
bundles); `contracts.json` and the manifest's run id, experiment name, config
hash, and verdict are required, and a missing one is a config error naming it.

## Versioning

`PRAGMA user_version` holds the schema version (currently 2). A version 1 index
is upgraded in place, in one transaction, the first time a command opens it: no
row is lost, and build, KPIs and messages are read from bundles that are still
where they were indexed. Runs whose bundle is gone keep their row without them.
205 runs took 1.7 s (Windows 11, Python 3.11).

Any other version, or a SQLite file that is not an index, is refused with the
version found; index the bundles again into a new file.

## Limits

The index records bundles by path and does not copy them; moving a bundle
leaves a stale `bundle_path`. Rows are never updated, so a bundle edited
after indexing keeps its old row. Rows are removed only by `index prune` and
`index verify --forget`.
