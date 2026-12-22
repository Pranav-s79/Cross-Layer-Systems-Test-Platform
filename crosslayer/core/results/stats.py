"""Rank statistics for "did this get worse?", from two small samples.

A run gives one value per KPI, builds have a handful of runs, and latencies are
skewed, so nothing here assumes a distribution. The test is the one-sided
Mann-Whitney U test, the effect size its companion estimator (Hodges-Lehmann,
in the KPI's own unit), and the correction for testing many KPIs at once is
Holm's. Standard library only; ``tests/core/test_stats.py`` checks each against
exhaustive enumeration or published tables.
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Sequence

EXACT_LIMIT = 60
"""Pooled sample size up to which the null distribution is counted, not approximated."""


@dataclass(frozen=True)
class RankTest:
    p: float
    """P(the candidate ranks at least this high) if both samples come from one distribution."""
    min_p: float
    """The smallest ``p`` any split of these pooled values could give: below 1 / C(n+m, n) nothing can go."""
    exact: bool


@lru_cache(maxsize=4096)
def _rank_sum_counts(ranks: tuple[int, ...], n: int) -> tuple[int, ...]:
    """``counts[s]``: in how many ways ``n`` of these integer ranks sum to ``s``.

    The textbook recurrence, with every row of counts packed into one integer
    (a fixed number of bytes per sum), so adding a rank is a shift and an add.
    """
    size = len(ranks) // 8 + 1  # bytes; no count exceeds 2 ** len(ranks)
    ways = [1] + [0] * n
    for i, rank in enumerate(ranks):
        for k in range(min(i + 1, n), 0, -1):
            ways[k] += ways[k - 1] << (8 * size * rank)
    top = sum(sorted(ranks)[len(ranks) - n:])
    packed = ways[n].to_bytes(size * (top + 1), "little")
    return tuple(int.from_bytes(packed[s * size:(s + 1) * size], "little") for s in range(top + 1))


def mann_whitney(baseline: Sequence[float], candidate: Sequence[float]) -> RankTest:
    """One-sided Mann-Whitney U test that ``candidate`` tends to be larger than ``baseline``.

    Up to ``EXACT_LIMIT`` pooled values the p-value is exact, ties included
    (every split of the pooled ranks is counted); above it, the normal
    approximation with tie and continuity corrections.
    """
    n, m = len(candidate), len(baseline)
    if not n or not m:
        raise ValueError("both samples need at least one value")
    pooled = sorted([*baseline, *candidate])
    sizes = Counter(pooled)
    # Midranks doubled, so ties keep them integers: a run of ties at positions i..j has rank (i + j) / 2 + 1.
    doubled = {v: 2 * bisect_right(pooled, v) - t + 1 for v, t in sizes.items()}
    total = sum(doubled[v] for v in candidate)

    boundary = pooled[-n]  # the best case for the candidate holds the n largest values
    needed = n - sum(t for v, t in sizes.items() if v > boundary)
    min_p = math.comb(sizes[boundary], needed) / math.comb(n + m, n)

    if n + m <= EXACT_LIMIT:
        counts = _rank_sum_counts(tuple(doubled[v] for v in pooled), n)
        return RankTest(sum(counts[total:]) / math.comb(n + m, n), min_p, True)
    size = n + m
    ties = sum(t ** 3 - t for t in sizes.values())
    variance = n * m / 12 * (size + 1 - ties / (size * (size - 1)))
    if not variance:
        return RankTest(1.0, 1.0, False)
    u = (total - n * (n + 1)) / 2
    return RankTest(statistics.NormalDist().cdf((n * m / 2 + 0.5 - u) / math.sqrt(variance)), min_p, False)


@lru_cache(maxsize=4096)
def critical_u(n: int, m: int, alpha: float) -> int:
    """The largest ``c`` with P(U <= c) <= ``alpha`` for untied samples of ``n`` and ``m``; -1 if there is none."""
    if n + m > EXACT_LIMIT:
        z = statistics.NormalDist().inv_cdf(alpha)
        return max(-1, math.floor(n * m / 2 - 0.5 + z * math.sqrt(n * m * (n + m + 1) / 12)))
    counts = _rank_sum_counts(tuple(range(1, n + m + 1)), n)[n * (n + 1) // 2:]
    limit, seen, c = alpha * math.comb(n + m, n), 0, -1
    for u, ways in enumerate(counts):
        seen += ways
        if seen > limit:
            break
        c = u
    return c


def shift(baseline: Sequence[float], candidate: Sequence[float], alpha: float = 0.05) -> tuple[float, float | None]:
    """How much larger ``candidate`` is: the Hodges-Lehmann estimate and its one-sided upper confidence bound.

    The estimate is the median of all pairwise differences. The bound is the
    largest shift the test at level ``alpha`` would not reject, or None when
    the samples are too small to exclude any.
    """
    # ponytail: all n*m differences are held in memory; Monahan's selection algorithm if builds reach thousands of runs.
    differences = sorted(c - b for c in candidate for b in baseline)
    c = critical_u(len(candidate), len(baseline), alpha)
    return statistics.median(differences), differences[-1 - c] if c >= 0 else None


def smallest_p(n: int, m: int) -> float:
    """The smallest p-value untied samples of ``n`` and ``m`` can reach."""
    return 1 / math.comb(n + m, n) if n and m else 1.0


def runs_needed(n: int, m: int, alpha: float) -> int:
    """The fewest runs both samples must have before any result can reach ``alpha`` (existing extra runs count)."""
    need = 1
    while smallest_p(max(n, need), max(m, need)) > alpha:
        need += 1
    return need


def reachable(min_ps: Sequence[float], alpha: float) -> tuple[list[int], int]:
    """Tarone's rule: which tests can reach significance at all, and the family size they are corrected for.

    A test that could not pass the corrected threshold whatever the data said
    cannot raise a false alarm either, so it need not make the others stricter.
    The choice looks only at sample sizes and ties, never at which build has
    the larger values, so the error rate still holds.
    """
    for size in range(1, len(min_ps) + 1):
        able = [i for i, p in enumerate(min_ps) if p <= alpha / size]
        if len(able) <= size:
            return able, size
    return [], 1


def holm(ps: Sequence[float]) -> list[float]:
    """Holm's step-down adjusted p-values: rejecting those <= alpha keeps the chance of any false alarm <= alpha."""
    adjusted = [0.0] * len(ps)
    worst = 0.0
    for rank, i in enumerate(sorted(range(len(ps)), key=lambda i: ps[i])):
        worst = max(worst, min(1.0, (len(ps) - rank) * ps[i]))
        adjusted[i] = worst
    return adjusted
