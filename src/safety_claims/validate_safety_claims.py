"""Validate generated CTG Safety arm-pair and safety-claim tables."""

from __future__ import annotations

import importlib.util
import argparse
import json
import math
import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "outputs" / "safety_claims" / "data" / "ctg_safety_claims.sqlite"
MANIFEST = ROOT / "outputs" / "safety_claims" / "data" / "safety_claim_manifest.json"
BUILD = ROOT / "src" / "safety_claims" / "build_safety_claims.py"


def load_builder():
    spec = importlib.util.spec_from_file_location("claim_builder", BUILD)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DB)
    parser.add_argument("--manifest", type=Path, help="Optional separate build manifest")
    parser.add_argument("--report", type=Path, help="Write a report explicitly; otherwise print checks only")
    parser.add_argument("--full", action="store_true", help="Compare the builder against all stored comparisons")
    args = parser.parse_args()
    builder = load_builder()
    manifest_path = args.manifest or (MANIFEST if args.database == DB else None)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path else None
    con = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append((name, bool(passed), detail))

    for table, key in (
        ("arm_classification", "result_arm_id"),
        ("arm_pairs", "arm_pair_id"),
        ("safety_claims", "claim_id"),
    ):
        total, unique = con.execute(
            f"SELECT count(*), count(DISTINCT {key}) FROM {table}"
        ).fetchone()
        check(f"{table}_unique_key", total == unique, f"rows={total}; unique={unique}")

    claims = con.execute("SELECT count(*) FROM safety_claims").fetchone()[0]
    if manifest:
        check("manifest_claim_count", claims == manifest["counts"]["claims"],
              f"database={claims}; manifest={manifest['counts']['claims']}")
    bad_numeric = con.execute(
        """SELECT count(*) FROM safety_claims
           WHERE risk_difference IS NULL OR rd_ci_lower IS NULL OR rd_ci_upper IS NULL
              OR rd_ci_lower>=rd_ci_upper OR rd_ci_lower>risk_difference OR rd_ci_upper<risk_difference
              OR estimability_status NOT IN ('estimable', 'double_zero_not_estimable')
              OR (estimability_status='estimable' AND
                   (risk_ratio IS NULL OR risk_ratio<=0 OR ci_lower IS NULL OR ci_lower<=0
                    OR ci_upper IS NULL OR ci_upper<ci_lower OR p_value IS NULL OR p_value<0 OR p_value>1
                    OR direction_label IS NULL))
              OR (estimability_status='double_zero_not_estimable' AND
                   (risk_ratio IS NOT NULL OR ci_lower IS NOT NULL OR ci_upper IS NOT NULL
                    OR p_value IS NOT NULL OR direction_label IS NOT NULL OR continuity_correction IS NOT NULL
                    OR risk_difference<>0 OR rd_ci_lower>=0 OR rd_ci_upper<=0))"""
    ).fetchone()[0]
    check("effect_bounds", bad_numeric == 0, f"invalid rows={bad_numeric}")
    bad_counts = con.execute(
        """SELECT count(*) FROM safety_claims
           WHERE intervention_subjects_at_risk<=0 OR placebo_subjects_at_risk<=0
              OR intervention_subjects_affected<0 OR placebo_subjects_affected<0
              OR intervention_subjects_affected>intervention_subjects_at_risk
              OR placebo_subjects_affected>placebo_subjects_at_risk
              OR (intervention_subjects_affected=0 AND placebo_subjects_affected=0)
                 <> (estimability_status='double_zero_not_estimable')"""
    ).fetchone()[0]
    check("valid_2x2_counts", bad_counts == 0, f"invalid rows={bad_counts}")
    bad_pair = con.execute(
        """SELECT count(*) FROM arm_pairs p
           LEFT JOIN arm_classification i ON i.result_arm_id=p.intervention_result_arm_id
           LEFT JOIN arm_classification c ON c.result_arm_id=p.placebo_result_arm_id
           WHERE i.arm_class IS NOT 'intervention' OR c.arm_class IS NOT 'pure_placebo'
              OR i.nct_id<>c.nct_id OR p.nct_id<>i.nct_id"""
    ).fetchone()[0]
    check("arm_pair_eligibility", bad_pair == 0, f"invalid pairs={bad_pair}")
    columns = {r[1] for r in con.execute("PRAGMA table_info(safety_claims)")}
    forbidden = {"meddra_pt_code", "meddra_pt_name", "meddra_primary_soc_code", "meddra_primary_soc_name"}
    check("no_meddra_licensed_fields", not (columns & forbidden), f"found={sorted(columns & forbidden)}")

    mismatches = examined = 0
    sample = con.execute("SELECT * FROM safety_claims" if args.full else
                         "SELECT * FROM safety_claims ORDER BY claim_id LIMIT 2000")
    for row in sample:
        examined += 1
        effect = builder.effect_estimate(
            row["intervention_subjects_affected"], row["intervention_subjects_at_risk"],
            row["placebo_subjects_affected"], row["placebo_subjects_at_risk"],
        )
        for field in ("risk_ratio", "ci_lower", "ci_upper", "p_value", "continuity_correction", *builder.RD_COLUMNS):
            expected, actual = effect.get(field), row[field]
            if expected != actual and (expected is None or actual is None or
                    not math.isclose(expected, actual, rel_tol=1e-12, abs_tol=1e-15)):
                mismatches += 1
                break
        else:
            text = builder.claim_sentence(
                row["condition_original"] or "the registered condition", row["intervention_label"],
                row["event_name_original"], row["event_type"],
                row["intervention_subjects_affected"], row["intervention_subjects_at_risk"],
                row["placebo_subjects_affected"], row["placebo_subjects_at_risk"])
            if (row["claim_text"] != text or row["direction_label"] != effect.get("direction_label")
                    or row["estimability_status"] != effect["estimability_status"]
                    or row["calculation_version"] != builder.VERSION):
                mismatches += 1
    check("stored_builder_agreement", examined > 0 and mismatches == 0,
          f"examined={examined}; mismatches={mismatches}")

    con.close()
    report = {
        "validation_status": "PASS" if all(x[1] for x in checks) else "FAIL",
        "checks": [{"check": n, "passed": p, "detail": d} for n, p, d in checks],
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for name, passed, detail in checks:
        print(f"{'PASS' if passed else 'FAIL'}\t{name}\t{detail}")
    if report["validation_status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
