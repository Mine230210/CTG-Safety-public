"""Read-only checks for the unified CTG Safety public SQLite release."""

from __future__ import annotations

import argparse
import csv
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
RELEASE = "0.1.1"
EXPECTED_COUNTS = {
    "studies": 62772, "study_countries": 151575, "conditions": 105856,
    "protocol_arms": 137492, "protocol_interventions": 138822,
    "intervention_arm_labels": 203102, "results_arms": 154054,
    "arm_links": 154054, "arm_interventions": 120452, "ae_tables": 125544,
    "ae_terms": 2878099, "ae_counts": 9327417, "rxnorm_cache": 34836,
    "llm_arm_regimens": 153791, "llm_regimen_components": 226527,
    "llm_component_rxnorm": 226527, "semantic_enhancement_mappings": 15006,
    "arm_classification": 153791, "arm_pairs": 29718, "safety_claims": 1922586,
}
CLAIM_FIELDS = {
    "claim_id", "arm_pair_id", "ae_term_id", "risk_ratio", "ci_lower", "ci_upper",
    "p_value", "continuity_correction", "estimability_status", "direction_label", "claim_text",
    "calculation_version", "risk_difference", "rd_ci_lower", "rd_ci_upper",
}
PUBLIC_AE_TERM_FIELDS = {
    "ae_term_id", "ae_table_id", "nct_id", "event_type", "category_index",
    "event_index", "organ_system_original", "event_name_original", "event_description",
    "event_vocab", "event_assessment", "mapping_method", "mapping_status",
    "review_status", "source_term_flag",
}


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
    parser.add_argument("--dictionary", type=Path, help="Also check fields and positions in the v0.1.1 data dictionary")
    parser.add_argument("--integrity", action="store_true", help="Run full SQLite integrity and declared-FK checks")
    args = parser.parse_args()
    connection = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND substr(name,1,7) <> 'sqlite_'"
    )}
    checks = {"public_table_set": tables == PUBLIC_TABLES}
    if not checks["public_table_set"]:
        print(f"FAIL\tpublic_table_set\tmissing={sorted(PUBLIC_TABLES - tables)}\textra={sorted(tables - PUBLIC_TABLES)}")
        connection.close()
        raise SystemExit(1)
    schema = {t: list(connection.execute(f"PRAGMA table_info({t})")) for t in sorted(PUBLIC_TABLES)}
    actual_fields = {(t, r[1], r[0] + 1, r[2]) for t, fields in schema.items() for r in fields}
    checks["252_fields"] = len(actual_fields) == 252
    for table, expected in EXPECTED_COUNTS.items():
        checks[f"count_{table}"] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == expected
    checks["distinct_nonmetadata_original_ae_terms"] = connection.execute("""
        SELECT count(DISTINCT event_name_original) FROM ae_terms
        WHERE trim(event_name_original) <> '' AND coalesce(mapping_status,'') <> 'metadata'
    """).fetchone()[0] == 159094
    checks["public_ae_term_fields"] = {r[1] for r in schema["ae_terms"]} == PUBLIC_AE_TERM_FIELDS
    claim_columns = {row[1].casefold() for row in schema["safety_claims"]}
    checks["v011_claim_fields"] = CLAIM_FIELDS <= claim_columns and len(claim_columns) == 36
    if not checks["v011_claim_fields"]:
        print("FAIL\tv011_claim_fields")
        connection.close()
        raise SystemExit(1)
    estimable, double_zero = connection.execute("""
        SELECT count(CASE WHEN estimability_status='estimable' THEN 1 END),
               count(CASE WHEN estimability_status='double_zero_not_estimable' THEN 1 END)
        FROM safety_claims
    """).fetchone()
    checks["safety_claim_estimability_partition"] = (
        estimable == 987868 and double_zero == 934718
        and connection.execute("SELECT count(*) FROM safety_claims").fetchone()[0] == estimable + double_zero
    )
    labels = {row[0] for row in connection.execute("SELECT DISTINCT direction_label FROM safety_claims")}
    allowed = {"higher_risk", "lower_risk", "no_clear_difference"}
    checks["claim_labels"] = labels <= (allowed | {None})
    checks["claim_calculation_version"] = connection.execute(
        "SELECT DISTINCT calculation_version FROM safety_claims").fetchall() == [(RELEASE,)]
    checks["claim_rr_and_rd_bounds"] = connection.execute("""
        SELECT count(*) FROM safety_claims
        WHERE rd_ci_lower IS NULL OR rd_ci_upper IS NULL OR risk_difference IS NULL
           OR rd_ci_lower >= rd_ci_upper OR rd_ci_lower > risk_difference OR rd_ci_upper < risk_difference
           OR (estimability_status='estimable' AND
               (risk_ratio IS NULL OR risk_ratio <= 0 OR ci_lower IS NULL OR ci_lower <= 0
                OR ci_upper IS NULL OR ci_upper < ci_lower OR p_value IS NULL OR p_value NOT BETWEEN 0 AND 1
                OR direction_label IS NULL OR continuity_correction IS NULL
                OR continuity_correction NOT IN (0, 0.5)))
           OR (estimability_status='double_zero_not_estimable' AND
               (intervention_subjects_affected <> 0 OR placebo_subjects_affected <> 0
                OR risk_ratio IS NOT NULL OR ci_lower IS NOT NULL OR ci_upper IS NOT NULL
                OR p_value IS NOT NULL OR direction_label IS NOT NULL OR continuity_correction IS NOT NULL
                OR risk_difference <> 0 OR rd_ci_lower >= 0 OR rd_ci_upper <= 0))
    """).fetchone()[0] == 0
    semantic_vocabularies = {str(row[0]).casefold() for row in connection.execute(
        "SELECT DISTINCT terminology FROM semantic_enhancement_mappings"
    )}
    checks["public_semantic_vocabularies"] = semantic_vocabularies == {"mesh", "rxnorm"}
    checks["no_meddra_schema_fields"] = not any("meddra" in (t + "." + col).casefold() for t, col, *_ in actual_fields)
    if args.dictionary:
        with args.dictionary.open(encoding="utf-8-sig", newline="") as stream:
            fields = [(r["table"], r["column"], int(r["position"]), r["sqlite_type"]) for r in csv.DictReader(stream)]
        checks["dictionary_field_coverage"] = len(fields) == 252 and set(fields) == actual_fields
    if args.integrity:
        checks["sqlite_integrity"] = connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        checks["declared_foreign_keys"] = connection.execute("PRAGMA foreign_key_check").fetchone() is None
    connection.close()
    for name, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}\t{name}")
    if args.checksum:
        print(f"SHA256\t{sha256(args.database)}")
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
