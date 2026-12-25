# Run bundle format (version 1)

Every run writes `<output>/<run_id>/`, where
`run_id = <UTC start YYYYMMDDTHHMMSSZ>-<first 8 hex of config hash>[-n]`.

| File | Contents |
|---|---|
| `manifest.json` | Verdict, timings, config hash, adapter, faults (with true targets), `ground_truth` if declared, the top three localization hypotheses, event count and fingerprint, contract tallies, errors, and SHA-256 of every other file. Written last. |
| `configuration.yaml` | The resolved experiment with **every contract inlined**, so a replay checks exactly the same contracts. |
| `versions.json` | CrossLayer version and git revision, Python, OS, adapter description, capabilities, and the build under test (`environment.build`) if `CROSSLAYER_BUILD` is set (at most 200 printable characters). |
| `raw_artifacts/` | Untouched output of the system. Evidence points here (`raw_artifacts/sim.log#L315`). |
| `normalized_events.jsonl` | One event per line, time-ordered: exactly what the contracts saw. |
| `normalization.json` | Adapter stats and lines that could not be parsed. Coverage bins, if the adapter reports them, are under `stats.coverage` as `{group: {bin: hits}}`. |
| `contracts.json` | Each contract's definition and full result, with findings and evidence. |
| `violations.json` | FAIL results only. |
| `localization.json` | Ranked fault hypotheses: subsystem, interface, probability, evidence, counter-evidence, status and its reason ([fault localization](fault-localization.md)). |
| `timings.json` | Seconds per runner stage: plan, build, execute, collect, normalize, evaluate, write (`write` covers events, normalization, contracts, violations). Stages that did not run are 0. Not part of the fingerprint. |
| `report.md` | Summary: contract table, stage timings, owners needing attention, violations in order, inconclusive contracts, and coverage bins hit and never hit. |
| `report.html` | The run on one page, readable offline ([The run report](#the-run-report)). |
| `junit.xml` | One test case per contract. FAIL → `failure`, ERROR → `error`, INCONCLUSIVE, SKIPPED, and warn-only FAIL → `skipped`. Each case has `severity`, `boundary` (`source -> destination`) and `version` properties. |
| `replay.sh` | POSIX shell version of `crosslayer replay`; its header lists the expected verdict, fingerprint, and unbundled dependencies. |
| `work/` | Scratch space. Not indexed. |

## The run report

`report.html` is one file: no server, no network, and complete without its
script, which only adds a filter to the list of contracts. It opens with the
outcome in a sentence, and then shows, in this order:

| Section | Shows |
|---|---|
| What failed | Each contract that failed, errored or could not be decided, in the order it went wrong, with the raw line behind it |
| Where it likely started | The [localization](fault-localization.md) ranking, with the contracts that speak for and against each subsystem |
| Timeline | Events per subsystem over the run, each violation numbered as in the table below it |
| System map | Subsystems and the boundaries between them; boundaries with a failing contract are thick and red |
| All contracts | Every contract with its verdict, boundary, owner and result |
| Run details | Versions, seed, configuration hash, injected faults, time per stage, and the command that replays the run |

Sections with nothing to show are left out. Every number in a picture is also in
a table. A verdict is always an icon and a word, text has a contrast of at least
4.5:1 in light and dark mode, and the page works from the keyboard, on a phone
and on paper. The dashboard, the mutation report and the web service use the same
style (`crosslayer/core/artifacts/web.py`).

## Hashes

* **Config hash:** SHA-256 of the effective experiment, without absolute
  paths and with input files replaced by content hashes. The same experiment
  on two machines gives the same hash; any change to seed, parameters,
  faults, or contracts changes it.
* **Event fingerprint:** SHA-256 of the normalized events without `run_id`.
  Same config on a deterministic system gives the same fingerprint
  (`crosslayer compare` checks this).
* **Replay:** `crosslayer replay <bundle> [--out DIR] [--json]` re-runs
  `configuration.yaml` on any OS, then compares config hash and event
  fingerprint with the original. Exit 0 if both match, 1 otherwise. `--json` prints
  `config_hash_match` and `fingerprint_match`.
* **Replay a directory:** `crosslayer replay DIR --all [--out DIR] [--json]` replays every
  bundle under `DIR` (replays go to `DIR/replays`, which later passes skip) and prints one line
  per bundle with config hash and fingerprint `match` or `DIFFERENT`, then a total. A bundle
  that cannot be replayed (for example no `configuration.yaml`) is listed as `ERROR` and counts
  as differing. Exit 0 if all match, 1 if any differs, 4 if `DIR` has no bundles. `--json`
  prints `bundles` (each with `ok`), `total` and `differ`.
* **Summary:** `crosslayer show <bundle> [--limit N] [--json]` prints the verdict, per-contract table, first violations, and the first failing event (raw line, plus observed vs reference values for attribute pairs named `<p>.ref_<n>` / `<n>_ref`) from `manifest.json`, `contracts.json` and `normalized_events.jsonl`. `--json` adds it as `first_failure`. It runs nothing.
* **One contract:** `crosslayer show <bundle> --contract ID [--limit N] [--json]` prints that contract's severity, owner, boundary, stats and findings (`--limit` caps the findings, default 5). Each evidence reference is resolved to the raw line it points at, or to the event's attributes when the raw file is missing. An unknown id exits 4 and lists the bundle's contract ids.
* **Diagnosis trail:** `crosslayer show <bundle> --diagnosis [--json]` adds the trail `crosslayer diagnose` wrote to `<bundle>.diagnosis/diagnosis.json`: each action run with its verdict and outcome, the probability of the suspect it left on top before and after (the first step starts from the localization), and the final suspect. A bundle never diagnosed prints `diagnosis none`; with `--json`, `diagnosis` is `null`. An unreadable trail exits 4 naming the file. Without the flag the output is unchanged.
* **Why verdicts differ:** `crosslayer compare BASE CAND --explain [--json]` adds, under each contract whose verdict changed, both sides' summary and first finding with its evidence resolved like `show --contract` (raw line, or event attributes). A contract missing from one bundle shows `(contract not in this bundle)`. With `--json` each changed delta gains an `explanation` with `baseline` and `candidate` objects (`null` when absent). Exit codes are unchanged: 1 on a regression, 4 for an unreadable bundle.
* **File index:** `crosslayer verify <bundle> [--json]` reports missing, modified, or
  unexpected files, each as `missing: PATH`, `modified: PATH` or `unexpected: PATH`.
  `--json` prints `intact` and `problems`. Exit 0 if intact, 1 if any problem, 4 if the
  bundle or its manifest cannot be read. It also accepts an exported `.zip` (below).
* **Signature:** `crosslayer sign <bundle> --key FILE` writes `manifest.json.sig`, and `crosslayer verify <bundle>
  --signers FILE` also requires one by a listed key ([security](security.md#signed-bundles)). It is the only file
  besides `work/` that the manifest does not list.
* **Many bundles:** `crosslayer verify PATH... [--json]` takes several bundles, zips or directories (a directory
  is searched for bundles as `index add` does; diagnosis follow-ups are skipped). It prints `ok`, `FAIL` (with the
  problems) or `error` per bundle and a total. `--json` prints `{"ok", "bundles": [{"bundle", "intact", "problems",
  "error"}]}`. Exit 1 if any bundle has problems; 4 if any path or archive is unreadable, or a directory holds no
  bundle (4 wins over 1). A single bundle or zip prints the output above.
* **Export:** `crosslayer export <bundle> [--out FILE|DIR] [--no-verify] [--json]` writes `<run_id>.zip` beside the
  bundle: a `README.md` (verdict, config hash, top hypotheses, verify and replay commands) and the
  bundle under `<run_id>/`, without `work/`. It refuses a bundle that fails `verify`. Entries are
  sorted with a fixed timestamp, so exporting twice gives identical bytes. Export then re-verifies the
  file it wrote; on any problem it deletes the archive, lists the problems and exits 1 (`--no-verify`
  skips this for very large bundles). `crosslayer verify X.zip`
  unpacks to a temporary directory and checks it like a bundle directory; it exits 4 for an unsafe
  path (absolute or `..`), a missing or second bundle, or a file that is not a zip, and reports
  other files in the archive as `unexpected:`.

Across many bundles: [`crosslayer index`](run-index.md) records them in SQLite.

Planned: `dependency_graph.json` and `diagnosis.json` (Phase 7).
