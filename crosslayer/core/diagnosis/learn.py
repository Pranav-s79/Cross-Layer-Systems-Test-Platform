"""Learn where faults start from past faults whose location is known.

The model is a list of past cases. A new failure asks every past case for a vote:
its weight is how alike the two failures are (which contracts failed, and which
failed first), its vote is where that past fault really was. The ranking of
:mod:`~crosslayer.core.diagnosis.localize` enters as a prior worth ``prior``
votes, so with nothing similar in the past the answer is the baseline's.

Three settings are chosen by cross-validation. Judging a model on the faults that
chose its settings flatters it, so :func:`train` nests the two: each fold is
predicted with settings chosen without it. Faults on one source line (or one named
fault run with several seeds) are near copies and always share a fold.
"""

from __future__ import annotations

import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import product
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from crosslayer.core.artifacts.bundle import MANIFEST
from crosslayer.core.diagnosis.planner import in_diagnosis
from crosslayer.core.diagnosis.scoring import truth_of
from crosslayer.core.errors import ConfigError

METHOD = "past-cases-v1"
SCHEMA_VERSION = 1
FOLDS = 5
MAX_P = 0.05
"""Largest chance, if history were no help, of the gain that lets a model be written."""
CONFIDENT = 0.95
"""How often a call must have been right on faults held out of it to be named confident."""


@dataclass(frozen=True)
class Settings:
    prior: float
    """How many votes the baseline ranking is worth."""
    sharpness: int
    """Power applied to a similarity: higher counts near-identical failures almost alone."""
    order: bool
    """Whether the contracts that failed first are compared too."""
    margin: float = 1.0
    """Lead over the runner-up from which past calls were right ``CONFIDENT`` of the time."""


# Tried in this order; on a tie the first wins, so the one closest to the baseline does.
GRID = tuple(Settings(p, s, o) for p, s, o in product((10.0, 3.0, 1.0, 0.3), (1, 3, 6), (False, True)))


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    """Cases of one group are near copies: they are never split between training and test."""
    failed: frozenset[str]
    first: frozenset[str]
    """The contracts that failed at the earliest violation time."""
    ranking: Mapping[str, float]
    """The baseline's probability per subsystem, best first."""
    subsystems: frozenset[str]
    """Every subsystem this configuration has; no other can be blamed."""
    truth: str | None = None

    def tokens(self, order: bool) -> frozenset[str]:
        return self.failed | {f"first:{c}" for c in self.first} if order else self.failed


def _alike(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


def _rank(case: Case, votes: Mapping[str, float], prior: float) -> list[tuple[str, float]]:
    """Subsystems with their share of all votes, best first; the baseline's order breaks ties."""
    names = [*case.ranking, *sorted(set(votes) - set(case.ranking))]
    score = {s: prior * case.ranking.get(s, 0.0) + votes.get(s, 0.0) for s in names if s in case.subsystems}
    total = sum(score.values()) or 1.0
    return [(s, score[s] / total) for s in sorted(score, key=lambda s: -score[s])]


def _margin(ranked: Sequence[tuple[str, float]]) -> float:
    return ranked[0][1] - (ranked[1][1] if len(ranked) > 1 else 0.0)


# -- the model ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Model:
    adapter: str
    settings: Settings
    cases: tuple[Case, ...]
    validation: Mapping[str, Any]

    @property
    def groups(self) -> set[str]:
        return {c.group for c in self.cases}

    def localize(self, case: Case) -> dict[str, Any]:
        """Same shape as ``localization.json``; every hypothesis names the past cases that voted for it."""
        tokens = case.tokens(self.settings.order)
        weighed = [(_alike(tokens, past.tokens(self.settings.order)), past) for past in self.cases]
        votes: defaultdict[str, float] = defaultdict(float)
        voters: dict[str, list[tuple[float, Case]]] = {}
        for alike, past in weighed:
            if alike and past.truth in case.subsystems:
                assert past.truth is not None
                votes[past.truth] += alike ** self.settings.sharpness
                voters.setdefault(past.truth, []).append((alike, past))
        ranked = _rank(case, votes, self.settings.prior)
        hypotheses = [{
            "subsystem": name, "probability": round(share, 4), "baseline_probability": case.ranking.get(name, 0.0),
            "past_cases": len(voters.get(name, [])),
            "most_similar": [{"case": past.id, "similarity": round(alike, 4), "same_failures": sorted(past.failed & case.failed)}
                             for alike, past in sorted(voters.get(name, []), key=lambda v: (-v[0], v[1].id))[:3]],
        } for name, share in ranked]
        margin = _margin(ranked) if ranked else None
        if not ranked:
            status, reason = "no_failures", "no contract failed"
        elif not votes:
            status, reason = "ambiguous", "no past fault failed any of these contracts: this is the baseline's ranking"
        else:
            status = "confident" if margin is not None and margin >= self.settings.margin else "ambiguous"
            reason = f"top-two margin {margin:.2f} (confident from {self.settings.margin:.2f}), {sum(map(len, voters.values()))} past faults share a failed contract"
        return {"method": METHOD, "status": status, "margin": None if margin is None else round(margin, 4), "reason": reason,
                "hypotheses": hypotheses}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION, "method": METHOD, "adapter": self.adapter,
            "settings": {"prior": self.settings.prior, "sharpness": self.settings.sharpness, "order": self.settings.order,
                         "margin": round(self.settings.margin, 4)},
            "validation": dict(self.validation),
            "cases": [{"id": c.id, "group": c.group, "truth": c.truth, "failed": sorted(c.failed), "first": sorted(c.first)}
                      for c in self.cases],
        }


def load_model(path: Path) -> Model:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read the model: {exc}", location=str(path)) from exc
    if not isinstance(doc, dict) or doc.get("method") != METHOD or doc.get("schema_version") != SCHEMA_VERSION:
        raise ConfigError(f"not a {METHOD} model (schema {SCHEMA_VERSION}); `crosslayer learn` writes one", location=str(path))
    try:
        s = doc["settings"]
        cases = tuple(Case(str(c["id"]), str(c["group"]), frozenset(map(str, c["failed"])), frozenset(map(str, c["first"])),
                           {}, frozenset(), str(c["truth"])) for c in doc["cases"])
        return Model(str(doc["adapter"]), Settings(float(s["prior"]), int(s["sharpness"]), bool(s["order"]), float(s["margin"])), cases,
                     dict(doc["validation"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"the model is damaged ({type(exc).__name__}: {exc})", location=str(path)) from exc


# -- cases from bundles and campaigns --------------------------------------------------------


def _first(violations: Mapping[str, int | None]) -> frozenset[str]:
    times = [t for t in violations.values() if t is not None]
    return frozenset(c for c, t in violations.items() if t is not None and t == min(times))


def case_from_bundle(bundle: Path) -> tuple[str, Case]:
    """The adapter's name and the bundle's failure; ``truth`` is set if the bundle is labeled."""
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
        contracts = json.loads((bundle / "contracts.json").read_text(encoding="utf-8"))["contracts"]
        loc = json.loads((bundle / "localization.json").read_text(encoding="utf-8"))
        failed = {c["result"]["contract_id"]: c["result"]["first_violation_ns"] for c in contracts
                  if c["result"]["verdict"] == "fail"}
        ranking = {h["subsystem"]: h["probability"] for h in loc["hypotheses"]}
        truth = truth_of(manifest)
        name = manifest["experiment"]["name"]
        faults = [f for f in manifest.get("faults") or [] if f.get("target_subsystem")]
        group = f"{faults[0]['name']}@{faults[0]['target_subsystem']}" if faults and not manifest.get("ground_truth") else name
        subsystems = frozenset(loc.get("subsystems", ranking))
        return manifest["adapter"]["name"], Case(f"{name}@{manifest['experiment']['seed']}", group, frozenset(failed), _first(failed),
                                                 ranking, subsystems, truth[0] if truth else None)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"cannot read the bundle's failure ({type(exc).__name__}: {exc})", location=str(bundle)) from exc


def _campaign_cases(path: Path) -> tuple[str, list[Case]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        labeled = [m for m in doc["mutants"] if m["status"] == "killed" and m["subsystem"] and m["localization"]]
        rankings = [m["localization"]["ranking"] for m in labeled]
        subsystems = frozenset({m["subsystem"] for m in doc["mutants"] if m["subsystem"]}.union(*rankings))
        return doc["adapter"], [
            Case(m["id"], f"{m['file']}:{m['line']}", frozenset(m["contracts"]), frozenset(m["first_contracts"]), ranking, subsystems,
                 m["subsystem"]) for m, ranking in zip(labeled, rankings)]
    except KeyError as exc:
        raise ConfigError(f"no {exc} recorded: run the campaign again with this version", location=str(path)) from exc
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError(f"not a campaign's results.json ({type(exc).__name__}: {exc})", location=str(path)) from exc


def load_cases(paths: Iterable[Path]) -> tuple[str, list[Case]]:
    """Every labeled failure in campaign ``results.json`` files and below directories of bundles."""
    found: dict[str, list[Case]] = {}
    seen: set[Path] = set()
    for path in paths:
        if not path.exists():
            raise ConfigError("not found", location=str(path))
        for file in [path] if path.is_file() else sorted([*path.rglob("results.json"), *path.rglob(MANIFEST)]):
            if file.resolve() in seen or in_diagnosis(file.parent):
                continue
            seen.add(file.resolve())
            if file.name != MANIFEST:
                adapter, cases = _campaign_cases(file)
            elif (file.parent / "localization.json").is_file():
                adapter, case = case_from_bundle(file.parent)
                cases = [case] if case.truth and case.failed else []
            else:
                continue
            found.setdefault(adapter, []).extend(cases)
    found = {a: c for a, c in found.items() if c}
    if len(found) > 1:
        raise ConfigError(f"the cases come from several adapters ({', '.join(sorted(found))}); a model covers one")
    if not found:
        raise ConfigError("no failures with a known fault location were found")
    return next(iter(found.items()))


# -- training and validation -------------------------------------------------------------------


def _folds(cases: Sequence[Case]) -> list[int]:
    groups = sorted({c.group for c in cases})
    random.Random(0).shuffle(groups)
    fold = {g: i % FOLDS for i, g in enumerate(groups)}
    return [fold[c.group] for c in cases]


class _Votes:
    """For every case, the votes of each fold, so any training set is a sum over folds."""

    def __init__(self, cases: Sequence[Case], folds: Sequence[int]) -> None:
        self.cases, self.folds = cases, folds
        self._table: dict[tuple[int, bool], list[list[defaultdict[str, float]]]] = {}

    def _by_fold(self, sharpness: int, order: bool) -> list[list[defaultdict[str, float]]]:
        key = (sharpness, order)
        if key not in self._table:
            tokens = [c.tokens(order) for c in self.cases]
            # Many faults fail alike: compare each distinct failure once.
            past: dict[frozenset[str], list[Counter[str]]] = {}
            for t, c, f in zip(tokens, self.cases, self.folds):
                past.setdefault(t, [Counter() for _ in range(FOLDS)])[f][str(c.truth)] += 1
            table: dict[frozenset[str], list[defaultdict[str, float]]] = {}
            for t in past:
                table[t] = [defaultdict(float) for _ in range(FOLDS)]
                for other, by_fold in past.items():
                    weight = _alike(t, other) ** sharpness
                    if weight:
                        for total, counts in zip(table[t], by_fold):
                            for truth, n in counts.items():
                                total[truth] += weight * n
            self._table[key] = [table[t] for t in tokens]
        return self._table[key]

    def rank(self, i: int, s: Settings, without: set[int]) -> list[tuple[str, float]]:
        votes: defaultdict[str, float] = defaultdict(float)
        for fold, counts in enumerate(self._by_fold(s.sharpness, s.order)[i]):
            if fold not in without:
                for truth, n in counts.items():
                    votes[truth] += n
        return _rank(self.cases[i], votes, s.prior)

    def choose(self, held_out: set[int]) -> Settings:
        """The settings that rank best on the folds not held out, each predicted from the others."""
        def predict(s: Settings) -> list[tuple[float, int]]:
            ranked = [(self.rank(i, s, held_out | {f}), self.cases[i].truth) for i, f in enumerate(self.folds) if f not in held_out]
            return [(_margin(r), _place(r, truth)) for r, truth in ranked if r]

        def quality(calls: list[tuple[float, int]]) -> tuple[int, int]:
            return sum(p == 1 for _, p in calls), sum(p <= 3 for _, p in calls)

        tried = [(s, predict(s)) for s in GRID]
        best, calls = max(tried, key=lambda t: quality(t[1]))
        margin, right = 1.0, 0
        for n, (lead, place) in enumerate(sorted(calls, reverse=True), start=1):
            right += place == 1
            if right / n >= CONFIDENT:
                margin = lead
        return replace(best, margin=margin)


def _place(ranked: Sequence[tuple[str, float]], truth: str | None) -> int:
    names = [name for name, _ in ranked]
    return names.index(truth) + 1 if truth in names else len(names) + 1000


def train(adapter: str, cases: Sequence[Case]) -> Model:
    groups = {c.group for c in cases}
    if len(groups) < 2 * FOLDS:
        raise ConfigError(f"{len(groups)} distinct faults are too few to learn from and test on; {2 * FOLDS} are the minimum")
    folds = _folds(cases)
    votes = _Votes(cases, folds)
    chosen = {f: votes.choose({f}) for f in range(FOLDS)}
    learned = [votes.rank(i, chosen[f], {f}) for i, f in enumerate(folds)]
    places = [_place(r, c.truth) for r, c in zip(learned, cases)]
    before = [_place(_rank(c, {}, 1.0), c.truth) for c in cases]
    confident = [p for p, r, f in zip(places, learned, folds) if r and _margin(r) >= chosen[f].margin]
    gain: Counter[str] = Counter()
    for c, new, old in zip(cases, places, before):
        gain[c.group] += (new == 1) - (old == 1)
    better, worse = sum(g > 0 for g in gain.values()), sum(g < 0 for g in gain.values())
    # Sign test over groups, not cases: near copies are not independent evidence.
    p = sum(math.comb(better + worse, k) for k in range(better, better + worse + 1)) / 2 ** (better + worse)
    return Model(adapter, votes.choose(set()), tuple(cases), {
        "cases": len(cases), "groups": len(groups), "folds": FOLDS,
        "baseline": {"top1": sum(p == 1 for p in before), "top3": sum(p <= 3 for p in before)},
        "learned": {"top1": sum(p == 1 for p in places), "top3": sum(p <= 3 for p in places)},
        "confident": {"calls": len(confident), "right": sum(p == 1 for p in confident)},
        "groups_better": better, "groups_worse": worse, "p_value": float(f"{p:.3g}"), "beats_baseline": p <= MAX_P,
    })
