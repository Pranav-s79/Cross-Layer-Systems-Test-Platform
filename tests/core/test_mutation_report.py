"""Mutation-campaign reports: content order, denominators, change display, escaping, accessibility, determinism."""

from __future__ import annotations

import copy
import re
from html.parser import HTMLParser

import pytest

from crosslayer.core.mutation.report import confusion, render_html, render_markdown

VOID = {"meta", "br"}


def mutant(mid, status, **over):
    m = {"id": mid, "operator": "relop", "description": "replace < by <=", "file": "rtl/alu.v", "line": 10, "column": 9,
         "original": "<", "replacement": "<=", "source_line": "if (a < b) y = 1;", "subsystem": "alu", "interface": None,
         "status": status, "killed_by": None, "contracts": [], "first_violation_ns": None, "localization": None,
         "rank": None, "diagnosis": None, "note": None, "runs": 2, "duration_s": 1.25}
    return {**m, **over}


def localized(*ranked, status="confident"):
    return {"status": status, "top": [{"subsystem": s, "interface": None, "probability": 0.5} for s in ranked]}


def example():
    """One mutant of every status: 5 valid of 8, 2 of them detected, 1 reviewed equivalent."""
    return {
        "schema_version": 1, "method": "mutation-campaign-v1", "campaign": "demo", "description": "Small demo.",
        "adapter": "rv32i", "system": "picorv32", "source": "experiments/demo.yaml", "seed": 7,
        "population": 20, "selected": 8,
        "battery": [{"id": "smoke", "experiment": "demo-smoke", "seed": 1, "control": "pass"},
                    {"id": "deep", "experiment": "demo-deep", "seed": 2, "control": "pass"}],
        "mutants": [
            mutant("k1", "killed", killed_by="smoke", contracts=["alu.result", "regs.write"], first_violation_ns=5,
                   localization=localized("alu", "regs"), rank=1,
                   diagnosis={"top": "alu", "status": "confident", "experiments_run": 1}, interface="alu->regs"),
            mutant("t1", "timeout", killed_by="deep", subsystem="decode", file="rtl/decode.v"),
            mutant("s1", "survived", subsystem="decode", file="rtl/decode.v", line=3, operator="const",
                   original="4'h1", replacement="4'h0", source_line="op = 4'h1 & mask;"),
            mutant("i1", "inconclusive", note="smoke: bus.ready not judged"),
            mutant("b1", "stillborn", note="syntax error"),
            mutant("d1", "identical"),
            mutant("q1", "equivalent", note="the upper bit is always zero here"),
            mutant("e1", "error", note="execute: simulator crashed"),
        ],
        "summary": {
            "counts": {"killed": 1, "timeout": 1, "survived": 1, "inconclusive": 1, "stillborn": 1, "identical": 1,
                       "equivalent": 1, "error": 1},
            "valid": 5, "detected": 2, "score": 0.4, "score_unreviewed": 0.3333,
            "by_operator": {"relop": {"valid": 4, "detected": 2, "score": 0.5},
                            "const": {"valid": 1, "detected": 0, "score": 0.0}},
            "by_subsystem": {"alu": {"valid": 3, "detected": 1, "score": 0.3333},
                             "decode": {"valid": 2, "detected": 1, "score": 0.5}},
            "by_battery": {"smoke": 1, "deep": 1},
            "contracts": {"alu.result": {"detects": 1, "only": 0}, "bus.ready": {"detects": 0, "only": 0},
                          "regs.write": {"detects": 1, "only": 0}},
            "localization": {"scored": 1, "top1": 1, "top3": 1, "confident": 1, "confident_right": 1},
            "diagnosis": {"scored": 1, "top1_before": 1, "top1_after": 1, "experiments_run": 1},
        },
    }


def empty():
    """A campaign where nothing could be scored."""
    r = example()
    r["mutants"], r["population"], r["selected"], r["battery"] = [], 0, 0, []
    none = {"valid": 0, "detected": 0, "score": None}
    r["summary"] = {"counts": dict.fromkeys(r["summary"]["counts"], 0), **none, "score_unreviewed": None,
                    "by_operator": {}, "by_subsystem": {}, "by_battery": {}, "contracts": {},
                    "localization": {"scored": 0, "top1": 0, "top3": 0, "confident": 0, "confident_right": 0},
                    "diagnosis": None}
    return r


def with_survivor(**over):
    r = example()
    r["mutants"][2] = {**r["mutants"][2], **over}
    return r


def cells(row):
    """Cells of a Markdown table row, split and unescaped the way GFM does it: before code spans are read.

    Parsers disagree on ``\\\\|``: some count backslashes, some look only at the last one. Both must see the same cells.
    """
    assert row.startswith("| ") and row.endswith(" |")
    found = re.split(r"(?<!\\)\|", row)[1:-1]
    assert len(re.findall(r"(?<!\\)(?:\\\\)*\|", row)) == len(found) + 1
    return [c.strip(" ").replace("\\|", "|") for c in found]


def code_spans(cell):
    """Contents of a cell's code spans, with the one-space padding CommonMark strips."""
    spans = [m[1] for m in re.findall(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", cell)]
    return [s[1:-1] if s[0] == s[-1] == " " and s.strip() else s for s in spans]


def md_table(markdown, heading):
    """Rows (header first, rule dropped) of the first table after a heading."""
    lines = markdown.split(f"# {heading}\n", 1)[1].splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        rows.append(cells(line))
    return [rows[0], *rows[2:]]


def md_change(**over):
    """The Change cell of the survivors table for one mutant."""
    row = md_table(render_markdown(with_survivor(**over)), "Survivors")[1]
    assert len(row) == 5
    return row[4]


class Page(HTMLParser):
    """Parses a page, failing on unbalanced tags; keeps tables, attributes and text."""

    def __init__(self, page):
        super().__init__()
        self.stack, self.tags, self.text, self.tables = [], [], [], {}
        self.feed(page)
        self.close()
        assert self.stack == []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in VOID:
            self.stack.append(tag)
        if tag == "table":
            self.rows, self.caption = [], ""
        elif tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self.rows[-1].append("")

    def handle_endtag(self, tag):
        assert self.stack and self.stack[-1] == tag, (tag, self.stack)
        self.stack.pop()
        if tag == "table":
            self.tables[self.caption] = self.rows

    def handle_data(self, data):
        self.text.append(data)
        if "caption" in self.stack:
            self.caption += data
        elif "td" in self.stack or "th" in self.stack:
            self.rows[-1][-1] += data


# -- headline and order ------------------------------------------------------

@pytest.mark.parametrize("render", [render_markdown, lambda r: "".join(Page(render_html(r)).text)])
def test_headline_shows_both_scores_with_denominators_and_every_exclusion(render):
    text = render(example())
    for part in ("Mutation score 40.0% (2/5)", "Unreviewed score 33.3% (2/6)", "8 of 20 selected and run (seed 7)",
                 "Excluded from the score: 3 of 8 run", "1 equivalent (reviewed: no test can detect it)",
                 "1 identical (built to the same artifact as the original)", "1 stillborn (the compiler rejected it)",
                 "1 error (the harness failed)", "not the 12 that were not run", "picorv32", "rv32i", "Small demo."):
        assert part in text


@pytest.mark.parametrize("render", [render_markdown, render_html])
def test_every_percentage_is_followed_by_its_counts(render):
    text = re.sub(r"(?s)<style>.*?</style>|<rect [^>]*>", "", render(example()))
    assert re.findall(r"\d%", text) and not re.findall(r"\d%(?! \(\d+/\d+\))", text)


@pytest.mark.parametrize("render", [render_markdown, render_html])
def test_a_score_without_valid_mutants_is_not_a_number(render):
    text = render(empty())
    assert "Mutation score n/a (0/0)" in text and "Unreviewed score n/a (0/0)" in text and "Top-1: n/a (0/0)" in text
    assert "No mutant survived." in text and "No mutant has both a subsystem and a localization." in text
    assert "None" not in text and "0.0%" not in text


@pytest.mark.parametrize("hits, total, shown", [(1999, 2000, "Mutation score >99.9% (1999/2000)"),
                                                (1, 3000, "<0.1% (1/3000)"), (2000, 2000, "100.0% (2000/2000)"),
                                                (0, 9, "0.0% (0/9)")])
def test_rounding_never_claims_all_or_none(hits, total, shown):
    r = example()
    r["summary"].update(valid=total, detected=hits)
    assert shown in "".join(Page(render_html(r)).text)


def test_sections_come_in_order_with_survivors_before_scores():
    headings = re.findall(r"^#+ (.*)$", render_markdown(example()), re.M)
    assert headings == ["Mutation campaign `demo`", "Survivors", "Inconclusive mutants", "Error mutants", "Scores",
                        "By subsystem", "By operator", "By battery experiment", "Contract effectiveness",
                        "Localization on generated faults", "Diagnosis", "Confusion table", "Excluded mutants"]
    tags = Page(render_html(example())).tags
    ids = [a["id"] for tag, a in tags if tag == "h2"]
    assert ids == ["survivors", "inconclusive", "errors", "scores", "contracts", "localization", "excluded", "mutants"]
    assert [a["href"] for tag, a in tags if tag == "a"] == ["#main", *(f"#{i}" for i in ids)]


# -- survivors and the change display ----------------------------------------

def test_each_undetected_status_has_its_own_table():
    md = render_markdown(example())
    survivors, unsure, errors = (md_table(md, h) for h in ("Survivors", "Inconclusive mutants", "Error mutants"))
    assert survivors[0] == ["Mutant", "Subsystem", "Location", "Operator", "Change"]
    assert [r[:4] for r in survivors[1:]] == [["`s1`", "decode", "`rtl/decode.v:3`", "`const`"]]
    assert [(r[0], r[-1]) for r in unsure[1:]] == [("`i1`", "smoke: bus.ready not judged")]
    assert [(r[0], r[-1]) for r in errors[1:]] == [("`e1`", "execute: simulator crashed")]


def test_unique_occurrence_becomes_a_before_and_after_pair_with_the_span_marked():
    # column 9 is wrong for the stripped line on purpose: it must not be used
    assert md_change() == "- `op = `**`4'h1`**` & mask;`<br>+ `op = `**`4'h0`**` & mask;`"
    page = render_html(with_survivor())
    assert ("<code>-&nbsp;</code><code>op = <del>4&#x27;h1</del> &amp; mask;</code><br>"
            "<code>+&nbsp;</code><code>op = <ins>4&#x27;h0</ins> &amp; mask;</code>") in page


@pytest.mark.parametrize("line, original", [("y = a & a;", "a"),      # repeated
                                            ("y = aaa;", "aa"),       # overlapping occurrences count too
                                            ("y = b;", "a")])         # not in this line at all
def test_uncertain_place_shows_the_line_unchanged_and_the_substitution_apart(line, original):
    assert md_change(source_line=line, original=original, replacement="z") == f"`{line}`<br>`{original}` -> `z`"


def test_multi_line_original_is_collapsed_and_shown_apart():
    shown = md_change(source_line="assign y = a +", original="a +\n      b", replacement="a -\n      b")
    assert shown == "`assign y = a +`<br>`a + b` -> `a - b`"


def test_multi_line_replacement_stays_on_one_row():
    assert md_change(source_line="y = a;", original="a", replacement="b +\n  c") == "- `y = `**`a`**`;`<br>+ `y = `**`b + c`**`;`"


def test_deletion_and_insertion_never_produce_empty_code_spans():
    # with nothing to mark, the two halves must not become adjacent code spans, which Markdown would merge
    assert md_change(source_line="a + b", original=" + b", replacement="") == "- `a`**` + b`**<br>+ `a`"
    assert md_change(source_line="x a y", original="a ", replacement="").endswith("+ `x y`")
    assert md_change(source_line="stall;", original="stall;", replacement="") == "- **`stall;`**<br>+ (nothing)"
    assert md_change(source_line="y = b;", original="", replacement="!") == "`y = b;`<br>(nothing) -> `!`"


def test_survivors_are_grouped_by_subsystem_then_position_and_unlabeled_is_named():
    r = example()
    r["mutants"] = [mutant("z", "survived", subsystem="regs", line=1), mutant("y", "survived", line=30),
                    mutant("x", "survived", line=4), mutant("w", "survived", subsystem=None)]
    assert [row[:2] for row in md_table(render_markdown(r), "Survivors")[1:]] == [
        ["`w`", "unlabeled"], ["`x`", "alu"], ["`y`", "alu"], ["`z`", "regs"]]


def test_survivor_notes_get_a_column_when_there_are_any():
    head, row = md_table(render_markdown(with_survivor(note="seen before")), "Survivors")
    assert head[-1] == "Note" and row[-1] == "seen before"


# -- scores, battery, contracts ----------------------------------------------

def test_score_tables_sort_worst_first_then_by_name_and_unscored_last():
    r = example()
    r["summary"]["by_subsystem"] = {
        "none": {"valid": 0, "detected": 0, "score": None}, "good": {"valid": 2, "detected": 2, "score": 1.0},
        "b": {"valid": 4, "detected": 1, "score": 0.25}, "a": {"valid": 4, "detected": 1, "score": 0.25}}
    expected = [["a", "25.0% (1/4)", "3"], ["b", "25.0% (1/4)", "3"], ["good", "100.0% (2/2)", "0"],
                ["none", "n/a (0/0)", "0"]]
    assert md_table(render_markdown(r), "By subsystem")[1:] == [[f"`{n}`", *rest] for n, *rest in expected]
    page = Page(render_html(r))
    assert page.tables["Score by subsystem, worst first"][1:] == expected
    bars = [a["width"] for tag, a in page.tags if tag == "rect" and a.get("height") == "8"]
    assert bars[:4] == ["40.0%", "25.0%", "25.0%", "100.0%"]  # the overall score, then each row that has one


def test_battery_rows_keep_battery_order_and_count_first_detections():
    r = example()
    r["summary"]["by_battery"] = {"deep": 2}  # an experiment that detected nothing first still gets a row
    rows = md_table(render_markdown(r), "By battery experiment")[1:]
    assert rows == [["`smoke`", "`demo-smoke`", "1", "pass", "0 of 2"], ["`deep`", "`demo-deep`", "2", "pass", "2 of 2"]]


def test_contracts_sort_by_detections_and_silent_ones_are_called_out():
    r = example()
    r["summary"]["contracts"] = {"a.zero": {"detects": 0, "only": 0}, "b.two": {"detects": 2, "only": 1},
                                 "c.none": {"detects": 0, "only": 0}, "d.two": {"detects": 2, "only": 0}}
    md = render_markdown(r)
    assert md_table(md, "Contract effectiveness")[1:] == [
        ["`b.two`", "2", "1"], ["`d.two`", "2", "0"], ["`a.zero`", "0", "0"], ["`c.none`", "0", "0"]]
    assert "**Detected nothing in this campaign (2):** `a.zero`, `c.none`." in md
    assert '<p class="callout"><strong>Detected nothing in this campaign (2): </strong><code>a.zero</code>' in render_html(r)


def test_no_callout_when_every_contract_detected_something():
    r = example()
    r["summary"]["contracts"] = {"a": {"detects": 2, "only": 2}}
    assert "Detected nothing" not in render_markdown(r) and "Detected nothing" not in render_html(r)


# -- localization ------------------------------------------------------------

def test_confusion_counts_only_mutants_with_a_subsystem_and_a_localization():
    mutants = [mutant("1", "killed", localization=localized("alu", "regs")),
               mutant("2", "killed", localization=localized("regs", "alu")),
               mutant("3", "killed", localization=localized("regs")),
               mutant("4", "killed", subsystem="regs", localization=localized(status="ambiguous")),
               mutant("5", "killed", subsystem=None, localization=localized("alu")), mutant("6", "timeout")]
    assert confusion(mutants) == {"alu": {"regs": 2, "alu": 1}, "regs": {"(no guess)": 1}}
    r = {**example(), "mutants": mutants}
    rows = md_table(render_markdown(r), "Confusion table")
    assert rows == [["True subsystem", "alu", "regs", "(no guess)", "Top-1 right"],
                    ["`alu`", "**1 (right)**", "2", "0", "33.3% (1/3)"], ["`regs`", "0", "0", "1", "0.0% (0/1)"]]
    table = Page(render_html(r)).tables["True subsystem (rows) by top-1 guess (columns), 4 mutants"]
    assert table[1] == ["alu", "1 (right)", "2", "0", "33.3% (1/3)"]


def test_localization_rates_and_diagnosis_before_and_after():
    r = example()
    r["summary"]["localization"] = {"scored": 8, "top1": 4, "top3": 7, "confident": 5, "confident_right": 3}
    r["summary"]["diagnosis"] = {"scored": 4, "top1_before": 1, "top1_after": 3, "experiments_run": 9}
    md = render_markdown(r)
    for line in ("- Top-1: 50.0% (4/8)", "- Top-3: 87.5% (7/8)", "- Confident calls that were right: 60.0% (3/5)",
                 "- Top-1 before diagnosis: 25.0% (1/4)", "- Top-1 after diagnosis: 75.0% (3/4)",
                 "- Further experiments run: 9"):
        assert f"{line}\n" in md


@pytest.mark.parametrize("render", [render_markdown, render_html])
def test_diagnosis_is_absent_when_the_campaign_did_not_diagnose(render):
    r = example()
    r["summary"]["diagnosis"] = None
    for m in r["mutants"]:
        m["diagnosis"] = None
    assert "iagnosis" not in render(r) and "iagnosis" in render(example())


# -- excluded ----------------------------------------------------------------

def test_excluded_mutants_list_reasons_counts_and_stillborn_ids():
    r = example()
    r["mutants"].append(mutant("b2", "stillborn", line=2))
    r["mutants"].append(mutant("q2", "equivalent", line=99))
    r["summary"]["counts"].update(stillborn=2, equivalent=2)
    md = render_markdown(r)
    rows = md_table(md, "Excluded mutants")
    assert rows[0][-1] == "Reason"
    assert [(row[0], row[-1]) for row in rows[1:]] == [("`q1`", "the upper bit is always zero here"),
                                                       ("`q2`", "(none recorded)")]
    assert "- Identical: 1 (built to the same artifact as the original, so proven equivalent)\n" in md
    assert "- Stillborn: 2 (the compiler rejected it): `b2`, `b1`\n" in md


# -- escaping ----------------------------------------------------------------

NASTY = "a <b>&amp;</b> | `x` \\| *y* __z__ [l](u) <script>alert(1)</script>"


def nasty(text=NASTY):
    r = copy.deepcopy(example())
    for key in ("campaign", "description", "adapter", "system", "source"):
        r[key] = text
    for m in r["mutants"]:
        m.update(id=f"{m['id']} {text}", operator=text, description=text, file=text, subsystem=text, interface=text,
                 note=text, source_line=f"x = {text};", original=text, replacement=f"~{text}", contracts=[text],
                 killed_by=text, localization={"status": text, "top": [{"subsystem": text, "interface": None, "probability": 0.5}]},
                 diagnosis={"top": text, "status": text, "experiments_run": 1})
    r["battery"][0].update(id=text, experiment=text, control=text)
    for key in ("by_operator", "by_subsystem"):
        r["summary"][key] = {text: {"valid": 4, "detected": 2, "score": 0.5}}
    r["summary"]["contracts"] = {text: {"detects": 0, "only": 0}}
    return r


def test_html_escapes_every_dynamic_text():
    page = render_html(nasty())
    assert "<script" not in page and "<b>" not in page and 'href="u' not in page
    assert NASTY.replace("<", "&lt;").replace(">", "&gt;") not in page  # & is escaped too, not only < and >
    parsed = Page(page)
    assert not {"script", "b"} & {tag for tag, _ in parsed.tags}
    assert "".join(parsed.text).count(NASTY) > 30  # and it reads back exactly
    assert {"class", "id", "role", "aria-label", "aria-labelledby", "aria-hidden", "tabindex", "scope", "href", "lang", "charset",
            "name", "content", "http-equiv", "viewbox", "focusable", "x", "y", "width", "height", "rx", "fill"
            } >= {a for _, attrs in parsed.tags for a in attrs}


@pytest.mark.parametrize("heading, columns", [("Survivors", 6), ("Inconclusive mutants", 6), ("Error mutants", 6),
                                              ("By subsystem", 3), ("By operator", 3), ("By battery experiment", 5),
                                              ("Contract effectiveness", 3), ("Confusion table", 3),
                                              ("Excluded mutants", 6)])
def test_markdown_tables_keep_their_shape_with_pipes_and_backticks(heading, columns):
    rows = md_table(render_markdown(nasty()), heading)
    assert len(rows) >= 2 and {len(row) for row in rows} == {columns}


def test_markdown_code_spans_read_back_exactly():
    text = NASTY.replace("\\|", "||")
    row = md_table(render_markdown(nasty(text)), "Survivors")[1]
    assert code_spans(row[0]) == [f"s1 {text}"]
    assert code_spans(row[4]) == ["x = ", text, ";", "x = ", f"~{text}", ";"]


def test_markdown_code_with_a_backslash_before_a_pipe_becomes_an_escaped_code_element():
    change = md_change(source_line="y = `a\\|b;", original="`a\\|b", replacement="c")
    assert change == r"- `y = `**<code>\`a\\|b</code>**`;`<br>+ `y = `**`c`**`;`"


@pytest.mark.parametrize("text", ["`", "``", "`a", "a`", " a ", "a``b`c", "a | b", "|", " ", "\\", "a\\b"])
def test_markdown_change_round_trips_awkward_spans(text):
    spans = code_spans(md_change(source_line=f"({text})", original=text, replacement="z"))
    assert spans == ["(", text, ")", "(", "z", ")"]


def test_markdown_plain_text_cannot_become_markup():
    note = md_table(render_markdown(nasty()), "Survivors")[1][-1]
    assert note == r"a \<b>\&amp;\</b> | \`x\` \\| \*y\* \_\_z\_\_ \[l\](u) \<script>alert(1)\</script>"
    assert md_table(render_markdown(with_survivor(note="snake_case\nnext  line")), "Survivors")[1][-1] == "snake_case next line"


def test_markdown_outside_tables_does_not_escape_pipes_inside_code():
    r = example()
    r["campaign"], r["summary"]["contracts"] = "a|b", {"c|d": {"detects": 0, "only": 0}}
    md = render_markdown(r)
    assert md.startswith("# Mutation campaign `a|b`\n") and "(1):** `c|d`." in md


# -- the page ----------------------------------------------------------------

def test_html_lists_every_mutant_grouped_by_file_with_status_in_text():
    page = Page(render_html(example()))
    assert "".join(page.text).count("rtl/decode.v: 2 mutants (1 timeout, 1 survived)") == 1
    listed = {row[0]: row for name in ("rtl/alu.v", "rtl/decode.v") for row in page.tables[f"Mutants in {name}"][1:]}
    assert {i: row[2] for i, row in listed.items()} == {m["id"]: m["status"] for m in example()["mutants"]}
    assert listed["k1"][1] == "10:9" and listed["k1"][3] == "alu (alu->regs)" and listed["k1"][-1] == (
        "Detected by smokeFailed: alu.result, regs.writeFirst violation at 0.000000005 s"
        "Localization confident: alu 0.50, regs 0.50; true subsystem ranked 1"
        "Diagnosis confident: alu after 1 experiment2 runs, 1.2 s")


def test_unknown_status_is_listed_not_dropped():
    page = Page(render_html({**example(), "mutants": [mutant("n1", "quarantined")]}))
    assert page.tables["Mutants in rtl/alu.v"][1][2] == "quarantined"
    assert not any("quarantined" in (a.get("class") or "") for _, a in page.tags)


def test_html_is_self_contained_and_needs_no_script():
    page = render_html(example())
    assert "http://" not in page and "https://" not in page and "<script" not in page and "@import" not in page
    tags = Page(page).tags
    assert all(a["href"].startswith("#") for _, a in tags if "href" in a)
    assert not any({"src", "srcset", "action", "onclick"} & set(a) for _, a in tags) and "url(" not in page
    targets = [a["id"] for _, a in tags if "id" in a]
    assert len(targets) == len(set(targets)) and {a["href"][1:] for _, a in tags if "href" in a} <= set(targets)


def test_html_supports_both_colour_schemes_and_assistive_technology():
    page = render_html(example())
    parsed = Page(page)
    names = [tag for tag, _ in parsed.tags]
    assert "prefers-color-scheme:dark" in page and '<html lang="en">' in page
    assert names.count("table") == names.count("caption") == page.count('<div class="wrap" role="group"') > 8
    assert {a.get("scope") for tag, a in parsed.tags if tag == "th"} == {"col", "row"}
    for rows in parsed.tables.values():
        assert len({len(row) for row in rows}) == 1


@pytest.mark.parametrize("build", [example, empty, nasty])
def test_reports_are_deterministic_and_leave_their_input_alone(build):
    r = build()
    before = copy.deepcopy(r)
    md, page = render_markdown(r), render_html(r)
    assert r == before
    shuffled = {**copy.deepcopy(r), "mutants": list(reversed(copy.deepcopy(r["mutants"])))}
    assert (render_markdown(shuffled), render_html(shuffled)) == (md, page)
    Page(page)


def test_a_review_that_did_not_hold_is_called_out_under_the_headline():
    r = example()
    r["conflicts"] = ["q1 was reviewed as equivalent but behaves differently in <slow>"]
    for text in (render_markdown(r), render_html(r)):
        assert text.index("This campaign failed") < text.index("Survivors")
    assert "behaves differently in &lt;slow&gt;" in render_html(r)
    assert "This campaign failed" not in render_markdown(example())


def test_a_harness_error_is_listed_as_not_detected():
    assert "1 inconclusive, 1 error (the harness failed)" in render_markdown(example())
