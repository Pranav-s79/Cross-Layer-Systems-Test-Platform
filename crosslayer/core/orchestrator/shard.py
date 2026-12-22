"""Split a suite or a mutation campaign over machines that do not talk to each other.

``--shard I/N`` runs one of N parts. Every machine computes the same split from
the same inputs, so there is no server and no lock: the parts are disjoint and
together cover everything exactly once. ``crosslayer merge`` puts the outputs
back together, and trusts nothing to have gone well: each output records which
part it is and digests of its inputs and of the split, so a missing, repeated
or foreign part is an error, never a smaller green result.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, Sequence

from crosslayer.core.artifacts.bundle import MANIFEST
from crosslayer.core.errors import ConfigError
from crosslayer.core.telemetry.store import canonical_json

MAX_SHARDS = 1000
OUTPUT_FILES = {"summary.json": "suite", "results.json": "campaign"}


@dataclass(frozen=True)
class Shard:
    index: int
    count: int

    def __str__(self) -> str:
        return f"{self.index}/{self.count}"

    @classmethod
    def parse(cls, text: str) -> "Shard":
        match = re.fullmatch(r"([0-9]{1,4})/([0-9]{1,4})", text)
        shard = cls(int(match[1]), int(match[2])) if match else None
        if shard is None or not 1 <= shard.index <= shard.count <= MAX_SHARDS:
            raise ConfigError(f"expected I/N with 1 <= I <= N <= {MAX_SHARDS}, got {text!r}", location="--shard")
        return shard


def digest(document: Any) -> str:
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


def assign(units: Sequence[Sequence[str]], seconds: Mapping[str, float], count: int) -> dict[str, int]:
    """Id -> shard number (from 1). Each unit, a group of ids, stays together.

    Longest unit first, each to the shard with the least work so far; ties go
    to the shard with fewer ids, then the lower number. An id without a recorded duration
    counts as an average one, so with no durations this deals the units out evenly.
    """
    known = [seconds[i] for unit in units for i in unit if i in seconds]
    default = sum(known) / len(known) if known else 1.0
    costs = [sum(seconds.get(i, default) for i in unit) for unit in units]
    load, size = [0.0] * count, [0] * count
    out: dict[str, int] = {}
    for n in sorted(range(len(units)), key=lambda n: (-costs[n], n)):
        target = min(range(count), key=lambda k: (load[k], size[k], k))
        load[target] += costs[n]
        size[target] += len(units[n])
        out.update(dict.fromkeys(units[n], target + 1))
    return out


def load_durations(path: Path, wanted: Collection[str],
                   runs: Mapping[str, tuple[str, int]] | None = None) -> dict[str, float]:
    """Recorded seconds per id, from an earlier summary or campaign results, or from the run index.

    ``runs`` maps an id to its (experiment name, seed), which is how the index
    knows it; without it an index is refused.
    """
    try:
        with path.open("rb") as fh:
            is_index = fh.read(16) == b"SQLite format 3\0"
        found = _index_durations(path, runs) if is_index else _json_durations(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ConfigError(f"no durations could be read: {exc}", location=str(path)) from exc
    out = {i: s for i, s in found.items() if i in wanted}
    if not out:
        raise ConfigError("records no duration for anything selected here", location=str(path))
    return out


def _json_durations(path: Path) -> dict[str, float]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if "mutants" in doc:
        pairs = [(m["id"], m["duration_s"]) for m in doc["mutants"]]
    else:
        pairs = [(e["id"], e["seconds"]) for e in doc["experiments"] if e["verdict"] is not None]
    if not all(isinstance(s, (int, float)) and math.isfinite(s) and s >= 0 for _, s in pairs):
        raise ValueError("a duration is not a non-negative number")
    return {str(i): float(s) for i, s in pairs}


def _index_durations(path: Path, runs: Mapping[str, tuple[str, int]] | None) -> dict[str, float]:
    from crosslayer.core.results.index import RunIndex

    if runs is None:
        raise ValueError("a run index holds no mutant durations; give a campaign's results.json")
    with RunIndex(path) as index:
        rows = index.query("SELECT experiment, seed, timings FROM runs WHERE timings IS NOT NULL "
                           "ORDER BY started_at, run_id")[1]
    latest = {(name, seed): sum(json.loads(timings).values()) for name, seed, timings in rows}
    return {i: latest[key] for i, key in runs.items() if key in latest}


# -- reading shard outputs back ----------------------------------------------------


@dataclass(frozen=True)
class ShardOutput:
    path: Path
    kind: str
    """``suite`` or ``campaign``."""
    doc: Mapping[str, Any]

    @property
    def record(self) -> Mapping[str, Any]:
        return self.doc["shard"]

    def __str__(self) -> str:
        return f"shard {self.record['index']}/{self.record['count']} ({self.path})"


def _outputs(path: Path) -> Iterable[tuple[Path, str]]:
    """Output directories at or under ``path``; bundles are not searched, since they hold foreign files."""
    if not path.is_dir():
        raise ConfigError("not a directory", location=str(path))
    for root, dirs, files in os.walk(path):
        dirs.sort()
        found = [name for name in OUTPUT_FILES if name in files]
        if MANIFEST in files or found:
            dirs.clear()
        if found and MANIFEST not in files:
            yield Path(root), found[0]


def load_shards(paths: Iterable[Path]) -> list[ShardOutput]:
    """The complete, matching set of shards under ``paths``, in shard order, or a ``ConfigError``."""
    shards: list[ShardOutput] = []
    for path in paths:
        found = list(_outputs(path))
        if not found:
            raise ConfigError(f"no suite or campaign output here (no {' or '.join(OUTPUT_FILES)})", location=str(path))
        for directory, name in found:
            try:
                doc = json.loads((directory / name).read_text(encoding="utf-8"))
                record = doc["shard"]
                if record is None:
                    raise ConfigError("not a shard: it was run without --shard", location=str(directory))
                Shard.parse(f"{record['index']}/{record['count']}")
                if not all(isinstance(record[k], str) for k in ("inputs", "assignment")):
                    raise TypeError("digests must be strings")
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ConfigError(f"unreadable shard record: {type(exc).__name__}: {exc}",
                                  location=str(directory / name)) from exc
            shards.append(ShardOutput(directory, OUTPUT_FILES[name], doc))
    if not shards:
        raise ConfigError("nothing to merge")
    shards.sort(key=lambda s: s.record["index"])
    first = shards[0]
    for other in shards[1:]:
        if other.kind != first.kind:
            raise ConfigError(f"{other} is a {other.kind}, {first} is a {first.kind}")
        if other.record["count"] != first.record["count"]:
            raise ConfigError(f"{other} and {first} come from different splits")
        if other.record["inputs"] != first.record["inputs"]:
            raise ConfigError(f"{other} ran different inputs than {first}: the suite or campaign, an experiment, a "
                              "contract, the system under test, a waiver, or an option such as --retries differs")
        if other.record["assignment"] != first.record["assignment"]:
            raise ConfigError(f"{other} and {first} split the work differently; give every shard the same --durations file")
    given = [s.record["index"] for s in shards]
    repeated = sorted({i for i in given if given.count(i) > 1})
    if repeated:
        raise ConfigError(f"shards given more than once: {repeated}: "
                          + ", ".join(str(s.path) for s in shards if s.record["index"] in repeated))
    missing = sorted(set(range(1, first.record["count"] + 1)) - set(given))
    if missing:
        raise ConfigError(f"missing shards {missing} of {first.record['count']}; "
                          "a merge without them would say less than it seems to")
    return shards
