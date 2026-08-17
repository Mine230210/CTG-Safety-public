from validation.common import result


def summarize(acceptable: int, sample: int) -> dict:
    """Summarize agreement between XML fields and extracted database records."""
    return result(acceptable, sample)
