"""Construct trial-level reference outcomes from a licensed local crosswalk.

The crosswalk must contain ``ae_term``, ``reference_outcome`` and
``relationship`` (``direct`` or ``closely_related``). It is deliberately not
distributed because it contains MedDRA-derived terminology.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm-events", type=Path, required=True)
    parser.add_argument("--crosswalk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    events = pd.read_csv(args.arm_events)
    mapping = pd.read_csv(args.crosswalk)
    required = {"ae_term", "reference_outcome", "relationship"}
    if not required.issubset(mapping.columns):
        raise ValueError(f"crosswalk requires columns: {sorted(required)}")
    if not set(mapping["relationship"].dropna()).issubset({"direct", "closely_related"}):
        raise ValueError("relationship must be direct or closely_related")
    conflicts = mapping.groupby("ae_term")["reference_outcome"].nunique()
    if (conflicts > 1).any():
        raise ValueError("one or more AE terms map to multiple reference outcomes")
    joined = events.merge(mapping, on="ae_term", how="inner", validate="many_to_one")
    keys = ["nct_id", "result_arm_id", "reference_outcome", "event_type"]
    summed = joined.groupby(keys, as_index=False).agg(
        subjects_affected=("subjects_affected", "sum"),
        subjects_at_risk=("subjects_at_risk", "max"),
    )
    summed["subjects_affected"] = summed[["subjects_affected", "subjects_at_risk"]].min(axis=1)
    summed["proxy"] = "capped_sum"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    summed.to_csv(args.output, index=False)


if __name__ == "__main__":
    main()
