# Log analysis

The `textlog` adapter turns existing line-oriented text logs into events.
Each log format is described by a YAML **log profile**, so a new format needs
no Python. It runs in analyze mode only: it reads logs, it does not run a
system, and it has no faults.

## Try it

```sh
crosslayer suite experiments/textlog/suite.yaml --out runs
```

The example is a **synthetic** two-source fixture: a client log in UTC and a
server log in local time, without a year, on a clock 250 ms ahead. Two of its
three contracts join the logs by request id.

| Experiment | Expected | Result |
|---|---|---|
| `baseline.yaml` | PASS | 24 events (12 per log), 0 parse diagnostics, 3/3 contracts PASS |
| `slow_reply.yaml` | FAIL | `demo.request_answered` FAIL: `request=1003: response 'response.sent' after 182 ms, limit 100 ms` |

The 5G example is also explicitly **synthetic**. Its formats and provenance
are recorded in [`experiments/5g-logs/README.md`](../experiments/5g-logs/README.md).
It reads Open5GS AMF/SMF and OCUDU gNB logs, joins NGAP UE id pairs, and checks
registration, PDU-session setup, and RRC state order. The suite includes one
dropped, delayed, and reordered message variant; each fails only its target
contract.

```sh
crosslayer suite experiments/5g-logs/suite.yaml --out runs
```

## Experiment

List every log in `inputs`, then give exactly one source per input:

```yaml
adapter: textlog
inputs: [logs/client.log, logs/server.log]
parameters:
  sources:
    - {input: logs/client.log, profile: synthetic_client}
    - {input: logs/server.log, profile: synthetic_server, utc_offset: "+01:00", year: 2026, offset_ms: 250}
  joins:
    - name: ngap_ue
      keys: [ran_ue_ngap_id, amf_ue_ngap_id]
      fallback_window_ms: 250
contracts: [contracts.yaml]
```

| Key | Required | Meaning |
|---|---|---|
| `input` | yes | The file, as written in `inputs` (relative to the experiment) |
| `profile` | yes | A built-in profile name, or a path to a `.yaml` profile relative to the experiment |
| `offset_ms` | no | How far this source's clock is ahead of the reference clock; subtracted from every timestamp. Default 0 |
| `utc_offset` | no | `+HH:MM` offset of the timestamps; overrides the profile's |
| `year` | no | Year for timestamps without one; overrides the profile's |

`utc_offset` and `year` describe one capture, not the format, so they can be
given here. Each input is copied to `raw_artifacts/` under its file name; two
inputs with the same file name are rejected. A `.gz` input is decompressed and
stored without the suffix (`ran.log.gz` becomes `raw_artifacts/ran.log`), so
event line references point at the text the profile read. The source's stats in
`normalized` record `input_sha256` (the file as given) and `artifact_sha256`
(the stored text); a corrupt or truncated archive is a config error naming
the input.

### Composite correlation joins

`joins` is optional. A join derives one correlation id from exactly two ids
emitted by profiles. An event containing both ids gets an exact, high-confidence
join. An event missing one or both ids gets the join only when every compatible
anchor inside `fallback_window_ms` has the same pair. If two different pairs
are possible, the event stays unjoined.

Every joined event records the method, ids, and confidence under
`confidence_metadata.correlation_joins.<name>`. A time fallback also records
the configured window, time delta, and anchor event id. Normalization statistics
count exact, fallback, ambiguous, and unmatched events for each join. Built-in
profiles list possible derived ids in `derived_correlation`, so contract lint
can validate `correlate_by` and `group_by` uses.

The 5G example (`experiments/5g-logs/`) checks that joins keep UEs apart:
`two_ues` registers two UEs one second apart, with the gNB host clock 40 ms
ahead (`offset_ms: 40`), and passes; in its variant only UE 2's Registration
complete is missing, and `5g.registration_completes` fails for UE 2 alone.
The fallback is per window, so UEs that attach within one window of each
other leave id-less lines unjoined (counted as ambiguous) and the contracts
that need them INCONCLUSIVE, never joined by guess.

A deadline that runs past the end of the capture is unresolved, not a
violation: the answer may have come after the log ends. The 5G registration
contract also requires a later procedure as evidence, so a truncated capture
is INCONCLUSIVE.

### A log that is still being written

`crosslayer monitor LOG --raw --adapter textlog --set profile=NAME --follow`
evaluates contracts on one growing log ([streaming.md](streaming.md#raw-logs)).

## Profile

Built-in profiles live in `crosslayer/integrations/textlog/profiles/<name>.yaml`.

```yaml
schema_version: 1
name: my_server
source_system: my-server            # recorded on every event
subsystem: server                   # default for every rule
timestamp:
  group: ts                         # named group holding the timestamp
  format: "%b %d %H:%M:%S.%f"       # strptime format
  utc_offset: "+01:00"              # optional here; required here or in the source unless the format has %z
  year: 2026                        # optional here; required here or in the source if the format has no year
clock: {source: server host wall clock, sync: none, resolution_ms: 1}
derived_correlation: [ngap_ue]        # optional ids produced by parameters.joins
skip: ['^#']                        # lines dropped silently (counted)
continuation: '^\s'                 # optional: matching lines extend the previous record
unmatched: diagnostic               # or: ignore
rules:                              # first match wins
  - name: replied
    match: '^(?P<ts>\w{3} [ \d]\d \S+) api-server\[\d+\]: INFO replied request=(?P<req>\d+) status=(?P<status>\d{3})$'
    event_type: response.sent
    severity: info                  # optional, default info
    subsystem: server               # optional
    attributes:
      app.status: {group: status, type: int}   # str | int | hex | float
      app.raw: status                          # shorthand for type str
    correlation:
      request: req                  # or {group: req, type: int | hex | str}
```

* `match` is a Python regex searched in the line; anchor it with `^` and `$`.
* Every rule's `match` must define the timestamp group and every group it references.
* `hex` and `int` correlation ids are stored in decimal, so `0x1F` and `31` join.
* An optional group that does not take part in a match leaves its attribute out.
* Unknown keys, bad regexes, bad names and bad types are config errors that name the field.

## Multi-line records

With `continuation: <regex>` in the profile, every line that matches it belongs
to the record before it (a stack trace, a wrapped message). Rules still match
the first line only. The record becomes one event numbered by its first line,
with two extra attributes when it has continuation lines:

| Attribute | Value |
|---|---|
| `log.lines` | Lines the record spans, first line included |
| `log.continuation` | The continuation lines, without line endings, joined by `\n` |

A continuation line is tested after `skip` and before the rules, so write the
regex narrowly. A blank line, a skipped line, or a line that is not UTF-8 ends
the record. A continuation line with no open record is unmatched (a diagnostic,
or silent with `unmatched: ignore`). The continuation lines of a record that
failed to convert are counted under `continuation` in the source's stats and
add no further diagnostic.

## Events

| Field | Value |
|---|---|
| `event_id` | `<file name>:<line>` |
| `raw_artifact_ref` | `raw_artifacts/<file name>#L<line>` |
| `timestamp_ns` | Nanoseconds since the Unix epoch (UTC), after `utc_offset` and `offset_ms` |
| `source_system`, `subsystem`, `severity` | From the profile and rule |
| `attributes` | The rule's attributes plus `log.source` (the profile name) |
| `correlation_ids` | The rule's correlation ids |
| `confidence_metadata` | `timestamp_source: log_text`, `utc_offset`, `offset_ms`, `clock`, and `assumed_year` when the year came from configuration |

Events from all sources are ordered by time; ties keep source order, then line order.

## Lines that do not become events

Nothing crashes. `normalization.json` counts each case per source.

| Line | Result |
|---|---|
| Blank | Counted as `blank` |
| Matches `continuation` | Folded into the previous record, counted as `continuation` |
| Matches a `skip` regex | Counted as `skipped` |
| No rule matches | Diagnostic, or counted as `unmatched` with `unmatched: ignore` |
| A value or timestamp does not convert | Diagnostic naming the rule and field |
| Not valid UTF-8 | Diagnostic |

## Validation

| When | What |
|---|---|
| `plan()`, before a bundle exists | Source keys and types, profiles, input files, duplicate file names, `utc_offset` and `year` |
| Start of `collect` | Every input has exactly one source and every source is an input; otherwise the run is ERROR |

The runner does not give plan-time hooks the experiment's `inputs`, so the
last check runs at `collect`.

## Limits

* A rule matches one line; a multi-line record is folded in by `continuation`, not matched as a whole.
* Microsecond resolution (`%f`).
* Fixed UTC offsets: a capture that crosses a daylight-saving change must be split.
* Clock offsets are constant per source; no drift correction.
* `%b` and `%a` use the process's `LC_TIME` locale (English unless the process changes it).

## Adding a format

1. Draft a profile from a sample and keep it next to your experiment:

   ```sh
   crosslayer new profile my_server --from server.log
   ```

   It finds the timestamp, turns the numbers, addresses, quoted texts and `key=value` pairs that vary into
   typed groups, writes a rule for each kind of line (the 100 most frequent), and lists lines that no rule
   matches. The draft reads the sample as it is, but it is a guess: rename the rules, delete the ones you do
   not need, put units into attribute names (`took_ms`), and check which values became correlation ids.
   A log without year or time zone needs them in the profile or in the source.
2. Write an experiment with one source per input and run it; fix diagnostics until `parse_diagnostics` is 0.
3. Add contracts with a PASS and a FAIL case each, and check them with
   `crosslayer test-contracts ... --require-coverage`.
