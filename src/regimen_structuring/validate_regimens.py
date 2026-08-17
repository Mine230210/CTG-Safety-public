from __future__ import annotations

import argparse
import csv
import json
import time
from collections import defaultdict
from pathlib import Path

from src.common import connect_db, load_config, stable_int


SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_migration_qc (
  check_name TEXT PRIMARY KEY,
  severity TEXT NOT NULL,
  failed_count INTEGER NOT NULL,
  details TEXT NOT NULL,
  checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_validation_sample (
  result_arm_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  result_group_title TEXT,
  deterministic_link_status TEXT,
  protocol_arm_label TEXT,
  inferred_role TEXT,
  regimen_name TEXT,
  components_json TEXT,
  stratum TEXT NOT NULL,
  sample_order INTEGER NOT NULL,
  review_status TEXT NOT NULL
);
"""

VIEWS = """
DROP VIEW IF EXISTS v_results_arm_llm;
CREATE VIEW v_results_arm_llm AS
SELECT
  r.result_arm_id,r.nct_id,r.group_id,r.group_title,r.group_description,
  g.llm_regimen_id,g.inferred_role,g.regimen_name,
  CASE WHEN g.llm_regimen_id IS NULL THEN 'not_covered' ELSE 'covered' END AS llm_coverage_status,
  a.protocol_arm_id,a.link_method AS deterministic_arm_link_method,
  a.link_status AS deterministic_arm_link_status,p.arm_label AS protocol_arm_label,
  p.arm_type AS protocol_arm_type
FROM results_arms r
LEFT JOIN llm_arm_regimens g ON g.result_arm_id=r.result_arm_id
LEFT JOIN arm_links a ON a.result_arm_id=r.result_arm_id
LEFT JOIN protocol_arms p ON p.protocol_arm_id=a.protocol_arm_id;

DROP VIEW IF EXISTS v_llm_components_standardized;
CREATE VIEW v_llm_components_standardized AS
SELECT
  g.result_arm_id,g.nct_id,g.group_id,g.inferred_role,g.regimen_name,
  c.llm_component_id,c.component_index,c.component_type_original,
  c.name_original,c.standard_name_legacy,c.legacy_cui,
  c.dose,c.frequency,c.route,c.non_drug_details,
  x.is_rxnorm_applicable,x.query_source,x.query_term,
  x.source_rxcui AS current_rxcui,x.source_name AS current_rxnorm_name,
  x.source_tty AS current_rxnorm_tty,x.ingredient_json,
  x.mapping_method AS current_rxnorm_method,
  x.mapping_status AS current_rxnorm_status,x.concordance_status
FROM llm_arm_regimens g
JOIN llm_regimen_components c ON c.llm_regimen_id=g.llm_regimen_id
LEFT JOIN llm_component_rxnorm x ON x.llm_component_id=c.llm_component_id;

DROP VIEW IF EXISTS v_ae_with_llm_regimen;
CREATE VIEW v_ae_with_llm_regimen AS
SELECT
  c.ae_term_id,c.result_arm_id,c.nct_id,c.event_type,c.group_id,
  c.subjects_affected,c.subjects_at_risk,c.number_of_events,
  t.organ_system_original,t.event_name_original,t.meddra_pt_code,
  t.meddra_pt_name,t.meddra_primary_soc_code,t.meddra_primary_soc_name,
  r.group_title,r.group_description,
  g.inferred_role,g.regimen_name,
  CASE WHEN g.llm_regimen_id IS NULL THEN 'not_covered' ELSE 'covered' END AS llm_coverage_status
FROM ae_counts c
JOIN ae_terms t ON t.ae_term_id=c.ae_term_id
JOIN results_arms r ON r.result_arm_id=c.result_arm_id
LEFT JOIN llm_arm_regimens g ON g.result_arm_id=c.result_arm_id;
"""


def resolve(config: dict, key: str) -> Path:
    path = Path(config[key])
    return path if path.is_absolute() else Path(config["_project_root"]) / path


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        if not rows:
            return
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def build_validation_sample(conn, seed: str, total: int = 1000) -> int:
    conn.execute("DELETE FROM llm_validation_sample")
    rows = conn.execute(
        """SELECT r.result_arm_id,r.nct_id,r.group_id,r.group_title,
        COALESCE(a.link_status,'missing'),p.arm_label,g.inferred_role,g.regimen_name,
        (SELECT json_group_array(json_object(
           'type',c.component_type_original,'name',c.name_original,
           'standard_name',c.standard_name_legacy,'legacy_cui',c.legacy_cui))
         FROM llm_regimen_components c WHERE c.llm_regimen_id=g.llm_regimen_id) AS components_json,
        COALESCE(a.link_status,'missing') || '|' || COALESCE(g.inferred_role,'missing') AS stratum
        FROM llm_arm_regimens g
        JOIN results_arms r ON r.result_arm_id=g.result_arm_id
        LEFT JOIN arm_links a ON a.result_arm_id=r.result_arm_id
        LEFT JOIN protocol_arms p ON p.protocol_arm_id=a.protocol_arm_id"""
    ).fetchall()
    groups: dict[str, list[tuple]] = defaultdict(list)
    for row in rows:
        groups[row[9]].append(row)
    minimum = 3
    selected: list[tuple] = []
    for stratum, values in sorted(groups.items()):
        values.sort(key=lambda row: stable_int(seed, stratum, row[0]))
        selected.extend(values[: min(minimum, len(values))])
    remaining = max(0, total - len(selected))
    selected_ids = {row[0] for row in selected}
    pool = [row for row in rows if row[0] not in selected_ids]
    pool.sort(key=lambda row: stable_int(seed, "remainder", row[0]))
    selected.extend(pool[:remaining])
    selected = selected[:total]
    selected.sort(key=lambda row: stable_int(seed, "final", row[0]))
    conn.executemany(
        """INSERT INTO llm_validation_sample
        (result_arm_id,nct_id,group_id,result_group_title,deterministic_link_status,
         protocol_arm_label,inferred_role,regimen_name,components_json,stratum,
         sample_order,review_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        [row[:10] + (index + 1, "pending") for index, row in enumerate(selected)],
    )
    conn.commit()
    return len(selected)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config["_project_root"])
    audit = json.loads(resolve(config, "audit_summary").read_text(encoding="utf-8"))
    conn = connect_db(config["database"])
    conn.executescript(SCHEMA)
    conn.executescript(VIEWS)
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fk_count = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    expected = audit["legacy_json"]
    overlap = audit["exact_key_overlap"]
    checks: list[tuple[str, str, int | str, str]] = [
        ("sqlite_integrity", "error", 0 if integrity == "ok" else 1, f"PRAGMA integrity_check: {integrity}"),
        ("foreign_key_violations", "error", fk_count, "Rows returned by PRAGMA foreign_key_check"),
        ("legacy_only_trials", "error", overlap["legacy_only_trials"], "Structured-output NCT IDs absent from CTG Safety"),
        ("legacy_only_results_arms", "error", overlap["legacy_only_arms"], "Legacy NCT/group keys absent from results_arms"),
        ("source_trial_count_mismatch", "error", f"""SELECT ABS(
          (SELECT COUNT(*) FROM llm_source_trials)-{expected['trials']})""", "Migrated top-level trial records"),
        ("regimen_count_mismatch", "error", f"""SELECT ABS(
          (SELECT COUNT(*) FROM llm_arm_regimens)-{expected['arms']})""", "Migrated exact NCT/group arm records"),
        ("component_count_mismatch", "error", f"""SELECT ABS(
          (SELECT COUNT(*) FROM llm_regimen_components)-{audit['field_totals']['components']})""", "Migrated intervention components"),
        ("duplicate_regimen_result_arms", "error", """SELECT COUNT(*) FROM (
          SELECT result_arm_id FROM llm_arm_regimens GROUP BY result_arm_id HAVING COUNT(*)>1)""", "At most one legacy regimen per results arm"),
        ("missing_raw_json", "error", """SELECT
          (SELECT COUNT(*) FROM llm_source_trials WHERE raw_trial_json IS NULL)+
          (SELECT COUNT(*) FROM llm_arm_regimens WHERE raw_arm_json IS NULL)+
          (SELECT COUNT(*) FROM llm_regimen_components WHERE raw_component_json IS NULL)""", "Lossless raw JSON retention"),
        ("rxnorm_component_coverage", "error", """SELECT ABS(
          (SELECT COUNT(*) FROM llm_regimen_components)-
          (SELECT COUNT(*) FROM llm_component_rxnorm))""", "Every component has an RxNorm applicability/status row"),
        ("rxnorm_query_errors", "error", "SELECT COUNT(*) FROM llm_rxnorm_cache WHERE mapping_status='error'", "Live RxNorm queries requiring retry"),
        ("rxnorm_not_attempted", "error", """SELECT COUNT(*) FROM llm_component_rxnorm
          WHERE is_rxnorm_applicable=1 AND mapping_status='not_attempted'""", "Applicable components not yet processed"),
        ("legacy_error_trials", "source_anomaly", expected["error_trials"], "Legacy LLM trial-level error objects retained"),
        ("current_uncovered_results_arms", "info", overlap["current_uncovered_arms"], "CTG Safety results arms without successful structured output"),
        ("missing_regimen_name", "info", """SELECT COUNT(*) FROM llm_arm_regimens
          WHERE regimen_name IS NULL OR lower(trim(regimen_name))
          IN ('','not specified','unknown','n/a','na','none','null')""", "Legacy arms without a meaningful regimen_name"),
        ("rxnorm_different_from_legacy", "warning", """SELECT COUNT(*) FROM llm_component_rxnorm
          WHERE concordance_status='different'""", "Current single-RxCUI result differs from legacy CUI"),
        ("rxnorm_legacy_only", "info", """SELECT COUNT(*) FROM llm_component_rxnorm
          WHERE concordance_status='legacy_only'""", "Legacy CUI present but current deterministic lookup unmapped/ambiguous"),
        ("rxnorm_newly_mapped", "info", """SELECT COUNT(*) FROM llm_component_rxnorm
          WHERE concordance_status='newly_mapped'""", "Current deterministic lookup mapped a legacy-unmapped component"),
    ]
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    conn.execute("DELETE FROM llm_migration_qc")
    qc_rows = []
    for name, severity, query_or_value, details in checks:
        value = (
            int(conn.execute(query_or_value).fetchone()[0])
            if isinstance(query_or_value, str)
            else int(query_or_value)
        )
        conn.execute(
            "INSERT INTO llm_migration_qc VALUES (?,?,?,?,?)",
            (name, severity, value, details, now),
        )
        qc_rows.append(
            {"check_name": name, "severity": severity, "failed_count": value, "details": details}
        )
    sample_count = build_validation_sample(conn, config["validation_seed"])
    summary = {
        "release_id": config["release_id"],
        "generated_at": now,
        "counts": {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "llm_source_trials", "llm_arm_regimens", "llm_regimen_components",
                "llm_rxnorm_cache", "llm_component_rxnorm", "llm_validation_sample",
            )
        },
        "arm_coverage": dict(conn.execute(
            "SELECT llm_coverage_status,COUNT(*) FROM v_results_arm_llm GROUP BY 1"
        )),
        "component_types": dict(conn.execute(
            "SELECT component_type_norm,COUNT(*) FROM llm_regimen_components GROUP BY 1"
        )),
        "rxnorm_status": dict(conn.execute(
            "SELECT mapping_status,COUNT(*) FROM llm_component_rxnorm GROUP BY 1"
        )),
        "rxnorm_concordance": dict(conn.execute(
            "SELECT concordance_status,COUNT(*) FROM llm_component_rxnorm GROUP BY 1"
        )),
        "qc": qc_rows,
        "validation_sample": sample_count,
    }
    (root / "logs" / "quality_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csv(root / "logs" / "llm_migration_qc.csv", qc_rows)
    sample_cursor = conn.execute("SELECT * FROM llm_validation_sample ORDER BY sample_order")
    headers = [item[0] for item in sample_cursor.description]
    sample_rows = [dict(zip(headers, row)) for row in sample_cursor.fetchall()]
    write_csv(root / "validation" / "llm_validation_sample.csv", sample_rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    conn.close()
    hard_failures = [
        row for row in qc_rows if row["severity"] == "error" and row["failed_count"] != 0
    ]
    raise SystemExit(1 if hard_failures else 0)


if __name__ == "__main__":
    main()
