from __future__ import annotations

import argparse
import json
from pathlib import Path

from validation.common import result


SOURCE = Path(__file__).with_name("formal_results.json")
STATES = ("strict_mapping", "semantic_enhancement", "unmapped_decisions")


def tally(row, success="acceptable", **notes):
    summary = result(row[success], row["sample"])
    if success != "acceptable":
        summary[success] = summary.pop("acceptable")
    summary.update({k: v for k, v in row.items() if k not in (success, "sample")})
    return dict(summary, **notes)


def verify_partition(row, *classes):
    if any(not isinstance(row[k], int) or row[k] < 0 for k in classes) or sum(row[k] for k in classes) != row["sample"]:
        raise ValueError(f"Invalid validation partition for {classes}")


def aggregate(raw):
    xml, linkage, terms, llm, arm = (raw[k] for k in (
        "xml_extraction", "results_arm_linkage", "terminology", "llm_regimen", "arm_pair_generation"))
    total = terms["descriptive_total"]
    rule, clinical = arm["rule_compliance"], arm["clinical_comparability"]
    for row in (xml, linkage, total):
        verify_partition(row, "acceptable", "incorrect", "indeterminate")
    verify_partition(llm, "usable", "not_usable", "indeterminate")
    verify_partition(rule, "compliant", "noncompliant", "indeterminate")
    verify_partition(dict(clinical, sample=rule["sample"]),
                     "no_apparent_concern", "potential_concern", "insufficient_information")
    if linkage["missed_links"] != linkage["incorrect"] or not (
        0 <= linkage["stored_links_correct"] <= min(linkage["acceptable"], linkage["stored_links_reviewed"])
        <= linkage["sample"]
    ):
        raise ValueError("Linkage detail does not reconcile")
    for k in ("acceptable", "sample"):
        if sum(terms[s][k] for s in STATES) != total[k]:
            raise ValueError(f"Terminology strata do not reconcile for {k}")
        for s in STATES:
            if sum(v[s][k] for v in terms["by_vocabulary"].values()) != terms[s][k]:
                raise ValueError(f"Vocabulary strata do not reconcile for {s}/{k}")
    samples = [r["sample"] for r in (xml, linkage, total, llm, rule)]
    if len(samples) != raw["validation_tasks"] or sum(samples) != raw["sampled_units"]:
        raise ValueError("Validation task count or sample size does not reconcile")
    return {
        **{k: raw[k] for k in ("dataset_version", "source_snapshot_date", "validation_tasks", "sampled_units")},
        "xml_extraction": tally(xml),
        "results_arm_linkage": tally(linkage),
        "terminology": {
            **{s: tally(terms[s]) for s in STATES},
            "descriptive_total": tally(total, interpretation="Describes the stratified sample, not database-wide terminology accuracy."),
            "by_vocabulary": {v: {s: tally(r) for s, r in d.items()} for v, d in terms["by_vocabulary"].items()},
        },
        "llm_regimen": tally(llm, "usable"),
        "arm_pair_generation": {
            "rule_compliance": tally(rule, "compliant", interpretation="Compliance among sampled generated pairs; not clinical comparability or completeness."),
            "clinical_comparability": clinical,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=SOURCE)
    args = parser.parse_args()
    raw = json.loads(args.input.read_text(encoding="utf-8"))
    summary = aggregate(raw)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
