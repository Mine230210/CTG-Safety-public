"""Validate generated CTG Safety arm-pair and safety-claim tables."""

from __future__ import annotations

import importlib.util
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
    builder = load_builder()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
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
    check(
        "manifest_claim_count",
        claims == manifest["counts"]["claims"],
        f"database={claims}; manifest={manifest['counts']['claims']}",
    )
    bad_numeric = con.execute(
        """SELECT count(*) FROM safety_claims
           WHERE risk_ratio IS NULL OR risk_ratio<=0 OR ci_lower<=0 OR ci_upper<ci_lower
              OR p_value<0 OR p_value>1 OR estimability_status<>'estimable'"""
    ).fetchone()[0]
    check("effect_bounds", bad_numeric == 0, f"invalid rows={bad_numeric}")
    bad_counts = con.execute(
        """SELECT count(*) FROM safety_claims
           WHERE intervention_subjects_at_risk<=0 OR placebo_subjects_at_risk<=0
              OR intervention_subjects_affected<0 OR placebo_subjects_affected<0
              OR intervention_subjects_affected>intervention_subjects_at_risk
              OR placebo_subjects_affected>placebo_subjects_at_risk
              OR (intervention_subjects_affected=0 AND placebo_subjects_affected=0)"""
    ).fetchone()[0]
    check("valid_2x2_counts", bad_counts == 0, f"invalid rows={bad_counts}")
    bad_pair = con.execute(
        """SELECT count(*) FROM arm_pairs p
           LEFT JOIN arm_classification i ON i.result_arm_id=p.intervention_result_arm_id
           LEFT JOIN arm_classification c ON c.result_arm_id=p.placebo_result_arm_id
           WHERE i.arm_class<>'intervention' OR c.arm_class<>'pure_placebo'
              OR i.nct_id<>c.nct_id OR p.nct_id<>i.nct_id"""
    ).fetchone()[0]
    check("arm_pair_eligibility", bad_pair == 0, f"invalid pairs={bad_pair}")
    columns = {r[1] for r in con.execute("PRAGMA table_info(safety_claims)")}
    forbidden = {"meddra_pt_code", "meddra_pt_name", "meddra_primary_soc_code", "meddra_primary_soc_name"}
    check("no_meddra_licensed_fields", not (columns & forbidden), f"found={sorted(columns & forbidden)}")

    mismatches = 0
    sample = con.execute(
        "SELECT * FROM safety_claims ORDER BY claim_id LIMIT 2000"
    ).fetchall()
    for row in sample:
        effect = builder.effect_estimate(
            row["intervention_subjects_affected"], row["intervention_subjects_at_risk"],
            row["placebo_subjects_affected"], row["placebo_subjects_at_risk"],
        )
        for field in ("risk_ratio", "ci_lower", "ci_upper", "p_value"):
            if not math.isclose(effect[field], row[field], rel_tol=1e-12, abs_tol=1e-15):
                mismatches += 1
                break
    check("exact_recalculation", mismatches == 0, f"sample={len(sample)}; mismatches={mismatches}")

    con.close()
    report = {
        "validation_status": "PASS" if all(x[1] for x in checks) else "FAIL",
        "checks": [{"check": n, "passed": p, "detail": d} for n, p, d in checks],
    }
    path = ROOT / "outputs" / "safety_claims" / "validation_report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for name, passed, detail in checks:
        print(f"{'PASS' if passed else 'FAIL'}\t{name}\t{detail}")
    if report["validation_status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
