"""Compare log-Wald and uncorrected Koopman 95% RR intervals."""

from __future__ import annotations

import argparse
import json
import math
import platform
import sqlite3
from collections import Counter
from functools import lru_cache
from pathlib import Path

if __package__:
    from .build_safety_claims import Z_975, VERSION, newcombe_interval
else:
    from build_safety_claims import Z_975, VERSION, newcombe_interval

CHI2_95 = Z_975**2
SPARSE_QUERY = """
    SELECT intervention_subjects_affected, intervention_subjects_at_risk,
           placebo_subjects_affected, placebo_subjects_at_risk, ci_lower, ci_upper
    FROM safety_claims
    WHERE min(intervention_subjects_affected, placebo_subjects_affected) <= 5
      AND intervention_subjects_affected + placebo_subjects_affected > 0
"""


def koopman_score(ratio: float, a: int, n1: int, c: int, n0: int) -> float:
    """Uncorrected squared score with probabilities fitted under p1=ratio*p0.

    Koopman (1984), doi:10.2307/2531405. See also Fagerland et al.,
    section 6.2.4, doi:10.1177/0962280211415469.
    """
    if ratio > 1:
        return koopman_score(1 / ratio, c, n0, a, n1)
    # Rationalize the smaller quadratic root and evaluate the discriminant
    # as a sum of nonnegative terms to avoid cancellation near boundaries.
    first, second = ratio * (n1 + c), a + n0
    discriminant = (first - second)**2 + 4 * ratio * (n1 - a) * (n0 - c)
    p0 = 2 * (a + c) / (first + second + math.sqrt(discriminant))
    p1 = ratio * p0
    delta = a / n1 - ratio * (c / n0)
    variance = p1 * (1 - p1) / n1 + ratio**2 * p0 * (1 - p0) / n0
    if variance <= 0:
        return 0.0 if delta == 0 else math.inf
    return delta**2 / variance


@lru_cache(maxsize=65536)
def koopman_interval(a: int, n1: int, c: int, n0: int) -> tuple[float, float]:
    if not (n1 > 0 and n0 > 0 and 0 <= a <= n1 and 0 <= c <= n0 and a + c > 0):
        raise ValueError("invalid or double-zero counts")
    if c == 0:
        _, upper_inverse = koopman_interval(c, n0, a, n1)
        return 1 / upper_inverse, math.inf

    def inside(log_ratio: float) -> bool:
        return koopman_score(math.exp(log_ratio), a, n1, c, n0) <= CHI2_95

    center = math.log((a / n1) / (c / n0)) if a else 0.0
    if not a:
        step = 1
        while not inside(center):
            center -= step
            step *= 2
            if center < -700:
                raise ArithmeticError("could not bracket an accepted ratio")

    def endpoint(direction: int) -> float:
        accepted, step = center, 1.0
        rejected = accepted + direction * step
        while abs(rejected) <= 700 and inside(rejected):
            accepted = rejected
            step *= 2
            rejected = accepted + direction * step
        if abs(rejected) > 700:
            raise ArithmeticError("could not bracket the score interval endpoint")
        for _ in range(42):
            middle = (accepted + rejected) / 2
            if inside(middle):
                accepted = middle
            else:
                rejected = middle
        return math.exp((accepted + rejected) / 2)

    return (endpoint(-1) if a else 0.0, endpoint(1))


def validate_examples() -> None:
    # Koopman (1984) example, independently tabulated by lumen 0.1.4.
    lo, hi = koopman_interval(36, 40, 16, 80)
    assert abs(lo - 2.939581) < 2e-5 and abs(hi - 7.152209) < 2e-5, (lo, hi)
    # Fagerland et al., Tables 2, 3 and 5 (published rounding).
    _, lo, hi = newcombe_interval(7, 34, 1, 34)
    assert round(lo, 3) == 0.019 and round(hi, 2) == 0.34, (lo, hi)
    # Newcombe (1998), Table II, method 10.
    for counts, expected in [((0, 10, 0, 20), (-0.1611, 0.2775)),
                             ((10, 10, 0, 10), (0.6075, 1.0))]:
        _, lo, hi = newcombe_interval(*counts)
        assert (round(lo, 4), round(hi, 4)) == expected, (lo, hi)
    # For 0/n vs n/n, the finite limit solves n*r/(1-r) = z².
    bound = CHI2_95 / (10 + CHI2_95)
    assert math.isclose(koopman_interval(0, 10, 10, 10)[1], bound, rel_tol=1e-11)
    lo, hi = koopman_interval(10, 10, 0, 10)
    assert hi == math.inf and math.isclose(lo, 1 / bound, rel_tol=1e-11)
    lo, hi = koopman_interval(5, 5, 5, 5)
    assert math.isclose(lo, 1 / hi, rel_tol=1e-11) and lo < 1 < hi


def summarize(conn: sqlite3.Connection) -> dict:
    validate_examples()
    keys = ("sparse", "wald_include", "koopman_include", "both_include",
            "both_exclude", "wald_only_excludes", "koopman_only_excludes",
            "zero_lower_bound", "infinite_upper_bound", "failed")
    counts = dict.fromkeys(keys, 0)
    failures = Counter()
    for a, n1, c, n0, wlo, whi in conn.execute(SPARSE_QUERY):
        wald = wlo <= 1 <= whi
        counts["sparse"] += 1
        counts["wald_include"] += wald
        try:
            lo, hi = koopman_interval(a, n1, c, n0)
        except (ArithmeticError, ValueError) as exc:
            failures[str(exc)] += 1
            counts["failed"] += 1
            continue
        counts["zero_lower_bound"] += lo == 0
        counts["infinite_upper_bound"] += hi == math.inf
        koopman = lo <= 1 <= hi
        # Independent check of the inversion at RR=1: Pearson's uncorrected
        # 2x2 chi-square statistic with the pooled null probability.
        total = n1 + n0
        events = a + c
        chi2 = (total * (a * n0 - c * n1)**2 /
                (n1 * n0 * events * (total - events))) if events < total else 0.0
        if koopman != (chi2 <= CHI2_95):
            raise ValueError(f"Koopman/Pearson inclusion mismatch for {(a, n1, c, n0)}")
        counts["koopman_include"] += koopman
        if wald and koopman:
            counts["both_include"] += 1
        elif not wald and not koopman:
            counts["both_exclude"] += 1
        elif koopman:
            counts["wald_only_excludes"] += 1
        else:
            counts["koopman_only_excludes"] += 1
    counts["agreed"] = counts["both_include"] + counts["both_exclude"]
    counts["disagreed"] = counts["wald_only_excludes"] + counts["koopman_only_excludes"]
    counts["compared"] = counts["sparse"] - counts["failed"]
    assert counts["agreed"] + counts["disagreed"] == counts["compared"]
    return {**counts, "failure_reasons": dict(failures),
            "agreement_fraction": counts["agreed"] / counts["compared"] if counts["compared"] else None,
            "python": platform.python_version(), "calculation_version": VERSION}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    with sqlite3.connect(parser.parse_args().database.resolve().as_uri() + "?mode=ro", uri=True) as db:
        print(json.dumps(summarize(db), indent=2))
