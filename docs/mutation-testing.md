# Mutation testing

A verification environment that passes says little until it has been seen to
fail. `crosslayer mutate` plants many small faults in the design, one at a time,
runs your experiments against each, and reports which faults nothing noticed.
Every survivor is a missing check, a missing stimulus, or a change that makes no
difference.

```sh
crosslayer mutate experiments/rv32i-mutation/quark.yaml --out runs -j auto
crosslayer mutate experiments/rv32i-mutation/quark.yaml --sample 40      # a seeded random subset
crosslayer mutate experiments/rv32i-mutation/quark.yaml --list           # show the mutants, run nothing
crosslayer mutate experiments/rv32i-mutation/quark.yaml --only femtorv32_quark.v:258:25:sel_true
crosslayer mutate experiments/rv32i-mutation/quark.yaml --min-score 0.98 # exit 1 below 98 %
```

It writes `results.json`, `report.md` and `report.html` to a new directory
under `--out`.

## Results

Every mutant the generator offers for three RISC-V cores was run (Windows 11, 8 logical cores, Python
3.11, Icarus Verilog, six mutants at a time):

| Core | Mutants run | Same build as the original | Reviewed as equivalent | Detected | Time |
|---|---|---|---|---|---|
| FemtoRV32 Quark | 286 | 0 | 2 | 284 of 284 | 3 min |
| Five-stage pipeline | 334 | 0 | 15 | 319 of 319 | 5 min |
| PicoRV32 | 1,179 | 131 | 209 | 839 of 839 | 20 min |

PicoRV32 has many equivalents because most of its options (compressed instructions,
interrupts, co-processors) are off here, and code for them has no effect. Counting
all reviewed equivalents as missed, its score would be 80.1 %.

These scores describe the battery after it was improved with the survivors of
earlier campaigns, so they are not an estimate for a new design. They also cover
only the fault types below: single, small, permanent changes to the RTL. A high
score does not show that the design is correct.

### What the survivors led to

The first campaigns found faults that the self-test and random programs let
through. Closing those gaps added a corner-case program, one program per trap,
`FENCE`, slow memory, and contracts for exact pipeline timing, side effects of a
trap, missing output and the memory handshake. The work also exposed real bugs:

- The reference model handled misaligned jumps wrongly.
- The pipeline's testbench monitor dropped a real `add x0, x0, x0`.
- FemtoRV32 Quark decodes `FENCE` as `JAL`. It is kept as an expected failure in
  `experiments/rv32i-quark/fence.yaml`.

The first complete campaign on PicoRV32 left 65 survivors. Each was reviewed against
the source: 22 change nothing that a program could rely on, and 43 were gaps:

| Gap | Survivors | Closed by |
|---|---|---|
| A lost cycle or an instruction fetched twice | 16 | the cycles that PicoRV32 documents, checked exactly ([documented cycles](rtl-verification.md#documented-cycles)) |
| Counter instructions (`RDCYCLE`, ...) were never run | 20 | `experiments/rv32i/counters.yaml` |
| Memory was too slow, and held read data after the answer | 5 | memory on the look-ahead port; read data is unknown outside the answer |
| Nothing read `x2` before writing it after reset | 2 | `counters.yaml` reads every register first |

### Localization on the same mutants

Each caught mutant with a known location also scores fault localization. The
hand-written faults in `experiments/` are much easier than these:

| Core | Scored | True subsystem first | In the top three | "Confident" and right |
|---|---|---|---|---|
| FemtoRV32 Quark | 224 | 161 (72 %) | 186 (83 %) | 42 of 43 |
| Five-stage pipeline | 302 | 192 (64 %) | 219 (73 %) | 43 of 44 |
| PicoRV32 | 565 | 158 (28 %) | 237 (42 %) | 0 of 9 |

**On PicoRV32 the built-in ranking is poor, and its few confident calls were all
wrong.** Half of the scored faults there are in the decoder. A wrongly decoded
instruction gives a wrong result or an unexpected stop, so the ranking blames the ALU
or the core as a whole. [Learning from past faults](fault-localization.md#learning-from-past-faults)
helps here.

On the pipeline, guided follow-up experiments raised first place only from 192 to
194, so they are not worth their time there.

## Campaign file

```yaml
schema_version: 1
name: rv32i-quark
battery:                       # run in this order until one catches the mutant
  - {id: selftest, path: ../rv32i-quark/baseline.yaml}
  - {id: random, path: ../rv32i-quark/random_programs.yaml, seeds: {count: 4}}
parameters: {max_cycles: 60000}   # merged into every experiment of the battery
timeout_s: 30                  # per run
seed: 1
sample: 200                    # optional: a seeded random subset
operators: [rel, arith]        # optional: only these
diagnose: true                 # optional: guided follow-ups on every localized catch
equivalent:                    # reviewed by a person: no test can detect it
  - id: "femtorv32_quark.v:133:71:index"
    line: "wire        LT  = (aluIn1[31] ^ aluIn2[31]) ? aluIn1[31] : aluMinus[32];"
    reason: "bits 31 and 32 of the difference are equal whenever LT uses this one"
challenge:                     # more experiments, run only against reviewed equivalents
  - {id: slower, path: ../rv32i-quark/fault_mem_wait_states.yaml}
```

Put the cheapest experiment first: most mutants fall to it. Battery experiments
must not declare a fault.

## How a mutant is judged

The unmodified design runs the whole battery first and has to PASS, so a broken
test cannot count as a detection.

| Status | Meaning | In the score |
|---|---|---|
| `killed` | A contract FAILs | detected |
| `timeout` | The mutated design never finishes, twice | detected |
| `survived` | Every experiment passes | not detected |
| `inconclusive` | No contract fails, but not all could be judged | not detected |
| `error` | The harness could not run it | not detected |
| `stillborn` | The compiler rejects it | excluded |
| `identical` | It builds to exactly the original artifact | excluded |
| `equivalent` | A person reviewed it, and it passed the challenge | excluded |

`score_unreviewed` counts reviewed equivalents as not detected, so you can see how
much of the score rests on review.

A review is a claim, and it is tested. A reviewed mutant must produce exactly the
original's events, timestamps included, on every battery and challenge experiment.
If it does not, the review was wrong and the command exits 1. A review whose source
line has changed since is stale, a config error (exit 4).

The command exits 1 if the score is below `--min-score`, if a mutant ended in
`error`, or if a review was wrong.

`--junit PATH` also writes JUnit XML for CI dashboards: one test case per mutant
(classname = campaign, name = mutant id), written before the exit code is decided.

| Mutant status | JUnit |
|---|---|
| `killed`, `timeout` | passes |
| `survived`, `inconclusive` | `<failure>` naming the mutant, with its source line and the change |
| `error` | `<error>` with the harness note |
| `stillborn`, `identical`, `equivalent` | `<skipped>` (excluded from the score) |

The report does not apply `--min-score`; the exit code does. A directory or
unwritable `PATH`, or `--list`, is a config error (exit 4) before anything runs.
`crosslayer merge` does not write it.

## Fault types (RTL)

| Operator | Change |
|---|---|
| `rel` | negate a comparison |
| `logic`, `bit` | swap `&&`/`\|\|`, swap `&`/`\|`, turn `^` into `\|` |
| `arith`, `shift` | swap `+`/`-`, reverse a shift or make it logical |
| `neg` | delete a `!` or `~` |
| `if_not`, `if_false` | negate an `if` condition, or make it never true |
| `sel_true`, `sel_false` | make `? :` always choose the same side |
| `const` | flip the lowest bit of an integer |
| `index` | select the neighbouring bit |
| `drop` | delete a nonblocking assignment |

A mutant's id is `file:line:column:operator`. It stays the same while the source
does.

## Other systems

An adapter supports campaigns by implementing `SystemAdapter.mutants`, which
returns `MutantSpec` objects, and by accepting each mutant's `fault`. If its build
result contains `details["fingerprint"]`, identical builds are recognized; if it
sets `details["rejected"]`, a mutant that cannot compile is told apart from a build
that broke. Only the `rv32i` adapter implements this today.
