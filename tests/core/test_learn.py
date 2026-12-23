"""Learned fault localization: it helps only where the past says something, and it is judged on faults it never saw."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from crosslayer.cli import main
from crosslayer.core.diagnosis.learn import Case, load_cases, load_model, train
from crosslayer.core.errors import ConfigError

PARTS = ("decoder", "alu", "lsu")


def mutant(line: int, truth: str, failed: list[str], guess: str, column: int = 1) -> dict:
    ranking = {guess: 0.6, **{p: 0.2 for p in PARTS if p != guess}}
    return {"id": f"core.v:{line}:{column}:rel", "file": "core.v", "line": line, "subsystem": truth, "status": "killed",
            "contracts": failed, "first_contracts": failed[:1], "localization": {"status": "ambiguous", "ranking": ranking}}


def campaign(path: Path, mutants: list[dict]) -> Path:
    path.write_text(json.dumps({"adapter": "rv32i", "mutants": mutants}), encoding="utf-8")
    return path


def habits(faults: int = 40) -> list[dict]:
    """A decoder fault always fails the same way, and the built-in ranking always blames the ALU for it."""
    return [mutant(i, "decoder", ["c.operands", "c.path"], "alu") if i % 2 else mutant(i, "alu", ["c.result"], "alu")
            for i in range(faults)]


def bundle(root: Path, name: str, truth: str, failed: list[str], *, adapter: str = "rv32i", fault: str | None = None) -> Path:
    path = root / name
    path.mkdir(parents=True)
    manifest = {"experiment": {"name": name, "seed": 1}, "adapter": {"name": adapter},
                "faults": [{"name": fault, "target_subsystem": truth}] if fault else [],
                "ground_truth": None if fault else {"target_subsystem": truth}}
    contracts = [{"result": {"contract_id": c, "verdict": "fail", "first_violation_ns": 10 + n}} for n, c in enumerate(failed)]
    ranking = [{"subsystem": s, "interface": None, "probability": p} for s, p in (("alu", 0.7), ("decoder", 0.3))]
    for file, doc in (("manifest.json", manifest), ("contracts.json", {"contracts": contracts}),
                      ("localization.json", {"status": "ambiguous", "subsystems": list(PARTS), "hypotheses": ranking})):
        (path / file).write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_a_repeated_kind_of_fault_is_learned_and_the_answer_names_past_cases(tmp_path, capsys):
    results, out = campaign(tmp_path / "results.json", habits()), tmp_path / "model.json"
    assert main(["learn", str(results), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "baseline  top-1 20/40 (50%)" in text and "learned   top-1 40/40 (100%)" in text
    assert main(["localize", str(bundle(tmp_path, "new", "decoder", ["c.operands", "c.path"])), "--model", str(out)]) == 0
    text = capsys.readouterr().out
    assert "1. decoder" in text and "100% alike: core.v:11:1:rel, which also failed c.operands, c.path" in text


def test_history_without_a_pattern_writes_no_model(tmp_path, capsys):
    rng = random.Random(3)
    mutants = [mutant(i, rng.choice(PARTS), rng.sample(["c.a", "c.b", "c.c", "c.d"], 2), rng.choice(PARTS)) for i in range(60)]
    out = tmp_path / "model.json"
    assert main(["learn", str(campaign(tmp_path / "results.json", mutants)), "--out", str(out), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["written"] is False and not out.exists()


def test_near_copies_of_a_fault_never_vouch_for_it():
    """Each line fails in its own way, so only its own copies could tell where it is; the truth is random."""
    rng = random.Random(1)
    cases = []
    for line in range(30):
        truth = rng.choice(PARTS)
        cases += [Case(f"{line}:{n}", str(line), frozenset({f"c.{line}"}), frozenset(), {"alu": 0.6, "decoder": 0.2, "lsu": 0.2},
                       frozenset(PARTS), truth) for n in range(5)]
    v = train("rv32i", cases).validation
    assert v["learned"]["top1"] == v["baseline"]["top1"] and not v["beats_baseline"]


def test_an_unknown_failure_keeps_the_built_in_ranking(tmp_path):
    model = train(*load_cases([campaign(tmp_path / "results.json", habits())]))
    case = Case("x", "x", frozenset({"c.never_seen"}), frozenset(), {"lsu": 0.5, "alu": 0.3, "decoder": 0.2}, frozenset(PARTS))
    found = model.localize(case)
    assert [h["subsystem"] for h in found["hypotheses"]] == ["lsu", "alu", "decoder"]
    assert found["status"] == "ambiguous" and "no past fault" in found["reason"]


def test_a_subsystem_this_configuration_lacks_is_never_blamed(tmp_path):
    model = train(*load_cases([campaign(tmp_path / "results.json", habits())]))
    case = Case("x", "x", frozenset({"c.operands", "c.path"}), frozenset(), {"alu": 1.0}, frozenset({"alu", "lsu"}))
    assert [h["subsystem"] for h in model.localize(case)["hypotheses"]] == ["alu"]


def test_the_model_survives_its_file(tmp_path):
    model = train(*load_cases([campaign(tmp_path / "results.json", habits())]))
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model.to_dict()), encoding="utf-8")
    case = Case("x", "x", frozenset({"c.path"}), frozenset({"c.path"}), {"alu": 0.7, "decoder": 0.3}, frozenset(PARTS))
    assert load_model(path).localize(case) == model.localize(case)


def test_scoring_leaves_out_faults_the_model_has_seen(tmp_path, capsys):
    runs = tmp_path / "runs"
    for i in range(12):
        bundle(runs, f"old-{i}", "decoder", ["c.operands"], fault=f"f{i}")
    out = tmp_path / "model.json"
    assert main(["learn", str(runs), "--out", str(out)]) == 0
    bundle(runs, "new", "decoder", ["c.operands"], fault="fresh")
    capsys.readouterr()
    assert main(["localize", str(runs), "--score", "--model", str(out)]) == 0
    captured = capsys.readouterr()
    assert "left out  12 of 13" in captured.err and "top-1     1/1" in captured.out


@pytest.mark.parametrize("content, message", [
    ("{", "cannot read the model"), ("[]", "not a past-cases-v1 model"),
    ('{"method": "past-cases-v1", "schema_version": 1}', "damaged (KeyError"),
])
def test_a_bad_model_is_a_config_error(tmp_path, capsys, content, message):
    path = tmp_path / "model.json"
    path.write_text(content, encoding="utf-8")
    assert main(["localize", str(bundle(tmp_path, "b", "alu", ["c.a"])), "--model", str(path)]) == 4
    assert message in capsys.readouterr().err


def test_a_model_of_another_adapter_is_refused(tmp_path, capsys):
    out = tmp_path / "model.json"
    main(["learn", str(campaign(tmp_path / "results.json", habits())), "--out", str(out)])
    assert main(["localize", str(bundle(tmp_path, "b", "alu", ["c.a"], adapter="textlog")), "--model", str(out)]) == 4
    assert "learned from adapter 'rv32i'" in capsys.readouterr().err


def test_unusable_histories_say_why(tmp_path):
    old = habits()
    del old[0]["localization"]["ranking"]
    with pytest.raises(ConfigError, match="run the campaign again"):
        load_cases([campaign(tmp_path / "old.json", old)])
    with pytest.raises(ConfigError, match="3 distinct faults are too few"):
        train(*load_cases([campaign(tmp_path / "few.json", habits(3))]))
    with pytest.raises(ConfigError, match="no failures with a known"):
        load_cases([tmp_path])
    bundle(tmp_path / "mixed", "a", "alu", ["c.a"])
    bundle(tmp_path / "mixed", "b", "alu", ["c.a"], adapter="textlog")
    with pytest.raises(ConfigError, match="several adapters"):
        load_cases([tmp_path / "mixed"])
