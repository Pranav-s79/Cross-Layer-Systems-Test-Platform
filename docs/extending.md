# Extending CrossLayer

Where to plug in, smallest change first. Every extension ships with tests
([testing.md](testing.md)) and a short docs update.

## Extension points

| To add | Do this | Core changes? |
|---|---|---|
| **A contract** | Add it to a contracts YAML file, plus a PASS and a FAIL case in the contract tests | No |
| **A fault** | Implement it in the system or adapter, declare a `FaultSpec` with its true target, add an experiment with `expect: fail` to the suite | No |
| **A CPU core** | Add `cores/<name>/core.yaml` with its RTL and testbench, or point `parameters.core` at one anywhere ([rtl-verification.md](rtl-verification.md#core-profiles)) | No |
| **A CPU trace format** | Subclass `TraceSource` in `integrations/rv32i/traces/` and add it to `sources()`; list it in a core profile's `trace` ([rtl-verification.md](rtl-verification.md#trace-sources)) | No |
| **A log format** | Add `integrations/textlog/profiles/<name>.yaml`, or point a source's `profile` at any profile file ([log-analysis.md](log-analysis.md)) | No |
| **A new system** | `crosslayer new adapter NAME`, then follow [writing-an-adapter.md](writing-an-adapter.md) | No |
| **A lint check** | Add a code to `core/contracts/lint.py` (or `core/orchestrator/lint.py` for experiments) and to the table in [tooling.md](tooling.md) | Yes, small |
| **A rule kind** | Subclass `Rule` in `core/contracts/rules.py` with `@register_rule` (`parse`, `start`, `selectors`, `requirements`) and its `RuleState` (`feed`, `finish`; [streaming.md](streaming.md)), add it to `_RULES` in `core/schemas.py`, regenerate schemas, document it in [contract-language.md](contract-language.md) | Yes |
| **A CLI command** | Add a subparser in `crosslayer/cli.py` | Yes, small |

The first six need no core changes. That's the design goal: each new domain
plugs in from outside, and `test_import_boundary.py` keeps it that way.

## Rules for any extension

- Validate early: bad config fails at load or `plan()`, before anything runs.
- No vacuous passes: a rule with nothing to check is INCONCLUSIVE.
- Every finding links to evidence (events and raw log lines).
- No new runtime dependencies (the core uses only the standard library and PyYAML).

## Where it's going

The active milestone queue is [milestones.md](milestones.md); small, scoped items are in [backlog.md](backlog.md). The larger direction is
in the [roadmap](../ROADMAP.md):

| Next | What it adds | Built from |
|---|---|---|
| Phase 3 · More cores | Trace formats beyond RVFI (commit logs, waveform signal maps), a second core, and a pipelined third | Core profiles (`includes`, `top`, `memory_images`, `pipeline`) + trace-source plugins + `describe_for` |
| Phase 4 · 5G logs | Join RAN and core logs by UE ids; registration and session contracts | A new adapter in analyze mode |
| Phase 8 · Guided experiments | Pick the experiment that separates the top hypotheses (most localization misses are a bad producer vs a bad consumer on one boundary) | `localization.json` + suites |
| Phase 10 · Streaming | Traces too large for memory | Rules rewritten as incremental state machines |
