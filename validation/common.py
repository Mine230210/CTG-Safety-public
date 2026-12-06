from __future__ import annotations

import math


def wilson(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Two-sided Wilson score interval for a binomial proportion."""
    if total <= 0:
        raise ValueError("total must be positive")
    if not 0 <= successes <= total:
        raise ValueError("successes must be between 0 and total")
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def result(successes: int, total: int) -> dict:
    lower, upper = wilson(successes, total)
    return {
        "acceptable": successes,
        "sample": total,
        "proportion": successes / total,
        "wilson_95_ci": [lower, upper],
    }
