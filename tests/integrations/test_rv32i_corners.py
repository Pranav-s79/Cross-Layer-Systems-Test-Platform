"""Verification added because mutants survived: corner-case and trap programs,
exact pipeline timing, and the bugs they found in our own reference model and
testbench."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from crosslayer.core.errors import ConfigError
from crosslayer.core.orchestrator import ExperimentRunner, load_experiment, parse_experiment
from crosslayer.core.telemetry import read_events_jsonl
from crosslayer.core.verdict import Verdict
from crosslayer.integrations.rv32i.adapter import Rv32iAdapter, _documented_cpi
from crosslayer.integrations.rv32i.asm import assemble
from crosslayer.integrations.rv32i.cornerprog import TRAPS, counters_program, generate, trap_program
from crosslayer.integrations.rv32i.iss import BRANCH_MNEMONICS, COUNTERS, Model, decode, reads_result_of, redirects

from crosslayer.integrations.rv32i.profile import load_profile

EXPERIMENTS = Path(__file__).resolve().parents[2] / "experiments"
HAS_ICARUS = shutil.which("iverilog") is not None and shutil.which("vvp") is not None
needs_icarus = pytest.mark.skipif(not HAS_ICARUS, reason="Icarus Verilog is not installed")


# -- the corner program, on the reference model ---------------------------------------


def _corners():
    program = assemble(generate())
    return program, Model(program.image()).run()


def test_corners_is_fixed_fits_below_its_data_and_ends_cleanly():
    program, run = _corners()
    assert generate() == generate()
    assert len(program.image()) < 0xC000 - 2048  # the code ends below the lowest data access
    assert (run.halt, run.bus_errors, len(run.outputs)) == ("ebreak", [], 1)  # the stores after EBREAK never run


def test_corners_uses_every_register_as_source_and_destination():
    _, run = _corners()
    assert {r.rd for r in run.retires} == {r.rs1 for r in run.retires} == {r.rs2 for r in run.retires} == set(range(32))


def test_corners_takes_and_skips_every_branch_and_uses_the_top_immediate_bits():
    _, run = _corners()
    ways = {(r.mnemonic, r.next_pc != r.pc + 4) for r in run.retires if r.kind == "branch"}
    assert ways == {(m, t) for m in BRANCH_MNEMONICS for t in (True, False)}
    far = {k: [r.next_pc - r.pc for r in run.retires if r.kind == k and r.next_pc != r.pc + 4] for k in ("branch", "jal")}
    for offsets in far.values():  # a sign bit confused with the bit below it changes the target both ways
        assert max(offsets) >= 2048 and min(offsets) <= -1024
    stores = {r.mem_addr - 0xC000 for r in run.retires if r.kind == "store"}
    assert min(stores) == -2048 and max(stores) >= 2044


def test_corners_loads_both_signs_from_every_lane():
    _, run = _corners()
    for op in ("lb", "lh"):
        signs = {r.rd_val >> 31 for r in run.retires if r.mnemonic == op}
        assert signs == {0, 1}


# -- traps --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(TRAPS))
def test_each_trap_program_ends_at_its_instruction_in_the_reference_model(kind: str):
    run = Model(assemble(trap_program(kind)).image()).run()
    assert run.retires[-1].trap and not any(r.trap for r in run.retires[:-1])
    assert run.halt == ("ecall" if kind == "ecall" else kind.split("_")[0])
    assert run.outputs == [0x1234]  # nothing after the trap has any effect


def test_a_jump_to_a_misaligned_target_traps_at_the_jump_and_writes_nothing():
    """Our reference model used to run the jump and trap at its target; PicoRV32 was right."""
    for kind in ("misaligned_jal", "misaligned_jalr", "misaligned_branch"):
        last = Model(assemble(trap_program(kind)).image()).run().retires[-1]
        assert last.kind in ("jal", "jalr", "branch") and last.trap and last.rd == 0
    not_taken = assemble(".text\n    addi x1, x0, 1\n    .word 0x00009363\n    ebreak\n")  # bne x1, x0, +6: taken
    assert Model(not_taken.image()).run().halt == "misaligned"
    skipped = assemble(".text\n    .word 0x00001363\n    ebreak\n")  # bne x0, x0, +6: not taken, so no trap
    assert Model(skipped.image()).run().halt == "ebreak"


def test_program_names_are_validated():
    adapter = Rv32iAdapter()
    adapter.validate_parameters({"program": "corners"})
    adapter.validate_parameters({"program": "trap_ecall"})
    for bad in ("trap_nothing", "trap_", "corner"):
        with pytest.raises(ConfigError, match="unknown program"):
            adapter.validate_parameters({"program": bad})


def test_every_trap_kind_has_an_experiment():
    files = {p.stem: p for p in (EXPERIMENTS / "rv32i" / "traps").glob("*.yaml")}
    assert set(files) == set(TRAPS)
    for kind, path in files.items():
        assert load_experiment(path).parameters["program"] == f"trap_{kind}"


# -- exact timing -------------------------------------------------------------------


def test_redirects_and_interlocks_follow_the_encodings():
    def word(text: str) -> int:
        return assemble(f".text\nL:\n    {text}\n").words[0]

    assert redirects(word("jal x0, L"), 0, 0) and redirects(word("jalr x0, 0(x1)"), 0, 0)
    assert redirects(word("beq x1, x2, L"), 5, 5) and not redirects(word("beq x1, x2, L"), 5, 6)
    load = word("lw x5, 0(x1)")
    for text in ("add x1, x5, x2", "add x1, x2, x5", "sw x5, 0(x1)", "lw x1, 0(x5)", "beq x1, x5, L", "jalr x1, 0(x5)"):
        assert reads_result_of(word(text), load), text
    for text in ("addi x1, x2, 5", "lui x1, 40", "auipc x1, 40", "add x5, x1, x2"):  # 40 << 12 looks like rs1 = x5
        assert not reads_result_of(word(text), load), text


def _run(tmp_path: Path, core: str, program: str, faults=(), **parameters):
    doc = {"schema_version": 1, "name": "c", "adapter": "rv32i", "seed": 1, "timeout_s": 60,
           "parameters": {"core": core, "program": program, "max_cycles": 60_000, **parameters}, "faults": list(faults)}
    return ExperimentRunner(tmp_path / "runs").run(parse_experiment(doc, base_dir=tmp_path, source="t"))


def _mutant(mutant: str) -> dict:
    return {"name": "rtl_mutation", "params": {"id": mutant}}


def _failed(run) -> set[str]:
    return {r.contract.id for r in run.results if r.verdict is Verdict.FAIL}


@needs_icarus
@pytest.mark.parametrize("core", ["picorv32", "femtorv32-quark", "learnfpga-pipeline"])
def test_corners_pass_on_every_unmodified_core(tmp_path: Path, core: str):
    assert _run(tmp_path, core, "corners").verdict is Verdict.PASS


@needs_icarus
@pytest.mark.parametrize("kind", ["misaligned_lw_1", "misaligned_sh_3", "misaligned_jalr", "illegal_mul", "ecall"])
def test_picorv32_takes_the_traps_the_model_predicts(tmp_path: Path, kind: str):
    assert _run(tmp_path, "picorv32", f"trap_{kind}").verdict is Verdict.PASS


@needs_icarus
def test_a_needless_stall_fails_only_the_timing_contract(tmp_path: Path):
    """The pipeline stalls although LUI reads no register: every result is right, one cycle late."""
    run = _run(tmp_path, "learnfpga-pipeline", "corners", [_mutant("pipeline6.v:115:43:logic")])
    assert _failed(run) == {"rv32i.exact_timing"}


@needs_icarus
def test_the_pipeline_monitor_sees_a_real_instruction_encoded_like_a_bubble(tmp_path: Path):
    """The core's bubble is `add x0, x0, x0`; the monitor once dropped the instruction too."""
    path = tmp_path / "p.s"
    body = "    add x0, x0, x0\n    addi x5, x5, 1\n" * 40
    path.write_text(f".text\n    li x17, 0x10000000\n    li x6, 0xC000\n    sw x5, 0(x6)\n    lw x7, 0(x6)\n{body}"
                    "    sw x5, 0(x17)\n    jal x0, e\ne:  ebreak\n", encoding="utf-8")
    run = _run(tmp_path, "learnfpga-pipeline", str(path))
    assert run.verdict is Verdict.PASS
    events = read_events_jsonl(run.bundle_dir / "normalized_events.jsonl")
    assert sum(e.attributes.get("rv.insn") == 0x33 for e in events) == 40


@needs_icarus
def test_an_instruction_the_core_should_have_flushed_cannot_hide_from_the_monitor(tmp_path: Path):
    """Wrong-path instructions executed because decode ignores the flush still retire in the trace."""
    run = _run(tmp_path, "learnfpga-pipeline", "corners", [_mutant("pipeline6.v:199:24:bit")])
    assert run.verdict is Verdict.FAIL and _failed(run) & {"rv32i.redirect_followed", "rv32i.reference_path"}


def test_documented_cycles_follow_the_upstream_table():
    """PicoRV32's README: 3 for ALU, JAL and a branch not taken, 5 for memory and a taken branch, 6 for JALR, 4-14 for shifts."""
    cycles = load_profile("picorv32").cycles
    assert cycles is not None

    def cpi(text: str, a: int = 0, b: int = 0) -> int:
        word = assemble(f".text\nL:\n    {text}\n").words[0]
        return _documented_cpi(cycles, decode(word), {"insn": word, "rs1v": a, "rs2v": b})

    assert [cpi(t) for t in ("add x1, x2, x3", "addi x1, x2, 5", "lui x1, 5", "jal x1, L", "jalr x1, 0(x2)")] == [3, 3, 3, 3, 6]
    assert [cpi("lw x1, 0(x2)"), cpi("sb x1, 0(x2)"), cpi("beq x1, x2, L", 5, 5), cpi("beq x1, x2, L", 5, 6)] == [5, 5, 5, 3]
    assert [cpi(f"slli x1, x2, {n}") for n in (0, 1, 3, 4, 5, 31)] == [4, 5, 7, 5, 6, 14]
    assert cpi("sra x1, x2, x3", 0, 32 + 31) == 14, "only the low five bits count"
    assert cpi("fence") == 0, "not in the table, so not judged"


@needs_icarus
@pytest.mark.parametrize("mutant, alone", [
    ("picorv32.v:1647:8:drop", True),  # LUI, AUIPC: the next fetch is asked for one cycle late
    ("picorv32.v:1835:47:const", True),  # a shift by 4 goes bit by bit
    ("picorv32.v:1813:41:sel_true", False),  # a branch decided on the last cycle's comparison
])
def test_only_fast_memory_shows_a_lost_cycle_or_a_late_comparison(tmp_path: Path, mutant: str, alone: bool):
    assert _run(tmp_path, "picorv32", "corners").verdict is Verdict.PASS
    assert _run(tmp_path, "picorv32", "corners", lookahead_memory=True).verdict is Verdict.PASS
    assert _run(tmp_path, "picorv32", "corners", [_mutant(mutant)]).verdict is Verdict.PASS
    failed = _failed(_run(tmp_path, "picorv32", "corners", [_mutant(mutant)], lookahead_memory=True))
    assert failed == {"rv32i.documented_cycles"} if alone else failed


@needs_icarus
def test_read_data_that_the_core_forgot_to_latch_is_noticed(tmp_path: Path):
    """The testbench used to hold read data after the answer, which PicoRV32 must not rely on."""
    assert _run(tmp_path, "picorv32", "corners", [_mutant("picorv32.v:384:71:sel_true")]).verdict is not Verdict.PASS


def test_lookahead_memory_is_refused_where_it_means_nothing(tmp_path: Path):
    adapter = Rv32iAdapter()
    with pytest.raises(ConfigError, match="true or false"):
        adapter.validate_parameters({"lookahead_memory": 1})
    with pytest.raises(ConfigError, match="memory_latency"):
        adapter.validate_parameters({"lookahead_memory": True, "memory_latency": 2})


@needs_icarus
def test_lookahead_memory_needs_a_core_that_declares_its_cycles_and_no_slow_memory(tmp_path: Path):
    for core, faults in (("femtorv32-quark", []), ("picorv32", [{"name": "mem_wait_states"}])):
        run = _run(tmp_path, core, "corners", faults, lookahead_memory=True)
        assert run.verdict is Verdict.ERROR and "lookahead_memory" in str(run.manifest), core


# -- counters and reset -------------------------------------------------------------


def test_the_model_knows_only_counter_reads_that_discard_the_value():
    run = Model(assemble(counters_program()).image()).run()
    assert run.halt == "ebreak" and {r.mnemonic for r in run.retires if r.kind == "counter"} == set(COUNTERS.values())
    assert {r.rs1 for r in run.retires[:31]} == set(range(1, 32)), "every register is read before one is written"
    assert decode(0xC00020F3).kind == "illegal", "rdcycle x1: the model cannot know the value"


@needs_icarus
@pytest.mark.parametrize("mutant", [None, "picorv32.v:1079:104:logic", "picorv32.v:1084:80:const", "picorv32.v:1478:8:neg"])
def test_counters_retire_and_reset_leaves_every_register_alone(tmp_path: Path, mutant: str | None):
    run = _run(tmp_path, "picorv32", "counters", [_mutant(mutant)] if mutant else [])
    assert run.verdict is (Verdict.FAIL if mutant else Verdict.PASS)


@needs_icarus
def test_a_core_that_ignores_misalignment_fails_only_the_trap_programs(tmp_path: Path):
    """With the misaligned-access check disabled, nothing but the trap programs notices."""
    check = next(m for m in Rv32iAdapter().mutants({"core": "picorv32"}, tmp_path)
                 if m.operator == "if_false" and m.source_line.startswith("if (mem_wordsize == 0 && reg_op1[1:0] != 0)"))
    fault = {"name": check.fault.name, "params": dict(check.fault.params)}
    assert _run(tmp_path, "picorv32", "corners", [fault]).verdict is Verdict.PASS
    assert "rv32i.clean_halt" in _failed(_run(tmp_path, "picorv32", "trap_misaligned_lw_2", [fault]))
