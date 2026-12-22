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
