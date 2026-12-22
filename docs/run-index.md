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
| `index export --csv DIR [--db FILE] [--json]` | Writes `runs.csv`, `contract_results.csv` and `hypotheses.csv` into DIR (created if missing; files of those names are replaced). Each has a header row with the table's columns (see [What is recorded](#what-is-recorded)), UTF-8, rows ordered by start time and run id (then contract id or rank). `faults`, `ground_truth` and `timings` stay JSON text; NULL becomes an empty field. Commas, quotes and newlines in a field are quoted per RFC 4180 and read back by any CSV reader. An empty index writes headers only. A missing index or a DIR that is a file exits 4. |
| `index query SQL [--json\|--csv] [--db FILE]` | Runs one `SELECT` or `WITH` statement and prints the rows as an aligned table (default), one JSON document, or CSV with a header row. The query runs on a separate connection opened read-only (`mode=ro`) whose authorizer allows reading only, so the index cannot change. Any other statement (`INSERT`, `DELETE`, `PRAGMA`, an empty string) or a second statement is a config error (exit 4), as are an SQL error and a missing index. Tables and columns: [What is recorded](#what-is-recorded). |
| `index query --named NAME [--json\|--csv] [--db FILE]`, `index query --list [--json]` | Runs a vetted preset instead of SQL, through the same read-only path and output formats. `--list` prints each preset with its columns and needs no index. Exactly one of SQL, `--named`, `--list` is allowed; an unknown name (message lists the valid ones) or a combination is a config error (exit 4). Presets: [below](#named-queries). |
| `index prune --keep-last N [--experiment N] [--dry-run] [--db FILE] [--json]` | Keeps the newest N runs of each experiment and seed (by start time) and deletes the rest from the index, with their contract results and hypotheses, in one transaction. `--dry-run` lists them and changes nothing. Bundles on disk are never touched, and a pruned bundle can be indexed again with `index add`. No runs (or none for `--experiment`) is a config error (exit 4). |
| `index verify [--forget] [--db FILE] [--json]` | Checks every indexed run's `bundle_path`: `missing` (no `manifest.json` there), `tampered` (files modified, missing, or added since, as `crosslayer verify`), or `unreadable` (the manifest cannot be read). Lists each with its details and exits 1 if any; an index with only intact bundles, or no runs, exits 0. `--forget` deletes those runs from the index (with contract results and hypotheses, one transaction), never touching bundles on disk, and exits 0 because the index is consistent again; a re-run of `index add` re-indexes a restored bundle. |
| `index summary [--db FILE] [--json]` | One screen of index health: run and experiment counts, first and last start time, run verdict counts, bundles whose `manifest.json` is gone (a plain existence check, no hashing; `index verify` does the hash check), and the ten contracts with the most `fail` results (failures, runs, id). An empty index prints zeros and no dates. A missing index exits 4. `--json` keys: `db`, `runs`, `experiments`, `first_started_at`, `last_started_at`, `verdicts`, `missing_bundles` (`run_id`, `experiment`, `bundle_path`), `top_failing_contracts` (`contract_id`, `failures`, `runs`). Exits 0 whatever it finds. |
| `index runs [--experiment N] [--verdict V] [--since D] [--limit N] [--json]` | Runs, newest first. `--since` takes `YYYY-MM-DD` or an ISO date-time (UTC unless it names a zone). |
| `history CONTRACT_ID [--experiment N] [--verdict V] [--since D] [--limit N] [--json]` | That contract's verdict in each run, newest first, with the first-violation time of failures. `--verdict` (`pass`, `fail`, `inconclusive`, `skipped`, `error`; any case) matches the contract's own verdict, not the run's; `--since` is as for `index runs`. An unknown verdict is rejected at parse time naming the valid ones; a malformed date is a config error (exit 4). An id the index has never seen is a config error (exit 4); a filter that matches nothing is an empty list. |

```bash
crosslayer index query "SELECT experiment, count(*) AS runs, sum(verdict = 'fail') AS failed FROM runs GROUP BY experiment"
```

## Named queries

| Preset | Columns | Answers |
|---|---|---|
| `slowest-stages` | experiment, stage, runs, mean_seconds, max_seconds | Which runner stage took longest per experiment (top 20 by maximum; runs without `timings.json` are left out) |
| `flaky-by-owner` | owner, flaky_contracts, distinct_contracts, runs_involved | Contracts whose verdict differs between runs of one experiment, seed, and config hash, per owner; the grouping of `crosslayer flaky`, minus its run-verdict subject |
| `unlocalized-failures` | started_at, experiment, seed, verdict, localization, failing_contracts, run_id | `fail` or `error` runs whose localization is not `confident` (`ambiguous`, `no_failures`, or `missing` when the bundle had no `localization.json`), newest first |

```bash
crosslayer index query --named slowest-stages
crosslayer index query --named unlocalized-failures --json
```

`index runs`, `index query`, `history`, `regressions`, and `flaky` never create the database; without one they exit 4.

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

## Flaky contracts

```bash
crosslayer flaky --db runs/index.sqlite [--experiment N] [--min-runs N] [--fail-on-flaky] [--json]
```

Runs with the same experiment, seed, and config hash are repeats of one
configuration. A contract (or the run verdict, subject `run`) whose verdict
differs between them is flaky. Each finding gives the verdict counts, the
number of flips between consecutive runs, the latest verdict, and the first run
whose verdict differed from the one before it. A seed sweep is compared per
seed, and a changed config hash starts a new group, so a verdict that moved
because the configuration moved is a regression question, not a flaky one.

| Option | Effect |
|---|---|
| `--min-runs N` | Repeats a group needs before it is checked (default 2, minimum 2) |
| `--fail-on-flaky` | Exit 1 when anything is flaky; the default exit is 0 |

`--json` prints `{"flaky", "series_checked", "findings"}`. Each finding has
`experiment`, `seed`, `config_hash`, `subject`, `run_count`, `counts`, `flips`,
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
| Suite health | Runs per UTC day by verdict, and the pass rate |
| Failing contracts by owner | Failing and erroring contracts in the latest run of each experiment and seed, grouped by contract owner |
| Regressions | Findings of `crosslayer regressions` that made the latest run worse, each with the run where it first appeared |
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
`health` (per day: `day` and a count per verdict), `failing_by_owner`,
`regressions`, `flaky` (`checked`, `findings` as `crosslayer flaky --json`),
and `localization` (`scored`, `top1`, `top3`, `days`). With `--json` an empty
index or unmatched `--experiment` is not an error: the lists are empty, the
counts zero, and exit is 0.

## What is recorded

| Table | One row per | Columns |
|---|---|---|
| `runs` | run | run id, bundle path, experiment, adapter, mode, config hash, seed, verdict, start and finish time, event count and fingerprint, localization status, fault labels and ground truth (JSON, as in the manifest), stage timings (JSON) |
| `contract_results` | run and contract | contract id, version, owner, severity, verdict, first violation (ns), summary |
| `hypotheses` | run and rank | the top three: subsystem, interface, probability |

Values are read from `manifest.json`, `contracts.json`, `timings.json`, and
`localization.json` as the run wrote them. `timings.json` is optional (older
bundles); `contracts.json` and the manifest's run id, experiment name, config
hash, and verdict are required, and a missing one is a config error naming it.

## Versioning

`PRAGMA user_version` holds the schema version (currently 1). A database with
another version, or a SQLite file that is not an index, is refused with the
version found; there are no silent migrations. Index the bundles again into a
new file instead.

## Limits

The index records bundles by path and does not copy them; moving a bundle
leaves a stale `bundle_path`. Rows are never updated, so a bundle edited
after indexing keeps its old row. Rows are removed only by `index prune` and
`index verify --forget`.
