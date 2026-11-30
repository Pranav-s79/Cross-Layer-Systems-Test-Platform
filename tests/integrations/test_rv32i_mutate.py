"""The Verilog mutation generator: one test per operator, the ambiguous syntax, and the real cores."""

from __future__ import annotations

import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from crosslayer.integrations.rv32i.mutate import OPERATORS, Mutation, Region, RegionError, apply, generate
from crosslayer.integrations.rv32i.profile import CoreProfile, load_profile

HAS_ICARUS = shutil.which("iverilog") is not None

START, END = "//<<\n", "//>>\n"

CORES = {
    "learnfpga-pipeline": Region("pipeline6.v", "module Processor (", "endmodule\n\n\nmodule SOC (", "core"),
    "femtorv32-quark": Region("femtorv32_quark.v", "module FemtoRV32(", "endmodule\n", "core", "bus"),
    "picorv32": Region(
        "picorv32.v", "module picorv32 #(",
        "endmodule\n\n// This is a simple example implementation of PICORV32_REGS.", "core"),
}


def mutations(code: str, *operators: str, defines: tuple[str, ...] = ()) -> list[Mutation]:
    text = f"{START}{code}\n{END}"
    found = generate("f.v", text, [Region("f.v", START, END, "s")], defines)
    return [m for m in found if not operators or m.operator in operators]


def results(code: str, *operators: str, defines: tuple[str, ...] = ()) -> list[str]:
    """What each mutation turns ``code`` into, in order."""
    text = f"{START}{code}\n{END}"
    return [apply(text, m)[len(START):-len(END) - 1] for m in mutations(code, *operators, defines=defines)]


def edits(code: str, *operators: str, defines: tuple[str, ...] = ()) -> list[tuple[str, str, str]]:
    return [(m.operator, m.original, m.replacement) for m in mutations(code, *operators, defines=defines)]


def always(body: str) -> str:
    return f"always @(posedge clk) {body}"


# -- operators -------------------------------------------------------------


@pytest.mark.parametrize("before, after", [
    ("==", "!="), ("!=", "=="), ("===", "!=="), ("!==", "==="), ("<", ">="), (">", "<="), (">=", "<"), ("<=", ">"),
])
def test_rel(before: str, after: str):
    assert results(f"assign x = a {before} b;", "rel") == [f"assign x = a {after} b;"]


def test_logic():
    assert results("assign x = a && b || c;", "logic") == ["assign x = a || b || c;", "assign x = a && b && c;"]


def test_bit_swaps_binary_operators_only():
    assert results("assign x = a & b | c ^ d;", "bit") == [
        "assign x = a | b | c ^ d;", "assign x = a & b & c ^ d;", "assign x = a & b | c | d;",
    ]
    assert results("assign x = &a;\nassign y = {|b, ^c};\nassign z = f(~&d, ~|e, ~^g);", "bit") == []
    assert results("assign x = a & |b;", "bit") == ["assign x = a | |b;"]
    assert results("assign x = a ~^ b;\nassign y = a ^~ b;", "bit") == []


def test_arith_leaves_signs_alone():
    assert results("assign x = a + b - c;", "arith") == ["assign x = a - b - c;", "assign x = a + b + c;"]
    assert results("assign x = -a;\nassign y = (+b);\nassign z = c ? -d : -e;", "arith") == []
    assert results("assign x = a * -b;", "arith") == []
    assert results("assign x = a - -b;", "arith") == ["assign x = a + -b;"]
    assert results("assign x = f(a) + m[i] + {b} + 2;", "arith") == [
        "assign x = f(a) - m[i] + {b} + 2;", "assign x = f(a) + m[i] - {b} + 2;", "assign x = f(a) + m[i] + {b} - 2;",
    ]


def test_shift():
    assert results("assign x = a << b;\nassign y = a >> b;\nassign z = a >>> b;", "shift") == [
        "assign x = a >> b;\nassign y = a >> b;\nassign z = a >>> b;",
        "assign x = a << b;\nassign y = a << b;\nassign z = a >>> b;",
        "assign x = a << b;\nassign y = a >> b;\nassign z = a >> b;",
    ]


def test_neg():
    assert results("assign x = !a & ~b;", "neg") == ["assign x =  a & ~b;", "assign x = !a &  b;"]
    assert results("assign x = ~&a | ~|b | ~^c | a ~^ b;", "neg") == []
    assert results("assign x = {!a, f(~b)};", "neg") == ["assign x = { a, f(~b)};", "assign x = {!a, f( b)};"]


def test_if_not():
    assert results(always("if (a && b) c = d; else if (e) c = f;"), "if_not") == [
        always("if (!(a && b)) c = d; else if (e) c = f;"),
        always("if (a && b) c = d; else if (!(e)) c = f;"),
    ]
    assert results(always("if (a && // why\n   b) c = d;"), "if_not") == [
        always("if (!(a && // why\n   b)) c = d;")]


def test_if_false_keeps_line_breaks():
    assert results(always("if (a) c = d;"), "if_false") == [always("if (1'b0) c = d;")]
    assert results(always("if\n (a && // why\n  (b\n)) c = d;"), "if_false") == [
        always("if\n (1'b0\n\n) c = d;")]


def test_sel_true_and_sel_false():
    code = "assign x = a == b ? c : d ? e : g;"
    assert results(code, "sel_true") == [
        "assign x = a == b || 1'b1 ? c : d ? e : g;", "assign x = a == b ? c : d || 1'b1 ? e : g;"]
    assert results(code, "sel_false") == [
        "assign x = a == b && 1'b0 ? c : d ? e : g;", "assign x = a == b ? c : d && 1'b0 ? e : g;"]


def test_sel_false_parenthesizes_a_condition_with_logical_or():
    # `a || b && 1'b0` would still be true when a is.
    assert results("assign x = y + (a || b ? c : d);", "sel_false") == [
        "assign x = y + ((a || b ) && 1'b0 ? c : d);"]
    assert results("assign x = e ? a || b ? 1'b0 : c : d;", "sel_false")[1] == (
        "assign x = e ? (a || b ) && 1'b0 ? 1'b0 : c : d;")
    assert results("assign x = (a || b) ? c : d;", "sel_false") == ["assign x = (a || b) && 1'b0 ? c : d;"]


@pytest.mark.parametrize("literal, flipped", [
    ("0", "1"), ("1", "0"), ("2", "3"), ("31", "30"), ("1_000", "1_001"),
    ("1'b0", "1'b1"), ("4'b 0110", "4'b 0111"), ("7'b001_0011", "7'b001_0010"), ("3'sd4", "3'sd5"),
    ("32'h ffff_fffe", "32'h ffff_ffff"), ("8'HA", "8'HB"), ("8'ha", "8'hb"), ("6'o17", "6'o16"), ("'b10", "'b11"),
    ("4 'd9", "4 'd8"), ("3'b1??", "3'b0??"), ("4'b10zx", "4'b11zx"), ("8'b1?_?", "8'b0?_?"), ("8'h4x", "8'h5x"),
])
def test_const(literal: str, flipped: str):
    assert results(f"assign x = y + {literal};", "const") == [f"assign x = y + {flipped};"]


@pytest.mark.parametrize("literal", ["'bx", "32'bz", "1'b?", "4'dx", "1.5", "1e3"])
def test_const_skips_literals_without_a_known_digit(literal: str):
    assert results(f"assign x = y * {literal};", "const") == []


def test_const_in_case_labels():
    code = always("casez (op)\n 2'b1?, 2'b00: a = b;\n 3: ;\n default: a = c;\nendcase")
    assert edits(code, "const") == [("const", "2'b1?", "2'b0?"), ("const", "2'b00", "2'b01"), ("const", "3", "2")]


def test_const_leaves_declarations_replications_and_delays_alone():
    assert results("localparam A = 4, B = 5;\nparameter [7:0] C = 3;", "const") == []
    assert results("module m #(parameter A = 4) (input [3:0] x);\nendmodule", "const") == []
    assert results("sub #(.WIDTH(8)) u (.clk(clk));", "const") == []
    assert edits("sub #(8) u [3:0] (.a(1'b0), .b(c[2]));") == [
        ("const", "1'b0", "1'b1"), ("index", "[2]", "[1]")]
    assert results("assign x = {32{y}};", "const") == []
    assert results("assign x = {a, {4{{2{y}}, 3'd1}}};", "const") == ["assign x = {a, {4{{2{y}}, 3'd0}}};"]
    assert results("assign #3 x = y;\nalways #5 clk = ~clk;\nalways @(posedge c) x <= #1 y;", "const") == []
    assert results("wire #2 x = y;\nreg [3:0] m [0:15];\ninitial #10 ;", "const") == []


def test_index():
    assert results("assign x = a[0] & b[ 7 ] & m[3][1] & c[4'd10];", "index") == [
        "assign x = a[1] & b[ 7 ] & m[3][1] & c[4'd10];",
        "assign x = a[0] & b[ 6 ] & m[3][1] & c[4'd10];",
        "assign x = a[0] & b[ 7 ] & m[2][1] & c[4'd10];",
        "assign x = a[0] & b[ 7 ] & m[3][0] & c[4'd10];",
        "assign x = a[0] & b[ 7 ] & m[3][1] & c[4'd09];",
    ]


def test_a_literal_used_as_an_index_is_not_also_a_const():
    assert edits("assign x = a[3];") == [("index", "[3]", "[2]")]
    assert edits("assign x = a[i+1];") == [("arith", "+", "-"), ("const", "1", "0")]
    assert edits("reg [7:0] m [0:3];") == []


def test_index_in_an_assignment_target():
    assert edits(always("a[0] <= b;"), "index", "const") == [("index", "[0]", "[1]")]
    assert edits(always("{a[2], m[i+1]} <= b;"), "index", "const", "arith") == [
        ("index", "[2]", "[1]"), ("arith", "+", "-"), ("const", "1", "0")]


def test_drop_is_a_null_statement_wherever_the_assignment_was():
    code = always("begin\n if (a) b <= c;\n else d[1:0] <=\n   e +\n   f;\n case (g) 1: {h, k} <= m; endcase\nend")
    assert results(code, "drop") == [
        code.replace("b <= c;", ";"),
        code.replace("d[1:0] <=\n   e +\n   f;", ";\n\n"),
        code.replace("{h, k} <= m;", ";"),
    ]
    assert results(always("q <= d;"), "drop") == [always(";")]
    assert results(always("q = d;"), "drop") == []
    assert results(always("q <= #1 d;"), "drop") == [always(";")]


# -- `<=` ------------------------------------------------------------------


@pytest.mark.parametrize("code", [
    "assign x = a <= b;",
    "wire x = a <= b;",
    "reg x = a <= b;",
    "sub u (.x(a <= b));",
    "initial x = a <= b;",
    always("if (a <= b) x = 0;"),
    always("x = a <= b;"),
    always("for (i = 0; i <= b; i = i + 1) x = 0;"),
    always("while (a <= b) x = 0;"),
    always("case (a <= b) default: x = 0; endcase"),
    always("case (1) a <= b: x = 0; endcase"),
    always("run(a <= b);"),
    always("m[a <= b] = 0;"),
    "function f; input a; f = a <= 1; endfunction",
])
def test_less_or_equal_is_a_comparison(code: str):
    assert edits(code, "rel", "drop") == [("rel", "<=", ">")]


@pytest.mark.parametrize("code, statement", [
    (always("a <= b;"), "a <= b;"),
    (always("begin : named a <= b; end"), "a <= b;"),
    (always("begin reg t; a <= b; end"), "a <= b;"),
    (always("m[i][7:0] <= b;"), "m[i][7:0] <= b;"),
    (always("{a, c} <= b;"), "{a, c} <= b;"),
    (always("if (e) a <= b;"), "a <= b;"),
    (always("if (e) c = d; else a <= b;"), "a <= b;"),
    (always("case (e) 2'b00, 2'b01: a <= b; endcase"), "a <= b;"),
    (always("case (e) c ? d : f: a <= b; endcase"), "a <= b;"),
    (always("case (e) default a <= b; endcase"), "a <= b;"),
    (always("for (i = 0; i; i = 0) a <= b;"), "a <= b;"),
    (always("(* keep *) a <= b;"), "a <= b;"),
    ("always @* a <= b;", "a <= b;"),
    ("always @(*) a <= b;", "a <= b;"),
    ("always #5 a <= b;", "a <= b;"),
    ("initial begin repeat (9) @(posedge clk); a <= b; end", "a <= b;"),
    ("initial fork a <= b; join", "a <= b;"),
    ("task t; input b; begin a <= b; end endtask", "a <= b;"),
    ("generate if (P) begin : g always @(posedge c) a <= b; end endgenerate", "a <= b;"),
    (always("a <= repeat (2) @(posedge c) b;"), "a <= repeat (2) @(posedge c) b;"),
])
def test_less_or_equal_is_an_assignment(code: str, statement: str):
    assert edits(code, "rel", "drop") == [("drop", statement, ";")]


def test_less_or_equal_both_ways_in_one_statement():
    assert edits(always("if (a <= b) c <= d <= e;"), "rel", "drop") == [
        ("rel", "<=", ">"), ("drop", "c <= d <= e;", ";"), ("rel", "<=", ">")]


# -- preprocessor ----------------------------------------------------------

BRANCHES = """`ifdef A
assign p = a & b;
`ifndef B
assign q = a && b;
`else
assign r = a + b;
`endif
`elsif C
assign s = a << b;
`else
assign t = a == b;
`endif
assign u = !a;"""


@pytest.mark.parametrize("defines, expected", [
    ((), ["rel", "neg"]),
    (("A",), ["bit", "logic", "neg"]),
    (("A=1", "B=2"), ["bit", "arith", "neg"]),
    (("A", "C"), ["bit", "logic", "neg"]),
    (("B", "C=0"), ["shift", "neg"]),
])
def test_inactive_branches_produce_nothing(defines: tuple[str, ...], expected: list[str]):
    assert [m.operator for m in mutations(BRANCHES, defines=defines)] == expected


def test_definitions_in_the_file_count_while_active():
    code = "`define A 1\n`ifdef A\nassign x = a & b;\n`endif\n`undef A\n`ifdef A\nassign y = a + b;\n`endif"
    assert [m.operator for m in mutations(code)] == ["bit"]
    inactive = ("`ifdef NO\n`define A\n`endif\n`ifdef A\nassign x = a & b;\n`endif\n"
                "`undef B\n`ifndef B\nassign y = !b;\n`endif")
    assert [m.operator for m in mutations(inactive, defines=("B",))] == ["neg"]


def test_definitions_before_the_region_count():
    text = "`define A\nmodule m;\n`ifdef A\nassign x = !a;\n`endif\nendmodule\n"
    assert len(generate("f.v", text, [Region("f.v", "module m", "endmodule", "s")])) == 1


def test_directives_in_comments_and_strings_are_not_directives():
    code = "`ifdef NO\n// `endif\n/* `else */ initial s = \"`endif\";\nassign x = !a;\n`endif\nassign y = !b;"
    assert results(code, "neg") == [code.replace("!b", " b")]


def test_directive_lines_and_macro_bodies_are_never_touched():
    code = ("`timescale 1 ns / 1 ps // a + b\n`default_nettype none\n`include \"a&b.v\"\n"
            "`define SUM(a, b) a + \\\n  b + 1\n`define ONE 1'b1 // 1 + 1")
    assert edits(code) == []


def test_macro_calls_are_expanded_but_not_mutated():
    prelude = "`define ADD(a, b) ((a) + (b))\n`define KEEP\n`define check(c) nothing\n`define log(c)\n"
    assert edits(prelude + "`KEEP assign x = `ADD(y & 1, (z | 2)) ^ 3;") == [
        ("bit", "^", "|"), ("const", "3", "2")]
    body = "begin `log($display(\"%d\", a + 1);) if (e) `check(a && !b); else c <= d; `log(x) end"
    assert edits(prelude + always(body)) == [
        ("if_false", "if (e)", "if (1'b0)"), ("if_not", "if (e)", "if (!(e))"), ("drop", "c <= d;", ";")]


def test_macros_from_the_command_line_and_unknown_macros_are_operands():
    assert edits("assign x = `FREQ + 1;", defines=("FREQ=50 * 2",)) == [("arith", "+", "-"), ("const", "1", "0")]
    assert edits("assign x = `UNKNOWN(a + b) - y;") == [("arith", "-", "+")]
    assert edits("`define SELF `SELF + `SELF\nassign x = `SELF & y;") == [("bit", "&", "|")]


def test_an_edit_never_swallows_a_directive():
    code = always("begin\nif (a\n`ifdef X\n && b\n`endif\n) c <= d\n`ifdef X\n + e\n`endif\n;\nend")
    assert [m.operator for m in mutations(code)] == ["if_not"]


def test_statements_split_by_conditionals():
    code = always("begin\n if (a) x <= 1;\n`ifdef FAST\n else if (b) x <= 2; else\n`endif\n if (c) x <= 3;\nend")
    assert [m.original for m in mutations(code, "drop")] == ["x <= 1;", "x <= 3;"]
    assert len(mutations(code, "drop", defines=("FAST",))) == 3


# -- text that is not code -------------------------------------------------


def test_comments_strings_and_attributes_are_never_touched():
    assert edits("// a + b\n/* c <= d;\n e && f */\ninitial s = \"a == 1 \\\" ? b : c\";") == []
    assert edits("(* keep = 1, mark = a + b *) wire x;\n(* parallel_case, full_case *)") == []
    code = always("(* parallel_case = 1 *) case (a) /* 1 + */ b: c = d; // e & f\nendcase")
    assert edits(code) == []
    assert edits("initial $display(\"%d\", a + 1);") == []


def test_event_controls_are_never_touched():
    assert edits("always @(posedge c[0] or negedge r[1]) ;") == []
    assert edits("always @( * ) x = !y;") == [("neg", "!", " ")]
    assert edits("always @(*) x = !y;") == [("neg", "!", " ")]


def test_a_question_mark_digit_is_not_an_operator():
    code = always("casez (a)\n 3'b1??: x = y;\n 32'b 0000_???? : x = z;\nendcase")
    assert edits(code, "sel_true", "sel_false") == []
    assert results("assign x = a == 3'b1?? ? b : c;", "sel_true") == ["assign x = a == 3'b1?? || 1'b1 ? b : c;"]
    assert results("assign x = a == 4'd3?b:c;", "sel_true") == ["assign x = a == 4'd3|| 1'b1 ?b:c;"]


def test_part_selects_and_ranges_are_never_touched():
    assert edits("assign x = a[7:0];\nassign y = b[W-1:0];\nassign z[3:W+1] = c[i+1 +: 4] & d[i-1 -: W - 1];") == [
        ("bit", "&", "|")]
    assert edits("reg [W-1:0] m [0:(1<<W)-1], n;\ninput signed [W+1:0] i;\ninteger k;") == []
    assert edits("function [W-1:0] f; input [W-1:0] a; f = a; endfunction") == []
    assert edits("module m #(parameter [1+1:0] A = B) (input [W-1:0] a, output reg [3:0] b);\nendmodule") == []
    assert edits("assign x = a[b ? 1 : 0];", "sel_true", "const") == [
        ("sel_true", "?", "|| 1'b1 ?"), ("const", "1", "0"), ("const", "0", "1")]


def test_declarations_mutate_their_initializers_only():
    assert results("wire [31:0] x = a + b;") == ["wire [31:0] x = a - b;"]
    assert edits("wire [W-1:0] x = a + b, y [0:1], z = !c;") == [("arith", "+", "-"), ("neg", "!", " ")]
    assert edits("localparam [3:0] P = Q && R ? 4 : 5;") == [
        ("logic", "&&", "||"), ("sel_false", "?", "&& 1'b0 ?"), ("sel_true", "?", "|| 1'b1 ?")]


def test_generate_loop_headers_are_left_alone_but_their_bodies_are_not():
    code = "genvar i;\ngenerate for (i = 0; i < 4; i = i + 1) begin : g\n assign x[i] = a[i] & b;\nend endgenerate"
    assert edits(code) == [("bit", "&", "|")]


def test_replication_counts_are_left_alone():
    assert edits("assign x = {(W-1){a & b}};") == [("bit", "&", "|")]


# -- regions ---------------------------------------------------------------

THREE = "//one\nassign x = !a;\n//two\nassign y = !b;\n//three\nassign z = !c;\n//four\n"


def region(start: str, end: str, subsystem: str = "s", interface: str | None = None, file: str = "f.v") -> Region:
    return Region(file, start, end, subsystem, interface)


def test_only_the_regions_of_the_file_are_mutated():
    found = generate("f.v", THREE, [region("//three", "//four", "late"), region("//one", "//two", "early", "port"),
                                    region("//missing", "//two", file="g.v")])
    assert [(m.line, m.subsystem, m.interface) for m in found] == [(2, "early", "port"), (6, "late", None)]
    assert generate("other.v", THREE, [region("//one", "//four")]) == []


def test_a_mutation_must_lie_wholly_inside_its_region():
    text = "always @(posedge c)\nq <= a +\n b;\n"
    assert [m.operator for m in generate("f.v", text, [region("always", " b;")])] == ["arith"]
    assert [m.operator for m in generate("f.v", text, [region("<= a", " b;\n")])] == ["arith"]
    assert [m.operator for m in generate("f.v", text + "//", [region("q <=", "//")])] == ["drop", "arith"]


@pytest.mark.parametrize("regions, anchor", [
    ([region("//zero", "//two")], "//zero"),
    ([region("//one", "//five")], "//five"),
    ([region("assign", "//two")], "assign"),
    ([region("//one", "assign")], "assign"),
    ([region("//three", "//one")], "//one"),
    ([region("//two", "//two")], "//two"),
    ([region("//one", "")], "''"),
    ([region("//one", "//three"), region("//two", "//four")], "//two"),
    ([region("//two", "//three"), region("//two", "//four")], "//two"),
    ([region("//two", "//three"), region("//one", "//four")], "//two"),
])
def test_bad_regions(regions: list[Region], anchor: str):
    with pytest.raises(RegionError, match=anchor):
        generate("f.v", THREE, regions)


def test_adjacent_regions_do_not_overlap():
    assert len(generate("f.v", THREE, [region("//one", "//two"), region("//two", "//three")])) == 2


# -- mutations -------------------------------------------------------------


def test_fields_and_description():
    text = "module m;\n\twire x = a != b;  // c\nendmodule\n"
    (m,) = generate("f.v", text, [region("module m", "endmodule", "alu", "flags")])
    assert m == Mutation(
        id="f.v:2:13:rel", operator="rel", file="f.v", line=2, column=13, offset=text.index("!="), original="!=",
        replacement="==", subsystem="alu", interface="flags", source_line="wire x = a != b;  // c")
    assert m.description == "f.v:2: `!=` -> `==` (rel)"


def test_descriptions_are_one_line():
    (m,) = mutations(always("q <= a\n     | " + "b" * 80 + ";"), "drop")
    assert m.description == f"f.v:2: `q <= a | {'b' * 48}...` -> `;` (drop)"
    (m,) = mutations("assign x = !a;", "neg")
    assert m.description == "f.v:2: `!` -> ` ` (neg)"


def test_apply_checks_the_text():
    text = "//a\nassign x = !a;\n//b\n"
    (m,) = generate("f.v", text, [region("//a", "//b")])
    assert apply(text, m) == "//a\nassign x =  a;\n//b\n"
    for other in ("//a\nassign x =  a;\n//b\n", "//a\n", ""):
        with pytest.raises(ValueError, match="f.v:2:12:neg"):
            apply(other, m)


def test_the_same_text_is_produced_only_once():
    # if_false, const and no-op edits all meet here; the first operator in OPERATORS wins.
    assert edits(always("if (1'b1) x = y;")) == [
        ("if_false", "if (1'b1)", "if (1'b0)"), ("if_not", "if (1'b1)", "if (!(1'b1))")]
    assert edits(always("if (1'b0) x = y;")) == [
        ("if_not", "if (1'b0)", "if (!(1'b0))"), ("const", "1'b0", "1'b1")]


def test_operators_at_one_site_get_ids_of_their_own():
    ids = [m.id for m in mutations(always("if (!a) x <= b ? c : d;"))]
    assert ids == ["f.v:2:23:if_false", "f.v:2:23:if_not", "f.v:2:27:neg", "f.v:2:31:drop",
                   "f.v:2:38:sel_false", "f.v:2:38:sel_true"]


@pytest.mark.parametrize("code", [
    "", "module", "always", "if", "if (", "case (", "assign x = (a", "always @(posedge", "begin", "function", "`define",
    "`ifdef", "`else", "`endif", "x <=", "\"open", "/* open", "{", "}", ")", "`M(", "`define M(a) a\n`M(", "?",
    "assign x = a ?", "assign x = !",
])
def test_broken_source_is_tolerated(code: str):
    text = f"{START}{code}"
    regions = [Region("f.v", START[:2], START[2:], "s")]
    assert generate("f.v", text, regions) == generate("f.v", text + "\n", regions) == []
    mutations(code)


# -- the real cores --------------------------------------------------------


def core_source(core: str) -> tuple[CoreProfile, Region, str]:
    profile, target = load_profile(core), CORES[core]
    return profile, target, profile.file(target.file).read_text(encoding="utf-8")


@pytest.mark.parametrize("core", CORES)
def test_real_core(core: str):
    profile, target, text = core_source(core)
    found = generate(target.file, text, [target], profile.defines)
    assert found == generate(target.file, text, [target], profile.defines)
    assert found == sorted(found, key=lambda m: (m.offset, m.operator))
    assert len({m.id for m in found}) == len(found) > 200
    assert {m.operator for m in found} >= OPERATORS.keys() - {"logic"}
    begin, end = text.index(target.start), text.index(target.end)
    texts = {text}
    for m in found:
        assert begin <= m.offset and m.offset + len(m.original) <= end, m.id
        assert m.id == f"{m.file}:{m.line}:{m.column}:{m.operator}"
        line = text.split("\n")[m.line - 1]
        assert line[m.column - 1:].startswith(m.original.split("\n")[0]) and m.source_line == line.strip(), m.id
        mutated = apply(text, m)
        assert mutated.count("\n") == text.count("\n"), m.id
        assert (m.subsystem, m.interface) == (target.subsystem, target.interface)
        texts.add(mutated)
    assert len(texts) == len(found) + 1


@pytest.mark.parametrize("core, inactive", [
    ("learnfpga-pipeline", "if(halt) $finish();"),
    ("femtorv32-quark", "aluShamt <= aluShamt - 4;"),
    ("femtorv32-quark", "isStore  & `NRV_IS_IO_ADDR(mem_addr) |"),
    ("picorv32", "cpuregs[latched_rd ^ 1] <= cpuregs_wrdata;"),
    ("picorv32", "`assert(mem_wstrb == 0);"),
    ("picorv32", "alu_out = $anyseq;"),
])
def test_real_core_inactive_code(core: str, inactive: str):
    profile, target, text = core_source(core)
    assert inactive in text
    found = generate(target.file, text, [target], profile.defines)
    assert not [m.id for m in found if inactive in m.source_line]


@pytest.mark.skipif(not HAS_ICARUS, reason="Icarus Verilog is not installed")
@pytest.mark.parametrize("core", CORES)
def test_real_core_mutations_compile(core: str, tmp_path: Path):
    profile, target, text = core_source(core)
    found = generate(target.file, text, [target], profile.defines)
    sample = found[::max(1, len(found) // 25)]
    flags = ["-g2005", *(f"-D{d}" for d in profile.defines), *(["-s", profile.top] if profile.top else [])]

    def compiles(mutated: str, name: str) -> str | None:
        work = tmp_path / name
        work.mkdir()
        for file in (profile.testbench, *profile.sources, *profile.includes):
            shutil.copyfile(profile.file(file), work / file)
        (work / target.file).write_text(mutated, encoding="utf-8", newline="\n")
        command = ["iverilog", *flags, "-o", "sim.vvp", profile.testbench, *profile.sources]
        done = subprocess.run(command, cwd=work, capture_output=True, text=True, timeout=60)
        return None if done.returncode == 0 else done.stderr

    assert compiles(text, "clean") is None
    assert compiles(text.replace(target.end, "oops " + target.end), "broken") is not None
    with ThreadPoolExecutor(4) as pool:
        errors = list(pool.map(lambda numbered: compiles(apply(text, numbered[1]), f"m{numbered[0]}"),
                               enumerate(sample)))
    assert {m.id: error for m, error in zip(sample, errors) if error is not None} == {}


# -- how the adapter injects and recognizes mutants --------------------------------


def test_build_fingerprints_ignore_labels_but_never_constants(tmp_path: Path):
    from crosslayer.integrations.rv32i.adapter import _fingerprint

    def digest(text: str) -> str:
        (tmp_path / "sim.vvp").write_text(text, encoding="utf-8")
        return _fingerprint(tmp_path / "sim.vvp")

    base = "v000001c4b3f0fb70_0 .net S_000001c4b3f0fb70, C4<0000000000000001>; &PV<v000001c4b3f0fb70_0, 0, 8>"
    moved = base.replace("000001c4b3f0fb70", "0000025104deedb0")
    assert digest(base) == digest(moved) == digest(base.replace("000001c4b3f0fb70", "0x55d0a1b2c3d0"))
    assert digest(base) != digest(base.replace("C4<0000000000000001>", "C4<0000000000000000>"))
    assert digest("C4<x0000000>, C4<00000000>") != digest("C4<00000000>, C4<00000000>")
    two = "v000001c4b3f0fb70_0 v000001c4b3f0fb80_0"
    assert digest(two + " v000001c4b3f0fb70_0") != digest(two + " v000001c4b3f0fb80_0")  # wired differently


def test_every_region_of_every_core_yields_mutants_with_declared_subsystems():
    from crosslayer.integrations.rv32i.adapter import Rv32iAdapter

    for core in ("picorv32", "femtorv32-quark", "learnfpga-pipeline"):
        adapter = Rv32iAdapter()
        mutants = adapter.mutants({"core": core}, Path("."))
        declared = set(adapter.describe_for({"core": core}, Path(".")).subsystems)
        assert len(mutants) > 200 and {m.subsystem for m in mutants if m.subsystem} <= declared
        assert len({m.id for m in mutants}) == len(mutants)
        assert all(m.fault.name == "rtl_mutation" and m.fault.params == {"id": m.id} for m in mutants)


@pytest.mark.skipif(not HAS_ICARUS, reason="Icarus Verilog is not installed")
def test_an_injected_mutant_is_recorded_replayable_and_really_lands(tmp_path: Path):
    from crosslayer.core.orchestrator import ExperimentRunner, parse_experiment
    from crosslayer.core.verdict import Verdict

    def run(mutant: str):
        doc = {"schema_version": 1, "name": "m", "adapter": "rv32i", "seed": 1, "timeout_s": 60,
               "parameters": {"core": "learnfpga-pipeline", "max_cycles": 5000},
               "faults": [{"name": "rtl_mutation", "params": {"id": mutant}}],
               "ground_truth": {"subsystem": "hazard", "interface": "bypass"}}
        return ExperimentRunner(tmp_path / "runs").run(parse_experiment(doc, base_dir=tmp_path, source="t"))

    killed = run("pipeline6.v:222:38:rel")
    assert killed.verdict is Verdict.FAIL
    diff = (killed.bundle_dir / "raw_artifacts" / "rtl.diff").read_text(encoding="utf-8")
    assert "+   wire E_M_fwd_rs1 = rdId(EM_instr) == 0 &&" in diff and diff.count("\n+ ") == 1
    missing = run("pipeline6.v:1:1:rel")
    assert missing.verdict is Verdict.ERROR and "has no mutant" in missing.manifest["errors"][0]["message"]
