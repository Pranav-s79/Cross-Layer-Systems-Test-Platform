"""``crosslayer learn``: rank fault origins from past faults, if that beats the built-in ranking."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p = sub.add_parser("learn", help="learn fault localization from labeled failures; writes the model only if it beats the "
                                     "built-in ranking on held-out faults (exit 1 otherwise)")
    p.add_argument("paths", type=Path, nargs="+", metavar="PATH",
                   help="a mutation campaign's results.json, or a directory of bundles with known fault locations")
    p.add_argument("--out", type=Path, required=True, metavar="FILE", help="the model, for `crosslayer localize --model`")
    p.add_argument("--json", action="store_true", help="print the settings and the validation as JSON")
    p.set_defaults(func=run)


def _share(hits: int, of: int) -> str:
    return f"{hits}/{of} ({hits / of:.0%})" if of else "0/0"


def run(args: argparse.Namespace) -> int:
    from crosslayer.core.artifacts.metrics import write_atomic
    from crosslayer.core.diagnosis.learn import MAX_P, load_cases, train

    adapter, cases = load_cases(args.paths)
    model = train(adapter, cases)
    v: dict[str, Any] = dict(model.validation)
    if v["beats_baseline"]:
        write_atomic(json.dumps(model.to_dict(), indent=1) + "\n", args.out)
    if args.json:
        print(json.dumps({"written": v["beats_baseline"], **{k: d for k, d in model.to_dict().items() if k != "cases"}}, indent=2))
        return 0 if v["beats_baseline"] else 1
    n = v["cases"]
    print(f"cases     {n} failures from {v['groups']} distinct faults, adapter {adapter}")
    print(f"baseline  top-1 {_share(v['baseline']['top1'], n)}, top-3 {_share(v['baseline']['top3'], n)}")
    print(f"learned   top-1 {_share(v['learned']['top1'], n)}, top-3 {_share(v['learned']['top3'], n)}, on faults held out of training "
          f"and of the choice of settings")
    print(f"confident {_share(v['confident']['right'], v['confident']['calls'])} of the learned confident calls were right")
    print(f"faults    better on {v['groups_better']}, worse on {v['groups_worse']} (p = {v['p_value']:g}, needs {MAX_P:g})")
    print(f"written   {args.out}" if v["beats_baseline"] else "written   nothing: no proven gain, keep the built-in ranking")
    return 0 if v["beats_baseline"] else 1


def _apply(model_path: Path, bundle: Path) -> tuple[Any, Any, dict[str, Any]]:
    from crosslayer.core.diagnosis.learn import case_from_bundle, load_model
    from crosslayer.core.errors import ConfigError

    model = load_model(model_path)
    adapter, case = case_from_bundle(bundle)
    if adapter != model.adapter:
        raise ConfigError(f"the model was learned from adapter {model.adapter!r}, this bundle is from {adapter!r}", location=str(bundle))
    return model, case, model.localize(case)


def localize_with(model_path: Path, bundle: Path, *, limit: int, as_json: bool) -> int:
    """``crosslayer localize BUNDLE --model FILE``."""
    _, _, loc = _apply(model_path, bundle)
    if as_json:
        print(json.dumps(loc, indent=2))
        return 0
    print(f"status    {loc['status']}: {loc['reason']}")
    for rank, h in enumerate(loc["hypotheses"][:limit], start=1):
        print(f"  {rank}. {h['subsystem']:<14} p={h['probability']:.2f}  built-in p={h['baseline_probability']:.2f}, "
              f"{h['past_cases']} past fault(s)")
        for c in h["most_similar"]:
            print(f"       {c['similarity']:>4.0%} alike: {c['case']}, which also failed {', '.join(c['same_failures'])}")
    return 0


def rescore(model_path: Path, runs: list[Any]) -> list[Any]:
    """``crosslayer localize DIR --score --model FILE``: the same runs, ranked by the model."""
    from dataclasses import replace

    out = []
    for run in runs:
        model, case, loc = _apply(model_path, run.bundle)
        if case.group in model.groups:  # it has seen this fault: a hit would prove nothing
            continue
        names = [h["subsystem"] for h in loc["hypotheses"]]
        out.append(replace(run, rank=names.index(run.subsystem) + 1 if run.subsystem in names else None, interface_hit=None,
                           status=loc["status"], top=[{**h, "interface": None} for h in loc["hypotheses"][:3]]))
    print(f"left out  {len(runs) - len(out)} of {len(runs)} runs whose fault the model was trained on", file=sys.stderr)
    return out
