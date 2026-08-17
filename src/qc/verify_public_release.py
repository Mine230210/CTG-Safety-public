"""Read-only checks for the unified CTG Safety public SQLite release."""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
from pathlib import Path

PUBLIC_TABLES = {
    "studies", "study_countries", "conditions", "protocol_arms",
    "protocol_interventions", "intervention_arm_labels", "results_arms",
    "arm_links", "arm_interventions", "ae_tables", "ae_terms", "ae_counts",
    "rxnorm_cache", "llm_arm_regimens", "llm_regimen_components",
    "llm_component_rxnorm", "semantic_enhancement_mappings",
    "arm_classification", "arm_pairs", "safety_claims",
}
EXPECTED_COUNTS = {"studies": 62772, "results_arms": 154054,
                   "ae_counts": 9327417, "safety_claims": 987868}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("--checksum", action="store_true")
    args = parser.parse_args()
    connection = sqlite3.connect(f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}
    checks = {"public_table_set": tables == PUBLIC_TABLES}
    for table, expected in EXPECTED_COUNTS.items():
        checks[f"count_{table}"] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == expected
    labels = {row[0] for row in connection.execute("SELECT DISTINCT direction_label FROM safety_claims")}
    checks["claim_labels"] = labels <= {"higher_risk", "lower_risk", "no_clear_difference"}
    semantic_vocabularies = {str(row[0]).casefold() for row in connection.execute(
        "SELECT DISTINCT terminology FROM semantic_enhancement_mappings"
    )}
    checks["public_semantic_vocabularies"] = semantic_vocabularies <= {"mesh", "rxnorm"}
    claim_columns = {row[1].casefold() for row in connection.execute("PRAGMA table_info(safety_claims)")}
    checks["no_meddra_claim_columns"] = not any("meddra" in column for column in claim_columns)
    connection.close()
    for name, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}\t{name}")
    if args.checksum:
        print(f"SHA256\t{sha256(args.database)}")
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
