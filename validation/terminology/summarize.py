from validation.common import result


def summarize(strata: dict[str, tuple[int, int]]) -> dict[str, dict]:
    """Keep strict mappings, semantic enhancements, and unmapped decisions separate."""
    return {name: result(successes, total) for name, (successes, total) in strata.items()}
