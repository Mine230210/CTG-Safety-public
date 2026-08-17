"""Apply the completed within-trial arm review to automatic candidates.

Three automatically selected trials were removed because their AE groups did
not form a valid same-period contrast. Seven clean contrasts missed by the
strict component rule were restored after review of the full trial structure.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path

REMOVE = {"NCT00782184", "NCT01218204", "NCT01665950"}
RESCUE = {
    "NCT00065806": ("E1", "E2", "atorvastatin"),
    "NCT01059864": ("E2", "E3", "atorvastatin"),
    "NCT01929135": ("E1", "E2", "atorvastatin"),
    "NCT02030041": ("E2", "E3", "simvastatin"),
    "NCT02432040": ("E1", "E2", "atorvastatin"),
    "NCT02743364": ("E1", "E2", "simvastatin"),
    "NCT03452891": ("E1", "E2", "simvastatin"),
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--automatic-candidates", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.automatic_candidates.open(encoding="utf-8") as handle:
        rows = [row for row in csv.DictReader(handle) if row["nct_id"] not in REMOVE]
    for row in rows:
        if row["nct_id"] == "NCT00355615":
            ids = row["experimental_result_arm_ids"].split(";")
            groups = row["experimental_group_ids"].split(";")
            retained = [(arm_id, group_id) for arm_id, group_id in zip(ids, groups) if group_id != "E5"]
            row["experimental_result_arm_ids"] = ";".join(item[0] for item in retained)
            row["experimental_group_ids"] = ";".join(item[1] for item in retained)
            row["experimental_arm_count"] = str(len(retained))
            row["pairing_status"] = "included_after_within_trial_review"
    connection = sqlite3.connect(f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    for nct_id, (active_group, placebo_group, statin) in RESCUE.items():
        arms = {row["group_id"]: row for row in connection.execute(
            "SELECT result_arm_id, group_id FROM results_arms WHERE nct_id=?", (nct_id,)
        )}
        title = connection.execute("SELECT brief_title FROM studies WHERE nct_id=?", (nct_id,)).fetchone()[0]
        rows.append({
            "nct_id": nct_id, "brief_title": title,
            "experimental_result_arm_ids": str(arms[active_group]["result_arm_id"]),
            "placebo_result_arm_ids": str(arms[placebo_group]["result_arm_id"]),
            "experimental_group_ids": active_group, "placebo_group_ids": placebo_group,
            "experimental_arm_count": "1", "placebo_arm_count": "1",
            "target_statins": statin, "pairing_status": "included_after_within_trial_review",
        })
    connection.close()
    rows.sort(key=lambda row: row["nct_id"])
    if len({row["nct_id"] for row in rows}) != 76:
        raise RuntimeError(f"Expected 76 reviewed candidates, found {len({row['nct_id'] for row in rows})}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)
    print({"reviewed_candidate_trials": 76})


if __name__ == "__main__":
    main()
