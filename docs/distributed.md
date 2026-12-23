# Distributed execution

Two ways to spread work, cheapest first.

| | Shards | Job queue |
|---|---|---|
| Needs | nothing: N machines, one command each | one queue file that every worker can open |
| Runs | suites and mutation campaigns | suites |
| Splits | before anything runs | as workers become free |
| A machine dies | its shard is missing, so the merge fails; run it again | its job is run again elsewhere |
| Scarce benches | entries that share one stay on one shard | reserved per job, never over-allocated |

One machine with free cores needs neither: use `suite -j N` or `mutate -j N`.

## Shards

```sh
crosslayer suite SUITE --shard 1/3 --out runs       # on machine 1; 2/3 and 3/3 on the others
crosslayer mutate CAMPAIGN --shard 1/3 --out runs
crosslayer merge shard-outputs/ --out merged        # DIR...: outputs, or directories that contain them
```

* **Deterministic and disjoint.** Every machine computes the same split. Each
  experiment or mutant runs on exactly one shard. `--list --shard I/N` shows a part.
* **Balance.** `--durations FILE` puts the longest first, each on the shard with
  the least work. `FILE` is an earlier `summary.json`, `--summary-json` file or run
  index for a suite, an earlier `results.json` for a campaign. Give every shard the
  same file. Without it, the work is dealt out evenly by count.
* **Dependencies** may be on another shard. A shard runs its own experiments as if
  dependencies elsewhere had been met, and the merge applies what really happened:
  if the baseline failed, the experiments that depend on it come out `blocked`, as
  in one run, and their bundles are left out. The cost is some wasted runs when a
  baseline fails; the gain is that nothing runs twice and no shard waits.
* **Resources.** Shards cannot see each other, so entries that name the same
  [resource](#resources-and-labels) stay on one shard.
* **Campaigns.** Every shard also runs the control on the unmodified system, because
  a machine where it fails would "detect" every mutant.
* A shard's own result covers only its part. Gate on the merge: `mutate --shard`
  refuses `--min-score`, and `merge` takes it.

### What a merge checks

`merge` gives the summary, reports and exit code of one undivided run (tested as
equal, evidence included). A campaign's score is computed again from every mutant's
record. The command stops with exit 4 and writes nothing when:

| Problem | Example |
|---|---|
| a shard is missing or given twice | a CI job was cancelled |
| the shards ran different inputs | another suite, contract, seed, waiver file, `--retries`, or system version |
| the split differs | shards used different `--durations` files |
| an experiment has no owner, or two | an edited summary |
| a bundle does not match its manifest | a changed or truncated artifact |

`--junit`, `--summary-json`, `--summary-md`, `--min-score` and `--json` work as for
`suite` and `mutate`.

### GitHub Actions

```yaml
jobs:
  suite:
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false              # a failing shard must not cancel the others
      matrix:
        shard: [1, 2, 3]
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.11"}
      - run: python -m pip install -e .
      - run: crosslayer suite experiments/suite.yaml --shard ${{ matrix.shard }}/3 --out runs
      - if: always()
        uses: actions/upload-artifact@v4
        with:
          name: shard-${{ matrix.shard }}
          path: runs/
  merge:
    needs: suite
    if: always()                    # a red shard still belongs in the report
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: {python-version: "3.11"}
      - run: python -m pip install -e .
      - uses: actions/download-artifact@v4
        with: {pattern: shard-*, path: shards}
      - run: crosslayer merge shards --out runs --summary-md summary.md
      - if: always()
        run: cat summary.md >> "$GITHUB_STEP_SUMMARY"
```

Make `merge` the required check. This workflow has not been run on GitHub; the
commands in it have been run locally.

## Job queue

```sh
crosslayer submit experiments/suite.yaml                  # queue it: .crosslayer/queue.sqlite
crosslayer worker --resource bench --label iverilog       # start as many as you like; Ctrl+C to stop
crosslayer jobs 1                                         # what is queued, running, done
crosslayer jobs 1 --collect --out runs                    # a normal suite output, and its exit code
```

In CI, `crosslayer worker --drain` returns when nothing is left that it could run,
so a script can submit, start workers, wait for them, and collect.

| State | Meaning |
|---|---|
| `queued` | waiting for a worker, a dependency, or a resource |
| `leased` | a worker has it, and the resources it needs |
| `done` | it ran and its result was accepted, whatever the verdict |
| `failed` | workers reported `--attempts` times that they could not run it |
| `dead` | the last of `--attempts` workers vanished while running it |
| `blocked` | something it depends on missed its expectation |
| `skipped` | not run; the reason is given, for example a spent budget |

`--collect` needs every job in one of the last five states (exit 2 before that).
A `failed` or `dead` job is an ERROR in the output, and a job that a budget left
out fails the suite, so an incomplete run is never green. The output works with
`localize`, `index add`, `verify` and `merge`; `submit --shard I/N` and `merge`
combine queues on several machines.

### Leases

* A worker renews its lease while the experiment runs. If it dies, another worker
  gets the job when the lease ends: `--ttl` seconds (default 30) after the last sign
  of life. `--attempts` (default 3) limits how often.
* A result counts only if the lease is still valid. A late one is refused, its bundle
  deleted, and the refusal recorded with the old lease (`jobs ID --json`). So a job is
  never counted twice.
* A worker is two processes. When the one you see is gone, the other kills its
  simulator and exits, so a dead worker does not go on using a bench.
* Ctrl+C finishes the current job and stops. A second one, or SIGTERM, hands the
  job back at once, which does not use up an attempt.
* A job still running after `(1 + retries) * (4 * timeout_s + 120)` seconds is taken
  to hang: it is killed and counts as failed.

### Resources and labels

Two optional keys of a suite entry:

```yaml
  - id: over_the_air
    path: over_the_air.yaml
    resources: {bench: 1}      # occupied while it runs
    labels: [linux]            # a worker must offer all of these
```

* `crosslayer worker --resource bench=2` says that this worker can use benches, and
  that there are two **for all workers together**. Another number for the same
  resource is an error; `crosslayer jobs --capacity bench=3` changes it.
* A resource is taken with the lease and free when the lease ends, however it ends.
* `labels` are only matched by the queue. Label an experiment that needs a tool not
  every worker has: a worker without the tool would run it and report an ERROR.
* `suite -j N` honours `resources` too: entries that share one take turns.

### Budgets and priorities

| Option of `submit` | Effect |
|---|---|
| `--priority N` | higher goes first, across all submissions; running jobs are not interrupted |
| `--max-jobs N` | starts at most N experiments; retries of those are free |
| `--max-seconds S` | starts nothing more once S seconds of worker time are used, so running jobs may exceed it |

### Files

Contracts and parameters are copied into the queue at submission. Other files
(designs, firmware) are read when the job runs. If an `inputs` file or an adapter's
contracts changed in between, the job fails instead of testing something else; other
files are not compared. `submit --pack DIR` stores a copy of `DIR` in the queue and
runs from that, so you can go on editing. Adapters always come from the worker's own
installation.

Bundles wait in `<queue file>.store` until you collect them, and packed files are
unpacked there. Nothing deletes the store or the queue; remove both together when you
are done. `replay` of a run from a pack needs the store.

### Limits

* **One machine per queue file.** SQLite's WAL mode does not work on a network drive.
  Use shards between machines. `JobQueue` takes and returns plain JSON and checks its
  arguments, so that a server can offer the same calls over HTTP; there is none yet.
* **Submitting is running code.** An experiment names an adapter to import and
  programs to start. Let only people into the queue who may do that on the workers.
* The queue cannot tell a suspended worker from a dead one. If it wakes after its
  lease ended, it and the next worker can both use the bench until its next
  heartbeat, a third of `--ttl` later.
* Leases use the system clock. Setting it forward ends them early.
* A job that needs several of a resource can wait long behind jobs that need one.
* Mutation campaigns use shards, not the queue.

### Does it get faster?

Wall time from `submit` to the collected output, in seconds: median (range). Every
bundle of the first two rows was then checked with `crosslayer verify`.

| Suite | `suite -j 1` | 1 worker | 2 workers | 3 workers | `suite -j 3` |
|---|---|---|---|---|---|
| reference: 6 experiments of about 0.5 s, 5 rounds | 6.0 (3.8-9.3) | 8.7 (6.1-10.9) | 6.5 (5.3-9.1) | 8.8 (6.2-11.3) | 7.1 (4.8-8.6) |
| `rv32i-quark`: 32 experiments of about 0.5 s, 3 rounds | 19.2 (16.3-21.9) | 30.4 (28.4-43.6) | 23.3 (18.4-24.0) | 18.4 (16.9-21.0) | 10.7 (9.1-11.8) |
| synthetic: 12 experiments that only wait 3 s, 2 rounds | not run | 44.5, 47.7 | 25.1, 27.4 | 18.8, 19.6 | not run |
| the same 12, all needing one bench | not run | not run | not run | 48.2, 50.7 | not run |

Windows 11, 8 logical cores, Python 3.11, on a machine that other jobs kept 4 to 79 %
busy, so compare only large differences.

* **Short experiments gain nothing.** Starting workers costs a few seconds, and
  leasing, checking the inputs and verifying the bundle about 0.3 s per job. On one
  machine `suite -j 3` is faster than three workers.
* **Long experiments scale**: 2.4 times as fast with three workers for a wait of 3 s,
  and the fixed cost matters less the longer they are.
* **A scarce bench does not scale.** Three workers with one bench take as long as one.

Use the queue for benches that must not be shared, workers that may die, or several
people's suites on one machine; not to speed up a suite that fits in `-j N`.
