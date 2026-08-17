from validation.common import result


def summarize(usable: int, sample: int) -> dict:
    """Evaluate whether the principal regimen remains usable for arm-level comparison."""
    return result(usable, sample)
