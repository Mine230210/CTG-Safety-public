from validation.common import result


def summarize(acceptable: int, sample: int, missed_links: int, indeterminate: int) -> dict:
    output = result(acceptable, sample)
    output.update({"missed_links": missed_links, "indeterminate": indeterminate})
    return output
