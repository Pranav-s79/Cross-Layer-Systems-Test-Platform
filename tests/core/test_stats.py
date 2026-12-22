"""The rank statistics, against exhaustive enumeration and published tables rather than against themselves."""

from __future__ import annotations

import itertools
import math
import random
import statistics

import pytest

from crosslayer.core.results.stats import (
    EXACT_LIMIT,
    critical_u,
    holm,
    mann_whitney,
    reachable,
    runs_needed,
    shift,
    smallest_p,
)


def u_statistic(baseline, candidate) -> float:
    """U counted pair by pair, straight from its definition."""
    return sum((c > b) + 0.5 * (c == b) for c in candidate for b in baseline)


def permutation_p(baseline, candidate) -> float:
    """P(U >= observed) over every way to split the pooled values: the definition of the exact test."""
    pooled, n = [*baseline, *candidate], len(candidate)
    observed = u_statistic(baseline, candidate)
    splits = hits = 0
    for chosen in itertools.combinations(range(len(pooled)), n):
        picked = set(chosen)
        splits += 1
        hits += u_statistic([v for i, v in enumerate(pooled) if i not in picked], [pooled[i] for i in chosen]) >= observed
    return hits / splits


def test_exact_p_values_match_an_exhaustive_permutation_count_with_and_without_ties():
    rng = random.Random(7)
    checked_ties = 0
    for _ in range(60):
        n, m = rng.randint(1, 5), rng.randint(1, 5)
        spread = rng.choice([3, 6, 1000])  # a small spread forces ties
        baseline, candidate = ([rng.randrange(spread) for _ in range(k)] for k in (m, n))
        result = mann_whitney(baseline, candidate)
        assert result.exact and result.p == pytest.approx(permutation_p(baseline, candidate))
        checked_ties += len({*baseline, *candidate}) < n + m
    assert checked_ties > 20


def test_the_smallest_reachable_p_is_the_best_split_of_the_same_values():
    rng = random.Random(8)
    for _ in range(60):
        n, m = rng.randint(1, 5), rng.randint(1, 5)
        pooled = sorted(rng.randrange(4) for _ in range(n + m))
        best = mann_whitney(pooled[:m], pooled[m:])
        assert mann_whitney(pooled[n:], pooled[:n]).min_p == pytest.approx(best.p) == pytest.approx(best.min_p)
    assert mann_whitney([1, 1, 1], [1, 1, 1]).min_p == 1


@pytest.mark.parametrize("n, m, one_sided_5, one_sided_2_5", [
    # Critical values of U (reject at or below) as the usual textbook tables print them, at 5% and 2.5%
    # one-sided (10% and 5% two-sided). The enumeration below checks the small ones without a table.
    (3, 3, 0, -1), (4, 4, 1, 0), (5, 5, 4, 2), (6, 6, 7, 5), (7, 7, 11, 8), (8, 8, 15, 13), (10, 10, 27, 23),
    (5, 10, 11, 8), (8, 12, 26, 22), (15, 15, 72, 64), (20, 20, 138, 127),
])
def test_critical_values_match_the_textbook_table(n, m, one_sided_5, one_sided_2_5):
    assert critical_u(n, m, 0.05) == critical_u(m, n, 0.05) == one_sided_5
    assert critical_u(n, m, 0.025) == one_sided_2_5


@pytest.mark.parametrize("n, m", [(2, 3), (3, 3), (4, 5), (6, 6), (7, 6)])
def test_critical_values_match_a_count_of_every_split(n, m):
    us = [sum(i - k for k, i in enumerate(chosen)) for chosen in itertools.combinations(range(n + m), n)]
    for alpha in (0.01, 0.05, 0.2):
        c = critical_u(n, m, alpha)
        assert sum(u <= c for u in us) <= alpha * len(us) < sum(u <= c + 1 for u in us)


def test_the_normal_approximation_agrees_with_the_exact_test_where_both_apply(monkeypatch):
    rng = random.Random(9)
    for spread in (40, 10_000):  # tied and untied
        for _ in range(20):
            baseline = [rng.randrange(spread) for _ in range(30)]
            candidate = [rng.randrange(spread) + spread // 8 for _ in range(30)]
            exact = mann_whitney(baseline, candidate)
            monkeypatch.setattr("crosslayer.core.results.stats.EXACT_LIMIT", 0)
            approximate = mann_whitney(baseline, candidate)
            monkeypatch.undo()
            assert exact.exact and not approximate.exact and approximate.p == pytest.approx(exact.p, abs=0.004)
    assert critical_u(EXACT_LIMIT, EXACT_LIMIT, 0.05) == pytest.approx(EXACT_LIMIT ** 2 / 2 - 1.645 * math.sqrt(
        EXACT_LIMIT ** 2 * (2 * EXACT_LIMIT + 1) / 12), abs=1)
    assert mann_whitney([5] * 40, [5] * 40).p == 1


def test_shift_is_the_median_pairwise_difference_and_its_bound_covers_the_truth():
    assert shift([1, 2, 3], [11, 12, 13])[0] == 10
    assert shift([1, 2], [5, 9]) == (5.5, None)  # two against two cannot bound anything at 95%
    baseline, candidate = [10, 12, 15, 11, 18], [14, 19, 13, 21, 16]
    differences = sorted(c - b for c in candidate for b in baseline)
    assert shift(baseline, candidate) == (statistics.median(differences), differences[-5])  # critical U is 4
    # The bound is where the test stops rejecting: just inside it is not rejected, just outside it is.
    bound = shift(baseline, candidate)[1]
    assert mann_whitney([c - bound - 0.5 for c in candidate], baseline).p <= 0.05
    assert mann_whitney([c - bound + 0.5 for c in candidate], baseline).p > 0.05
    rng = random.Random(10)
    trials = 1000
    covered = sum(shift([rng.expovariate(1) for _ in range(8)], [rng.expovariate(1) + 0.7 for _ in range(8)])[1] >= 0.7
                  for _ in range(trials))
    assert covered / trials >= 0.93  # nominal 95%, less sampling noise


def test_holm_matches_a_worked_example():
    # Four hypotheses: 0.01 * 4, 0.03 * 2 and 0.04 * 1 raised to it, 0.005 * 4 first.
    assert holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert holm([0.9, 0.8]) == [1.0, 1.0] and holm([]) == []


def test_tests_that_cannot_reach_significance_do_not_make_the_others_stricter():
    assert reachable([0.001] * 3 + [1.0] * 50, 0.05) == ([0, 1, 2], 3)
    assert reachable([0.05, 1.0], 0.05) == ([0], 1)
    assert reachable([0.04, 0.04], 0.05) == ([], 2)  # each alone could, both together cannot
    assert reachable([], 0.05) == ([], 1)


def test_runs_needed_is_the_first_size_that_can_reach_the_level():
    assert smallest_p(3, 3) == 1 / 20 and runs_needed(1, 1, 0.05) == 3
    assert runs_needed(2, 2, 0.05 / 10) == 5  # 1/252; four against four gives 1/70
    assert runs_needed(1, 30, 0.05) == 1 and runs_needed(1, 30, 0.01) == 2  # a long baseline lowers the need


def test_empty_samples_are_refused():
    with pytest.raises(ValueError):
        mann_whitney([], [1])
