from __future__ import annotations

import argparse
import csv
from pathlib import Path

from src.common import connect_db, load_config


QUERIES = {
    "source_parse_errors": """SELECT source_file,nct_id,error_type,error_message
      FROM source_files WHERE status='error' ORDER BY source_file""",
    "rxnorm_errors": """SELECT query_key,query_name,error_message,queried_at
      FROM rxnorm_cache WHERE mapping_status='error' ORDER BY query_key""",
    "affected_exceeds_at_risk": """SELECT s.source_file,t.nct_id,t.event_type,t.organ_system_original,
      t.event_name_original,c.group_id,c.subjects_affected,c.subjects_at_risk,c.number_of_events
      FROM ae_counts c JOIN ae_terms t ON c.ae_term_id=t.ae_term_id
      JOIN studies s ON t.nct_id=s.nct_id
      WHERE c.subjects_affected IS NOT NULL AND c.subjects_at_risk IS NOT NULL
      AND c.subjects_affected>c.subjects_at_risk ORDER BY t.nct_id,t.ae_term_id,c.group_id""",
    "invalid_oae_threshold": """SELECT s.source_file,a.nct_id,a.frequency_threshold,a.default_vocab,
      a.default_assessment FROM ae_tables a JOIN studies s ON a.nct_id=s.nct_id
      WHERE a.event_type='other' AND a.frequency_threshold IS NOT NULL
      AND (a.frequency_threshold<0 OR a.frequency_threshold>5) ORDER BY a.nct_id""",
    "missing_event_name": """SELECT s.source_file,t.nct_id,t.event_type,t.organ_system_original,
      t.event_description,t.event_vocab,t.event_assessment FROM ae_terms t
      JOIN studies s ON t.nct_id=s.nct_id WHERE t.event_name_original IS NULL ORDER BY t.nct_id""",
    "missing_oae_threshold": """SELECT s.source_file,a.nct_id,a.default_vocab,a.default_assessment
      FROM ae_tables a JOIN studies s ON a.nct_id=s.nct_id
      WHERE a.event_type='other' AND a.frequency_threshold IS NULL ORDER BY a.nct_id""",
    "ae_term_count_group_inconsistency": """SELECT s.source_file,t.nct_id,t.ae_term_id,
      t.event_type,t.event_name_original,COUNT(c.group_id) AS observed_groups,
      (SELECT COUNT(*) FROM results_arms r WHERE r.nct_id=t.nct_id) AS expected_groups
      FROM ae_terms t JOIN studies s ON s.nct_id=t.nct_id
      LEFT JOIN ae_counts c ON c.ae_term_id=t.ae_term_id
      GROUP BY t.ae_term_id HAVING observed_groups<>expected_groups
      ORDER BY t.nct_id,t.ae_term_id""",
    "arm_link_conflicts": """SELECT s.source_file,r.nct_id,r.group_id,r.group_title,
      a.link_method,a.link_status,a.candidate_protocol_arm_ids_json,a.candidate_count
      FROM arm_links a JOIN results_arms r ON r.result_arm_id=a.result_arm_id
      JOIN studies s ON s.nct_id=r.nct_id
      WHERE a.link_status='conflict' ORDER BY r.nct_id,r.group_id""",
    "ambiguous_condition_terms": """SELECT s.source_file,c.nct_id,c.condition_original,
      c.mapping_method,c.mapping_candidates_json FROM conditions c
      JOIN studies s ON s.nct_id=c.nct_id WHERE c.mapping_status='ambiguous'
      ORDER BY c.nct_id,c.condition_index""",
    "ambiguous_ae_terms": """SELECT s.source_file,t.nct_id,t.event_type,
      t.organ_system_original,t.event_name_original,t.mapping_method,t.mapping_candidates_json
      FROM ae_terms t JOIN studies s ON s.nct_id=t.nct_id
      WHERE t.mapping_status='ambiguous' ORDER BY t.nct_id,t.ae_term_id""",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config["_project_root"])
    out = root / "logs" / "qc_anomalies"
    out.mkdir(parents=True, exist_ok=True)
    conn = connect_db(config["database"])
    for name, sql in QUERIES.items():
        cur = conn.execute(sql)
        headers = [item[0] for item in cur.description]
        data = cur.fetchall()
        with (out / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(data)
        print(f"\n## {name}: {len(data)}")
        print(headers)
        for row in data[:30]:
            print(row)
    conn.close()


if __name__ == "__main__":
    main()
