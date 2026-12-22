"""Waivers: known contract failures that may not turn a run or a suite red for a while.

::

    schema_version: 1
    waivers:
      - contract: pipeline.latency        # exact contract id
        experiment: "sensor-*"            # optional: shell pattern over experiment names
        reason: "Slow DMA on rev B boards, FW-1234"
        approver: "j.doe"
        expires: 2027-01-31               # last day it holds (UTC); required
        max_violations: 3                 # optional: more than this is a new problem
        intermittent: true                # optional: a flaky contract; no warning when it passes

A waiver changes an exit verdict and nothing else, like ``--fail-on``: the
contract still runs, the bundle still says FAIL, and every report lists the
waivers that were applied. Only a FAIL can be waived; an ERROR or an
INCONCLUSIVE says the check itself did not work, so there is nothing to excuse.
Waivers rot silently unless something notices, so each one must expire, an
expired one fails the command, and one that excuses nothing is reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from crosslayer.core.contracts.evaluator import verdict_at_threshold
from crosslayer.core.contracts.loader import _ID_RE, read_document
from crosslayer.core.contracts.model import Criticality, FindingKind
from crosslayer.core.errors import ConfigError
from crosslayer.core.verdict import Verdict

SCHEMA_VERSION = 1
_REQUIRED = {"contract", "reason", "approver", "expires"}
_OPTIONAL = {"experiment", "max_violations", "intermittent"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Waiver:
    contract: str
    reason: str
    approver: str
    expires: date
    experiment: str | None = None
    max_violations: int | None = None
    intermittent: bool = False

    def covers(self, contract_id: str, experiment: str) -> bool:
        return contract_id == self.contract and fnmatchcase(experiment, self.experiment or "*")

    def expired(self, today: date) -> bool:
        return today > self.expires

    def describe(self) -> str:
        scope = f" in {self.experiment}" if self.experiment else ""
        return f"{self.contract}{scope} (until {self.expires}, approved by {self.approver}: {self.reason})"

    def to_dict(self) -> dict[str, Any]:
        """The YAML entry, with only the keys that were given."""
        doc: dict[str, Any] = {"contract": self.contract, "reason": self.reason, "approver": self.approver,
                               "expires": self.expires.isoformat()}
        if self.experiment is not None:
            doc["experiment"] = self.experiment
        if self.max_violations is not None:
            doc["max_violations"] = self.max_violations
        if self.intermittent:
            doc["intermittent"] = True
        return doc


def load_waivers(path: Path) -> tuple[Waiver, ...]:
    return parse_waivers(read_document(path), str(path))


def parse_waivers(doc: Any, source: str) -> tuple[Waiver, ...]:
    if not isinstance(doc, Mapping):
        raise ConfigError("waiver file must be a mapping", location=source)
    if doc.keys() != {"schema_version", "waivers"}:
        raise ConfigError(f"must have exactly schema_version and waivers, got {sorted(map(str, doc))}", location=source)
    if doc["schema_version"] != SCHEMA_VERSION:
        raise ConfigError(f"schema_version must be {SCHEMA_VERSION}", location=source)
    if not isinstance(doc["waivers"], list):
        raise ConfigError("must be a list", location=f"{source}: waivers")
    waivers = tuple(_parse_waiver(raw, f"{source}: waivers[{i}]") for i, raw in enumerate(doc["waivers"]))
    keys = [(w.contract, w.experiment) for w in waivers]
    repeated = sorted({c for c, e in keys if keys.count((c, e)) > 1})
    if repeated:
        raise ConfigError(f"contracts waived twice for the same experiments: {repeated}", location=f"{source}: waivers")
    return waivers


def _parse_waiver(raw: Any, where: str) -> Waiver:
    if not isinstance(raw, Mapping):
        raise ConfigError("must be a mapping", location=where)
    missing, unknown = _REQUIRED - raw.keys(), raw.keys() - _REQUIRED - _OPTIONAL
    if missing or unknown:
        raise ConfigError(f"missing keys {sorted(missing)}" if missing
                          else f"unknown keys {sorted(map(str, unknown))}", location=where)
    for key in ("contract", "reason", "approver", "experiment"):
        if key in raw and (not isinstance(raw[key], str) or not raw[key].strip()):
            raise ConfigError("must be a non-empty string", location=f"{where}.{key}")
    if not _ID_RE.match(raw["contract"]):
        raise ConfigError(f"{raw['contract']!r} is not a contract id", location=f"{where}.contract")
    bound, intermittent = raw.get("max_violations"), raw.get("intermittent", False)
    if "max_violations" in raw and (isinstance(bound, bool) or not isinstance(bound, int) or bound < 1):
        raise ConfigError("must be a positive integer", location=f"{where}.max_violations")
    if not isinstance(intermittent, bool):
        raise ConfigError("must be true or false", location=f"{where}.intermittent")
    return Waiver(raw["contract"], raw["reason"].strip(), raw["approver"].strip(),
                  _parse_date(raw["expires"], f"{where}.expires"), raw.get("experiment"), bound, intermittent)


def _parse_date(raw: Any, where: str) -> date:
    if isinstance(raw, date) and not isinstance(raw, datetime):  # YAML reads an unquoted date as one
        return raw
    try:
        if isinstance(raw, str) and _DATE_RE.match(raw):
            return date.fromisoformat(raw)
    except ValueError:
        pass
    raise ConfigError(f"must be a date such as 2027-01-31, got {raw!r}", location=where)


@dataclass(frozen=True)
class WaiverUse:
    """One failing contract that a waiver covers."""
    waiver: Waiver
    violations: int

    def to_dict(self) -> dict[str, Any]:
        return {"violations": self.violations, **self.waiver.to_dict()}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], where: str) -> "WaiverUse":
        doc = dict(raw)
        violations = doc.pop("violations", None)
        if isinstance(violations, bool) or not isinstance(violations, int):
            raise ConfigError("'violations' must be an integer", location=where)
        return cls(_parse_waiver(doc, where), violations)


@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    applied: tuple[WaiverUse, ...] = ()
    exceeded: tuple[WaiverUse, ...] = ()
    """Covered failures with more violations than the waiver allows; they still count."""


def violation_count(result: Mapping[str, Any]) -> int:
    """Violations of a contract result (as in contracts.json); stored findings are capped, stats are not."""
    count = (result.get("stats") or {}).get("violations")
    if isinstance(count, int):
        return count
    return sum(f["kind"] == FindingKind.VIOLATION for f in result.get("findings") or [])


def judge(results: Iterable[Mapping[str, Any]], verdict: Verdict, experiment: str, waivers: Sequence[Waiver],
          threshold: Criticality | None = None) -> Judgement:
    """The exit verdict of a run whose own verdict is ``verdict``, given the waivers in force.

    ``results`` are contract results as in contracts.json. Only a FAIL run can
    change, and only its waived contracts (or those below ``threshold``) are
    treated like a PASS, so a second failing contract or an undecided one still decides.
    """
    results = list(results)
    applied: dict[str, WaiverUse] = {}
    exceeded: list[WaiverUse] = []
    for r in results:
        covering = [w for w in waivers if w.covers(r["contract_id"], experiment)]
        if Verdict(r["verdict"]) is not Verdict.FAIL or not covering:
            continue
        count = violation_count(r)
        within = [w for w in covering if w.max_violations is None or count <= w.max_violations]
        if within:
            applied[r["contract_id"]] = WaiverUse(within[0], count)
        else:
            exceeded.append(WaiverUse(covering[0], count))
    if verdict is Verdict.FAIL and (applied or threshold is not None):
        verdict = verdict_at_threshold(
            ((r["severity"], r["on_fail"], Verdict.PASS if r["contract_id"] in applied else r["verdict"])
             for r in results), threshold or Criticality.MINOR)
    return Judgement(verdict, tuple(applied.values()), tuple(exceeded))


def waiver_state(waiver: Waiver, *, expired: bool, uses: Iterable[WaiverUse], over: Iterable[WaiverUse],
                 judged: Iterable[tuple[str, str]], partial: bool) -> str:
    """What became of one waiver in a run or suite.

    ``expired``, ``exceeded`` and ``applied`` as they say. Otherwise it excused
    nothing: ``unused``, which deserves a warning, unless that is expected
    (``idle``): an intermittent contract that passed, or a ``partial`` run in
    which nothing it covers was judged. ``judged`` lists the (contract id, experiment) pairs.
    """
    if expired:
        return "expired"
    if any(u.waiver == waiver for u in over):
        return "exceeded"
    if any(u.waiver == waiver for u in uses):
        return "applied"
    seen = any(waiver.covers(contract, experiment) for contract, experiment in judged)
    return "idle" if (waiver.intermittent if seen else partial) else "unused"


def waiver_messages(states: Iterable[tuple[Waiver, str]]) -> list[str]:
    """The lines a person must see: waivers that expired, were exceeded, or excuse nothing."""
    text = {"expired": "EXPIRED waiver {}: fix the failure or renew it",
            "exceeded": "EXCEEDED waiver {}: more violations than it allows",
            "unused": "WARNING unused waiver {}: nothing it covers failed, so remove it"}
    return [text[state].format(w.describe()) for w, state in states if state in text]
