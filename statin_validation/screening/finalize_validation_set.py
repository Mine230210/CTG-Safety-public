"""Exclude unsuitable reviewed trials and write the 69-trial validation set."""

from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path


def split_ids(value: str) -> list[int]:
    return [int(item) for item in str(value).split(";") if item]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reviewed-candidates", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--exclusions", type=Path, default=Path(__file__).with_name("excluded_trials.csv"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.exclusions.open(encoding="utf-8-sig") as handle:
        excluded = {row["nct_id"] for row in csv.DictReader(handle) if row["decision"] == "exclude"}
    with args.reviewed_candidates.open(encoding="utf-8") as handle:
        pairs = [row for row in csv.DictReader(handle) if row["nct_id"] not in excluded]
    connection = sqlite3.connect(f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    arms = []
    for pair in pairs:
        for arm_type, field in (("experimental", "experimental_result_arm_ids"), ("placebo", "placebo_result_arm_ids")):
            for arm_id in split_ids(pair[field]):
                row = connection.execute("""
                    SELECT r.nct_id, r.result_arm_id, r.group_id, r.group_title,
                           g.inferred_role, g.regimen_name
                    FROM results_arms r LEFT JOIN llm_arm_regimens g USING(result_arm_id)
                    WHERE r.result_arm_id=?
                """, (arm_id,)).fetchone()
                arms.append({**dict(row), "arm_type": arm_type})
    connection.close()
    if len(pairs) != 69 or len(arms) != 144:
        raise RuntimeError(f"Expected 69 trials and 144 results arms, found {len(pairs)} and {len(arms)}")
    args.output.mkdir(parents=True, exist_ok=True)
    for filename, rows in (("final_arm_pairing.csv", pairs), ("final_selected_arms.csv", arms)):
        with (args.output / filename).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader(); writer.writerows(rows)
    print({"trials": 69, "results_arms": 144})


if __name__ == "__main__":
    main()
