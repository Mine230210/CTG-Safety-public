from __future__ import annotations

import argparse
import csv
import json
import math
import time
from collections import defaultdict
from pathlib import Path

from src.common import connect_db, load_config, stable_int


VALIDATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS qc_results (
  check_name TEXT PRIMARY KEY,
  severity TEXT NOT NULL,
  failed_count INTEGER NOT NULL,
  details TEXT,
  checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS validation_extraction_sample (
  nct_id TEXT PRIMARY KEY,
  source_file TEXT NOT NULL,
  stratum TEXT NOT NULL,
  sample_order INTEGER NOT NULL,
  review_status TEXT,
  reviewer_1 TEXT,
  reviewer_2 TEXT,
  adjudication TEXT
);
CREATE TABLE IF NOT EXISTS validation_ae_mapping_sample (
  ae_term_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL,
  event_type TEXT,
  organ_system_original TEXT,
  event_name_original TEXT,
  source_vocab TEXT,
  mapping_method TEXT,
  mapping_status TEXT,
  meddra_pt_code TEXT,
  meddra_pt_name TEXT,
  sample_order INTEGER NOT NULL,
  reviewer_1_code TEXT,
  reviewer_2_code TEXT,
  adjudicated_code TEXT,
  error_category TEXT,
  review_status TEXT
);
CREATE TABLE IF NOT EXISTS validation_condition_sample (
  condition_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL,
  condition_original TEXT,
  mesh_descriptor_name TEXT,
  mapping_method TEXT,
  mapping_status TEXT,
  sample_order INTEGER NOT NULL,
  reviewer_1_id TEXT,
  reviewer_2_id TEXT,
  adjudicated_id TEXT,
  error_category TEXT,
  review_status TEXT
);
CREATE TABLE IF NOT EXISTS validation_arm_sample (
  result_arm_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL,
  group_id TEXT,
  result_group_title TEXT,
  protocol_arm_label TEXT,
  source_arm_role TEXT,
  link_method TEXT,
  link_status TEXT,
  similarity REAL,
  sample_order INTEGER NOT NULL,
  reviewer_1_link TEXT,
  reviewer_2_link TEXT,
  adjudicated_link TEXT,
  error_category TEXT,
  review_status TEXT
);
"""


def run_qc(conn) -> list[dict]:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    table_columns = {
        table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for table in ("ae_counts", "ae_tables", "ae_terms")
    }
    if "source_consistency_flag" not in table_columns["ae_counts"]:
        conn.execute("ALTER TABLE ae_counts ADD COLUMN source_consistency_flag TEXT")
    if "threshold_flag" not in table_columns["ae_tables"]:
        conn.execute("ALTER TABLE ae_tables ADD COLUMN threshold_flag TEXT")
    if "source_term_flag" not in table_columns["ae_terms"]:
        conn.execute("ALTER TABLE ae_terms ADD COLUMN source_term_flag TEXT")
    conn.execute("""UPDATE ae_counts SET source_consistency_flag=CASE
      WHEN subjects_affected IS NOT NULL AND subjects_at_risk IS NOT NULL
       AND subjects_affected>subjects_at_risk THEN 'affected_gt_at_risk'
      ELSE NULL END""")
    conn.execute("""UPDATE ae_tables SET threshold_flag=CASE
      WHEN event_type<>'other' THEN 'not_applicable'
      WHEN frequency_threshold IS NULL THEN 'missing_in_source'
      WHEN frequency_threshold<0 OR frequency_threshold>5 THEN 'outside_current_0_5_rule'
      ELSE 'within_current_0_5_rule' END""")
    conn.execute("""UPDATE ae_terms SET source_term_flag=CASE
      WHEN event_name_original IS NULL THEN 'missing_name_in_source' ELSE NULL END""")
    foreign_key_failures = len(conn.execute("PRAGMA foreign_key_check").fetchall())
    integrity_result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    checks = [
        ("sqlite_integrity_check", "error", 0 if integrity_result == "ok" else 1,
         f"SQLite PRAGMA integrity_check result: {integrity_result}"),
        ("foreign_key_violations", "error", foreign_key_failures,
         "Rows returned by SQLite PRAGMA foreign_key_check"),
        ("source_parse_errors", "error", "SELECT COUNT(*) FROM source_files WHERE status='error'",
         "XML files that could not be parsed or inserted"),
        ("missing_source_content_hashes", "error",
         "SELECT COUNT(*) FROM source_files WHERE content_sha256 IS NULL OR length(content_sha256)<>64",
         "Every source XML must retain the SHA-256 calculated during the read-only audit"),
        ("source_file_count_mismatch", "error", """SELECT CASE WHEN
          (SELECT COUNT(*) FROM source_files)=CAST((SELECT value FROM build_metadata
          WHERE key='source_xml_files') AS INTEGER) THEN 0 ELSE 1 END""",
         "Extracted source-file inventory must equal the audited snapshot inventory"),
        ("study_inclusion_count_mismatch", "error", """SELECT ABS(
          (SELECT COUNT(*) FROM studies)-
          (SELECT COUNT(*) FROM source_files WHERE has_reported_events=1))""",
         "One study row is required for each source file containing reported adverse events"),
        ("missing_required_identifiers", "error", """SELECT
          (SELECT COUNT(*) FROM studies WHERE nct_id IS NULL OR nct_id='')+
          (SELECT COUNT(*) FROM results_arms WHERE nct_id IS NULL OR group_id IS NULL OR group_id='')+
          (SELECT COUNT(*) FROM ae_terms WHERE nct_id IS NULL OR event_type IS NULL)+
          (SELECT COUNT(*) FROM ae_counts WHERE nct_id IS NULL OR event_type IS NULL)""",
         "Required study, results-arm, and adverse-event identifiers must be present"),
        ("duplicate_condition_keys", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id,condition_index FROM conditions GROUP BY 1,2 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in conditions"),
        ("duplicate_protocol_arm_keys", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id,arm_index FROM protocol_arms GROUP BY 1,2 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in protocol arms"),
        ("duplicate_protocol_intervention_keys", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id,intervention_index FROM protocol_interventions GROUP BY 1,2 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in protocol interventions"),
        ("duplicate_results_arm_keys", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id,group_id FROM results_arms GROUP BY 1,2 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in results arms"),
        ("duplicate_ae_table_keys", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id,event_type FROM ae_tables GROUP BY 1,2 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in adverse-event tables"),
        ("duplicate_ae_term_keys", "error", """SELECT COUNT(*) FROM (
          SELECT ae_table_id,category_index,event_index FROM ae_terms GROUP BY 1,2,3 HAVING COUNT(*)>1)""",
         "Duplicate natural keys in adverse-event terms"),
        ("ae_term_count_group_inconsistency", "source_anomaly", """SELECT COUNT(*) FROM (
          SELECT t.ae_term_id,COUNT(c.group_id) AS observed,
          (SELECT COUNT(*) FROM results_arms r WHERE r.nct_id=t.nct_id) AS expected
          FROM ae_terms t LEFT JOIN ae_counts c ON c.ae_term_id=t.ae_term_id
          GROUP BY t.ae_term_id HAVING observed<>expected)""",
         "Event terms whose count rows do not cover every reported-events group"),
        ("ae_count_study_mismatch", "error", """SELECT COUNT(*) FROM ae_counts c
          JOIN ae_terms t ON t.ae_term_id=c.ae_term_id
          LEFT JOIN results_arms r ON r.result_arm_id=c.result_arm_id
          WHERE c.nct_id<>t.nct_id OR c.event_type<>t.event_type
          OR r.nct_id IS NULL OR c.nct_id<>r.nct_id OR c.group_id<>r.group_id""",
         "AE count study/event/group identifiers must agree with parent term and results arm"),
        ("affected_exceeds_at_risk", "source_anomaly", """SELECT COUNT(*) FROM ae_counts
          WHERE subjects_affected IS NOT NULL AND subjects_at_risk IS NOT NULL
          AND subjects_affected > subjects_at_risk""", "Values are preserved exactly; flagged source records report affected participants above participants at risk"),
        ("negative_counts", "error", """SELECT COUNT(*) FROM ae_counts WHERE
          COALESCE(subjects_affected,0)<0 OR COALESCE(subjects_at_risk,0)<0 OR COALESCE(number_of_events,0)<0""",
         "AE counts must be non-negative"),
        ("orphan_ae_group", "error", "SELECT COUNT(*) FROM ae_counts WHERE result_arm_id IS NULL",
         "Every AE count group_id should resolve to a reported-events group"),
        ("missing_event_name", "source_anomaly", "SELECT COUNT(*) FROM ae_terms WHERE event_name_original IS NULL",
         "Submitted source events with no term name"),
        ("invalid_oae_threshold", "source_anomaly", """SELECT COUNT(*) FROM ae_tables WHERE event_type='other'
          AND frequency_threshold IS NOT NULL AND (frequency_threshold < 0 OR frequency_threshold > 5)""",
         "Historical source records contain OAE thresholds above the current 0-5 percent rule; values are preserved"),
        ("missing_oae_threshold", "source_anomaly", """SELECT COUNT(*) FROM ae_tables WHERE event_type='other'
          AND frequency_threshold IS NULL""", "OAE tables with no reported frequency threshold"),
        ("duplicate_nct_source", "error", """SELECT COUNT(*) FROM (
          SELECT nct_id FROM source_files WHERE nct_id IS NOT NULL GROUP BY nct_id HAVING COUNT(*)>1)""",
         "A study should occur once in the frozen snapshot"),
        ("missing_condition_mapping_status", "error",
         "SELECT COUNT(*) FROM conditions WHERE mapping_status IS NULL",
         "Every raw condition must retain a deterministic mapping status"),
        ("ambiguous_condition_terms", "info",
         "SELECT COUNT(*) FROM conditions WHERE mapping_status='ambiguous'",
         "Condition terms with multiple exact MeSH candidates retained for review"),
        ("missing_ae_mapping_status", "error",
         "SELECT COUNT(*) FROM ae_terms WHERE mapping_status IS NULL",
         "Every submitted AE term must retain a deterministic mapping status"),
        ("ambiguous_ae_terms", "info",
         "SELECT COUNT(*) FROM ae_terms WHERE mapping_status='ambiguous'",
         "AE terms with multiple exact MedDRA candidates retained for review"),
        ("unmapped_ae_terms", "info", "SELECT COUNT(*) FROM ae_terms WHERE mapping_status='unmapped'",
         "AE terms deliberately retained without a forced MedDRA mapping"),
        ("missing_arm_link_rows", "error", """SELECT COUNT(*) FROM results_arms r
          LEFT JOIN arm_links a ON a.result_arm_id=r.result_arm_id
          WHERE a.result_arm_id IS NULL""",
         "Every results arm must have exactly one deterministic linkage-status row"),
        ("invalid_linked_arm_rows", "error", """SELECT COUNT(*) FROM arm_links
          WHERE (link_status='linked' AND protocol_arm_id IS NULL)
          OR (link_status NOT IN ('linked','review_required') AND protocol_arm_id IS NOT NULL)""",
         "Accepted links require a protocol arm; unresolved statuses must not assert one"),
        ("arm_link_conflicts", "warning", "SELECT COUNT(*) FROM arm_links WHERE link_status='conflict'",
         "Exact-label collisions retained as conflicts requiring review"),
        ("unlinked_results_arms", "info", "SELECT COUNT(*) FROM arm_links WHERE link_status='unlinked'",
         "Results arms without deterministic protocol-arm linkage"),
        ("fuzzy_arm_candidates", "warning", "SELECT COUNT(*) FROM arm_links WHERE link_status='review_required'",
         "Fuzzy arm-link candidates requiring human review before acceptance"),
    ]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rxnorm_cache'").fetchone():
        checks.extend([
            ("rxnorm_query_errors", "error", "SELECT COUNT(*) FROM rxnorm_cache WHERE mapping_status='error'",
             "RxNorm API queries that did not complete"),
            ("rxnorm_not_attempted_eligible", "error", """SELECT COUNT(*) FROM protocol_interventions
              WHERE lower(COALESCE(intervention_type,'')) IN ('drug','biological')
              AND COALESCE(rxnorm_mapping_status,'not_attempted')='not_attempted'""",
             "Drug/biological intervention names lacking a completed RxNorm status"),
            ("rxnorm_ambiguous_names", "info",
             "SELECT COUNT(*) FROM rxnorm_cache WHERE mapping_status='ambiguous'",
             "Unique names with multiple RxNorm candidates retained as ambiguous"),
            ("rxnorm_unmapped_names", "info", "SELECT COUNT(*) FROM rxnorm_cache WHERE mapping_status='unmapped'",
             "Unique drug/biological names retained without a forced RxNorm mapping"),
        ])
    results = []
    conn.execute("DELETE FROM qc_results")
    for name, severity, query_or_value, details in checks:
        failed = (
            int(conn.execute(query_or_value).fetchone()[0])
            if isinstance(query_or_value, str)
            else int(query_or_value)
        )
        conn.execute("INSERT INTO qc_results VALUES (?,?,?,?,?)", (name, severity, failed, details, now))
        results.append({"check_name": name, "severity": severity, "failed_count": failed, "details": details})
    conn.commit()
    return results


def proportional_targets(group_sizes: dict[str, int], total: int, minimum: int = 5) -> dict[str, int]:
    if not group_sizes:
        return {}
    available = sum(group_sizes.values())
    total = min(total, available)
    targets = {key: min(size, minimum) for key, size in group_sizes.items()}
    assigned = sum(targets.values())
    if assigned >= total:
        targets = {key: 0 for key in group_sizes}
        for key in sorted(group_sizes, key=lambda x: (-group_sizes[x], x))[:total]:
            targets[key] = 1
        return targets
    remaining = total - assigned
    capacity = {key: group_sizes[key] - targets[key] for key in group_sizes}
    capacity_total = sum(capacity.values()) or 1
    fractions = []
    for key, cap in capacity.items():
        raw = remaining * cap / capacity_total
        add = min(cap, int(math.floor(raw)))
        targets[key] += add
        fractions.append((raw - add, key))
    while sum(targets.values()) < total:
        progressed = False
        for _, key in sorted(fractions, reverse=True):
            if targets[key] < group_sizes[key]:
                targets[key] += 1
                progressed = True
                if sum(targets.values()) >= total:
                    break
        if not progressed:
            break
    return targets


def select_by_stratum(rows: list[tuple], stratum_index: int, id_index: int, total: int, seed: str) -> list[tuple]:
    groups: dict[str, list[tuple]] = defaultdict(list)
    for row in rows:
        groups[str(row[stratum_index])].append(row)
    targets = proportional_targets({key: len(value) for key, value in groups.items()}, total)
    selected = []
    for key, values in groups.items():
        values.sort(key=lambda row: stable_int(seed, key, row[id_index]))
        selected.extend(values[:targets[key]])
    selected.sort(key=lambda row: stable_int(seed, "final", row[id_index]))
    return selected


def build_samples(conn, seed: str) -> dict:
    conn.execute("DELETE FROM validation_extraction_sample")
    conn.execute("DELETE FROM validation_ae_mapping_sample")
    conn.execute("DELETE FROM validation_condition_sample")
    conn.execute("DELETE FROM validation_arm_sample")

    extraction_rows = conn.execute("""SELECT s.nct_id,s.source_file,
      (CASE WHEN EXISTS(SELECT 1 FROM ae_tables t WHERE t.nct_id=s.nct_id AND t.event_type='serious')
            THEN 'S' ELSE '' END) ||
      (CASE WHEN EXISTS(SELECT 1 FROM ae_tables t WHERE t.nct_id=s.nct_id AND t.event_type='other')
            THEN 'O' ELSE '' END) || '|' ||
      (CASE WHEN (SELECT COUNT(*) FROM results_arms r WHERE r.nct_id=s.nct_id)=1 THEN '1arm'
            WHEN (SELECT COUNT(*) FROM results_arms r WHERE r.nct_id=s.nct_id)=2 THEN '2arm'
            ELSE 'multiarm' END) || '|' ||
      COALESCE((SELECT CASE WHEN frequency_threshold=0 THEN 'thr0'
                    WHEN frequency_threshold BETWEEN 0.000001 AND 1 THEN 'thr_le1'
                    WHEN frequency_threshold>1 THEN 'thr_gt1' ELSE 'thr_missing' END
                FROM ae_tables t WHERE t.nct_id=s.nct_id AND event_type='other'), 'no_oae') AS stratum
      FROM studies s""").fetchall()
    selected = select_by_stratum(extraction_rows, 2, 0, 500, seed + "|extraction")
    conn.executemany("""INSERT INTO validation_extraction_sample
      (nct_id,source_file,stratum,sample_order,review_status) VALUES (?,?,?,?,?)""",
      [(row[0], row[1], row[2], idx + 1, "pending") for idx, row in enumerate(selected)])

    ae_rows = conn.execute("""SELECT MIN(t.ae_term_id),MIN(t.nct_id),t.event_type,
      MIN(t.organ_system_original),t.event_name_original,
      MIN(COALESCE(t.event_vocab,a.default_vocab)),t.mapping_method,t.mapping_status,
      t.meddra_pt_code,t.meddra_pt_name,
      COALESCE(t.mapping_method,'missing') || '|' || t.event_type AS stratum
      FROM ae_terms t JOIN ae_tables a ON t.ae_table_id=a.ae_table_id
      GROUP BY t.event_type,t.event_name_original,t.mapping_method,t.mapping_status,
               t.meddra_pt_code,t.meddra_pt_name""").fetchall()
    selected = select_by_stratum(ae_rows, 10, 0, 1000, seed + "|ae")
    conn.executemany("""INSERT INTO validation_ae_mapping_sample
      (ae_term_id,nct_id,event_type,organ_system_original,event_name_original,source_vocab,
       mapping_method,mapping_status,meddra_pt_code,meddra_pt_name,sample_order,review_status)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
      [row[:10] + (idx + 1, "pending") for idx, row in enumerate(selected)])

    condition_rows = conn.execute("""SELECT MIN(condition_id),MIN(nct_id),condition_original,
      mesh_descriptor_name,mapping_method,mapping_status,COALESCE(mapping_method,'missing') AS stratum
      FROM conditions GROUP BY condition_original,mesh_descriptor_name,mapping_method,mapping_status""").fetchall()
    selected = select_by_stratum(condition_rows, 6, 0, 500, seed + "|condition")
    conn.executemany("""INSERT INTO validation_condition_sample
      (condition_id,nct_id,condition_original,mesh_descriptor_name,mapping_method,mapping_status,
       sample_order,review_status) VALUES (?,?,?,?,?,?,?,?)""",
      [row[:6] + (idx + 1, "pending") for idx, row in enumerate(selected)])

    arm_rows = conn.execute("""SELECT r.result_arm_id,r.nct_id,r.group_id,r.group_title,p.arm_label,
      p.arm_type,a.link_method,a.link_status,a.similarity,
      COALESCE(a.link_method,'missing') || '|' || COALESCE(a.link_status,'missing') AS stratum
      FROM results_arms r LEFT JOIN arm_links a ON r.result_arm_id=a.result_arm_id
      LEFT JOIN protocol_arms p ON a.protocol_arm_id=p.protocol_arm_id""").fetchall()
    selected = select_by_stratum(arm_rows, 9, 0, 600, seed + "|arm")
    conn.executemany("""INSERT INTO validation_arm_sample
      (result_arm_id,nct_id,group_id,result_group_title,protocol_arm_label,source_arm_role,
       link_method,link_status,similarity,sample_order,review_status)
      VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
      [row[:9] + (idx + 1, "pending") for idx, row in enumerate(selected)])
    conn.commit()
    return {
        "extraction": conn.execute("SELECT COUNT(*) FROM validation_extraction_sample").fetchone()[0],
        "ae_mapping": conn.execute("SELECT COUNT(*) FROM validation_ae_mapping_sample").fetchone()[0],
        "condition": conn.execute("SELECT COUNT(*) FROM validation_condition_sample").fetchone()[0],
        "arm": conn.execute("SELECT COUNT(*) FROM validation_arm_sample").fetchone()[0],
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else [])
        if rows:
            writer.writeheader()
            writer.writerows(rows)


def export_small_table(conn, table: str, path: Path) -> None:
    cur = conn.execute(f"SELECT * FROM {table}")
    names = [item[0] for item in cur.description]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(names)
        writer.writerows(cur)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config["_project_root"])
    conn = connect_db(config["database"])
    conn.executescript(VALIDATION_SCHEMA)
    qc = run_qc(conn)
    samples = build_samples(conn, config["validation_seed"])
    write_csv(root / "logs" / "qc_results.csv", qc)
    for table in ("validation_extraction_sample", "validation_ae_mapping_sample",
                  "validation_condition_sample", "validation_arm_sample"):
        export_small_table(conn, table, root / "validation" / f"{table}.csv")
    summary = {"qc": qc, "samples": samples}
    (root / "logs" / "quality_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
