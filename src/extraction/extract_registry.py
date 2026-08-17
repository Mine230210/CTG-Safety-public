from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

from src.common import clean_text, connect_db, load_config, safe_float, safe_int


SCHEMA = """
CREATE TABLE IF NOT EXISTS build_metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_files (
  source_file TEXT PRIMARY KEY,
  nct_id TEXT,
  file_size INTEGER,
  modified_ns INTEGER,
  content_sha256 TEXT,
  status TEXT NOT NULL,
  has_reported_events INTEGER NOT NULL DEFAULT 0,
  error_type TEXT,
  error_message TEXT,
  processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS studies (
  nct_id TEXT PRIMARY KEY,
  source_file TEXT NOT NULL,
  brief_title TEXT,
  official_title TEXT,
  study_type TEXT,
  phase TEXT,
  overall_status TEXT,
  why_stopped TEXT,
  enrollment INTEGER,
  enrollment_type TEXT,
  number_of_arms INTEGER,
  has_dmc TEXT,
  allocation TEXT,
  intervention_model TEXT,
  primary_purpose TEXT,
  masking TEXT,
  observational_model TEXT,
  time_perspective TEXT,
  sex TEXT,
  minimum_age TEXT,
  maximum_age TEXT,
  healthy_volunteers TEXT,
  eligibility_criteria TEXT,
  start_date TEXT,
  primary_completion_date TEXT,
  completion_date TEXT,
  study_first_posted TEXT,
  results_first_posted TEXT,
  last_update_posted TEXT,
  lead_sponsor_agency TEXT,
  lead_sponsor_class TEXT,
  responsible_party_type TEXT,
  is_fda_regulated_drug TEXT,
  is_fda_regulated_device TEXT,
  ae_time_frame TEXT,
  ae_description TEXT
);
CREATE TABLE IF NOT EXISTS conditions (
  condition_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  condition_index INTEGER NOT NULL,
  condition_original TEXT,
  condition_norm TEXT,
  mesh_descriptor_id TEXT,
  mesh_descriptor_name TEXT,
  mapping_method TEXT,
  mapping_status TEXT,
  review_status TEXT,
  UNIQUE(nct_id, condition_index)
);
CREATE TABLE IF NOT EXISTS browse_terms (
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  browse_type TEXT NOT NULL,
  term_index INTEGER NOT NULL,
  term TEXT,
  PRIMARY KEY(nct_id, browse_type, term_index)
);
CREATE TABLE IF NOT EXISTS study_countries (
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  country_index INTEGER NOT NULL,
  country TEXT,
  PRIMARY KEY(nct_id, country_index)
);
CREATE TABLE IF NOT EXISTS protocol_arms (
  protocol_arm_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  arm_index INTEGER NOT NULL,
  arm_label TEXT,
  arm_type TEXT,
  arm_description TEXT,
  UNIQUE(nct_id, arm_index)
);
CREATE TABLE IF NOT EXISTS protocol_interventions (
  protocol_intervention_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  intervention_index INTEGER NOT NULL,
  intervention_type TEXT,
  intervention_name TEXT,
  intervention_description TEXT,
  other_names_json TEXT,
  rxnorm_source_rxcui TEXT,
  rxnorm_source_name TEXT,
  rxnorm_ingredient_json TEXT,
  rxnorm_mapping_method TEXT,
  rxnorm_mapping_status TEXT,
  UNIQUE(nct_id, intervention_index)
);
CREATE TABLE IF NOT EXISTS intervention_arm_labels (
  protocol_intervention_id INTEGER NOT NULL REFERENCES protocol_interventions(protocol_intervention_id),
  arm_label_index INTEGER NOT NULL,
  arm_label TEXT,
  PRIMARY KEY(protocol_intervention_id, arm_label_index)
);
CREATE TABLE IF NOT EXISTS results_arms (
  result_arm_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  group_id TEXT NOT NULL,
  group_title TEXT,
  group_description TEXT,
  UNIQUE(nct_id, group_id)
);
CREATE TABLE IF NOT EXISTS ae_tables (
  ae_table_id INTEGER PRIMARY KEY,
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  event_type TEXT NOT NULL,
  frequency_threshold REAL,
  default_vocab TEXT,
  default_assessment TEXT,
  UNIQUE(nct_id, event_type)
);
CREATE TABLE IF NOT EXISTS ae_terms (
  ae_term_id INTEGER PRIMARY KEY,
  ae_table_id INTEGER NOT NULL REFERENCES ae_tables(ae_table_id),
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  event_type TEXT NOT NULL,
  category_index INTEGER NOT NULL,
  event_index INTEGER NOT NULL,
  organ_system_original TEXT,
  event_name_original TEXT,
  event_description TEXT,
  event_vocab TEXT,
  event_assessment TEXT,
  meddra_version TEXT,
  meddra_pt_code TEXT,
  meddra_pt_name TEXT,
  meddra_primary_soc_code TEXT,
  meddra_primary_soc_name TEXT,
  meddra_matched_llt_code TEXT,
  mapping_method TEXT,
  mapping_status TEXT,
  review_status TEXT,
  UNIQUE(ae_table_id, category_index, event_index)
);
CREATE TABLE IF NOT EXISTS ae_counts (
  ae_term_id INTEGER NOT NULL REFERENCES ae_terms(ae_term_id),
  result_arm_id INTEGER REFERENCES results_arms(result_arm_id),
  nct_id TEXT NOT NULL REFERENCES studies(nct_id),
  event_type TEXT NOT NULL,
  group_id TEXT,
  subjects_affected INTEGER,
  subjects_at_risk INTEGER,
  number_of_events INTEGER,
  PRIMARY KEY(ae_term_id, group_id)
);
"""

FINAL_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_conditions_norm ON conditions(condition_norm);
CREATE INDEX IF NOT EXISTS idx_protocol_arms_nct ON protocol_arms(nct_id);
CREATE INDEX IF NOT EXISTS idx_interventions_nct ON protocol_interventions(nct_id);
CREATE INDEX IF NOT EXISTS idx_results_arms_nct ON results_arms(nct_id);
CREATE INDEX IF NOT EXISTS idx_ae_terms_name ON ae_terms(event_name_original);
CREATE INDEX IF NOT EXISTS idx_ae_terms_nct ON ae_terms(nct_id);
CREATE INDEX IF NOT EXISTS idx_ae_counts_nct ON ae_counts(nct_id);
"""

NON_UNIQUE_INDEXES = (
    "idx_conditions_norm",
    "idx_protocol_arms_nct",
    "idx_interventions_nct",
    "idx_results_arms_nct",
    "idx_ae_terms_name",
    "idx_ae_terms_nct",
    "idx_ae_counts_nct",
)


def text(node: ET.Element | None, path: str) -> str | None:
    if node is None:
        return None
    child = node.find(path)
    return clean_text(child.text) if child is not None else None


def texts(node: ET.Element, path: str) -> list[str]:
    return [value for item in node.findall(path) if (value := clean_text(item.text))]


def direct_study(root: ET.Element, source_file: str, reported: ET.Element) -> tuple:
    return (
        text(root, "./id_info/nct_id"), source_file, text(root, "./brief_title"),
        text(root, "./official_title"), text(root, "./study_type"), text(root, "./phase"),
        text(root, "./overall_status"), text(root, "./why_stopped"),
        safe_int(text(root, "./enrollment")),
        root.find("./enrollment").get("type") if root.find("./enrollment") is not None else None,
        safe_int(text(root, "./number_of_arms")), text(root, "./oversight_info/has_dmc"),
        text(root, "./study_design_info/allocation"), text(root, "./study_design_info/intervention_model"),
        text(root, "./study_design_info/primary_purpose"), text(root, "./study_design_info/masking"),
        text(root, "./study_design_info/observational_model"), text(root, "./study_design_info/time_perspective"),
        text(root, "./eligibility/gender"), text(root, "./eligibility/minimum_age"),
        text(root, "./eligibility/maximum_age"), text(root, "./eligibility/healthy_volunteers"),
        text(root, "./eligibility/criteria/textblock"), text(root, "./start_date"),
        text(root, "./primary_completion_date"), text(root, "./completion_date"),
        text(root, "./study_first_posted"), text(root, "./results_first_posted"),
        text(root, "./last_update_posted"), text(root, "./sponsors/lead_sponsor/agency"),
        text(root, "./sponsors/lead_sponsor/agency_class"), text(root, "./responsible_party/responsible_party_type"),
        text(root, "./oversight_info/is_fda_regulated_drug"), text(root, "./oversight_info/is_fda_regulated_device"),
        text(reported, "./time_frame"), text(reported, "./desc"),
    )


STUDY_INSERT = """INSERT INTO studies VALUES (
?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
)"""


def parse_and_insert(conn: sqlite3.Connection, xml_path: Path, source_root: Path) -> tuple[str | None, bool]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    nct_id = text(root, "./id_info/nct_id")
    reported = root.find("./clinical_results/reported_events")
    if not nct_id or reported is None:
        return nct_id, False

    serious = reported.find("./serious_events")
    other = reported.find("./other_events")
    if serious is None and other is None:
        return nct_id, False

    source_file = str(xml_path.relative_to(source_root)).replace("\\", "/")
    conn.execute(STUDY_INSERT, direct_study(root, source_file, reported))

    condition_rows = []
    for idx, value in enumerate(texts(root, "./condition")):
        condition_rows.append((nct_id, idx, value, None, None, None, None, "not_attempted", None))
    conn.executemany("""INSERT INTO conditions
      (nct_id,condition_index,condition_original,condition_norm,mesh_descriptor_id,
       mesh_descriptor_name,mapping_method,mapping_status,review_status)
      VALUES (?,?,?,?,?,?,?,?,?)""", condition_rows)

    for browse_type, path in (("condition_mesh", "./condition_browse/mesh_term"),
                              ("intervention_mesh", "./intervention_browse/mesh_term")):
        conn.executemany("INSERT INTO browse_terms VALUES (?,?,?,?)",
                         [(nct_id, browse_type, idx, value) for idx, value in enumerate(texts(root, path))])

    countries = texts(root, "./location_countries/country")
    conn.executemany("INSERT INTO study_countries VALUES (?,?,?)",
                     [(nct_id, idx, value) for idx, value in enumerate(countries)])

    for arm_idx, arm in enumerate(root.findall("./arm_group")):
        conn.execute("""INSERT INTO protocol_arms
          (nct_id,arm_index,arm_label,arm_type,arm_description) VALUES (?,?,?,?,?)""",
          (nct_id, arm_idx, text(arm, "./arm_group_label"), text(arm, "./arm_group_type"), text(arm, "./description")))

    for intervention_idx, intervention in enumerate(root.findall("./intervention")):
        other_names = texts(intervention, "./other_name")
        cur = conn.execute("""INSERT INTO protocol_interventions
          (nct_id,intervention_index,intervention_type,intervention_name,intervention_description,
           other_names_json,rxnorm_mapping_status)
          VALUES (?,?,?,?,?,?,?)""",
          (nct_id, intervention_idx, text(intervention, "./intervention_type"),
           text(intervention, "./intervention_name"), text(intervention, "./description"),
           json.dumps(other_names, ensure_ascii=False), "not_attempted"))
        intervention_id = cur.lastrowid
        labels = texts(intervention, "./arm_group_label")
        conn.executemany("INSERT INTO intervention_arm_labels VALUES (?,?,?)",
                         [(intervention_id, idx, label) for idx, label in enumerate(labels)])

    result_arm_ids: dict[str, int] = {}
    group_list = reported.find("./group_list")
    if group_list is not None:
        for group in group_list.findall("./group"):
            group_id = group.get("group_id")
            if not group_id:
                continue
            cur = conn.execute("""INSERT INTO results_arms
              (nct_id,group_id,group_title,group_description) VALUES (?,?,?,?)""",
              (nct_id, group_id, text(group, "./title"), text(group, "./description")))
            result_arm_ids[group_id] = cur.lastrowid

    for event_type, event_node in (("serious", serious), ("other", other)):
        if event_node is None:
            continue
        threshold = safe_float(text(event_node, "./frequency_threshold")) if event_type == "other" else None
        cur = conn.execute("""INSERT INTO ae_tables
          (nct_id,event_type,frequency_threshold,default_vocab,default_assessment)
          VALUES (?,?,?,?,?)""",
          (nct_id, event_type, threshold, text(event_node, "./default_vocab"),
           text(event_node, "./default_assessment")))
        table_id = cur.lastrowid
        category_list = event_node.find("./category_list")
        if category_list is None:
            continue
        for category_idx, category in enumerate(category_list.findall("./category")):
            organ_system = text(category, "./title")
            event_list = category.find("./event_list")
            if event_list is None:
                continue
            for event_idx, event in enumerate(event_list.findall("./event")):
                cur = conn.execute("""INSERT INTO ae_terms
                  (ae_table_id,nct_id,event_type,category_index,event_index,organ_system_original,
                   event_name_original,event_description,event_vocab,event_assessment,mapping_status)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                  (table_id, nct_id, event_type, category_idx, event_idx, organ_system,
                   text(event, "./sub_title"), text(event, "./description"), text(event, "./vocab"),
                   text(event, "./assessment"), "not_attempted"))
                term_id = cur.lastrowid
                count_rows = []
                for counts in event.findall("./counts"):
                    group_id = counts.get("group_id")
                    count_rows.append(
                        (term_id, result_arm_ids.get(group_id), nct_id, event_type, group_id,
                         safe_int(counts.get("subjects_affected")),
                         safe_int(counts.get("subjects_at_risk")),
                         safe_int(counts.get("events")))
                    )
                conn.executemany("""INSERT INTO ae_counts
                  (ae_term_id,result_arm_id,nct_id,event_type,group_id,subjects_affected,
                   subjects_at_risk,number_of_events) VALUES (?,?,?,?,?,?,?,?)""", count_rows)
    return nct_id, True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    config = load_config(args.config)
    source_root = Path(config["source_root"])
    audit_summary_path = Path(config["source_audit_summary"])
    if not audit_summary_path.is_absolute():
        audit_summary_path = Path(config["_project_root"]) / audit_summary_path
    if not audit_summary_path.is_file():
        raise SystemExit("Source audit is required before extraction.")
    audit = json.loads(audit_summary_path.read_text(encoding="utf-8"))
    if not audit.get("audit_complete") or audit.get("parse_errors") or not audit.get("expected_count_match"):
        raise SystemExit("Source audit did not pass; extraction refused.")
    db_path = Path(config["database"])
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if args.rebuild and db_path.exists():
        raise SystemExit("Refusing to overwrite an existing database. Move it aside explicitly first.")
    conn = connect_db(str(db_path))
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executescript(SCHEMA)
    for index_name in NON_UNIQUE_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {index_name}")
    metadata = {
        "release_id": config["release_id"],
        "source_snapshot_date": config["source_snapshot_date"],
        "source_root": str(source_root),
        "source_archive": config.get("source_archive") or "not_available",
        "source_inventory_sha256": audit["inventory_sha256"],
        "source_xml_files": str(audit["discovered_xml_files"]),
        "source_xml_bytes": str(audit["xml_bytes"]),
        "source_audit_summary": str(audit_summary_path),
        "python_version": sys.version,
        "extractor_version": "0.2.0-20240324",
    }
    conn.executemany("INSERT OR REPLACE INTO build_metadata VALUES (?,?)", metadata.items())
    conn.commit()

    processed = {row[0] for row in conn.execute("SELECT source_file FROM source_files")}
    paths = source_root.glob("NCT*xxxx/*.xml")
    started = time.time()
    seen = parsed = included = errors = 0
    batch_size = int(config.get("batch_size", 250))
    for xml_path in paths:
        relative = str(xml_path.relative_to(source_root)).replace("\\", "/")
        if relative in processed:
            continue
        if args.limit is not None and seen >= args.limit:
            break
        seen += 1
        stat = xml_path.stat()
        try:
            conn.execute("SAVEPOINT one_file")
            nct_id, has_ae = parse_and_insert(conn, xml_path, source_root)
            parsed += 1
            included += int(has_ae)
            conn.execute("""INSERT INTO source_files
              (source_file,nct_id,file_size,modified_ns,status,has_reported_events)
              VALUES (?,?,?,?,?,?)""",
              (relative, nct_id, stat.st_size, stat.st_mtime_ns, "parsed", int(has_ae)))
            conn.execute("RELEASE SAVEPOINT one_file")
        except Exception as exc:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT one_file")
                conn.execute("RELEASE SAVEPOINT one_file")
            except sqlite3.Error:
                conn.rollback()
            errors += 1
            try:
                root = ET.parse(xml_path).getroot()
                nct_id = text(root, "./id_info/nct_id")
            except Exception:
                nct_id = None
            conn.execute("""INSERT OR REPLACE INTO source_files
              (source_file,nct_id,file_size,modified_ns,status,has_reported_events,error_type,error_message)
              VALUES (?,?,?,?,?,?,?,?)""",
              (relative, nct_id, stat.st_size, stat.st_mtime_ns, "error", 0,
               type(exc).__name__, clean_text(str(exc))[:1000]))
            log = Path(config["_project_root"]) / "logs" / "extract_errors.log"
            with log.open("a", encoding="utf-8") as handle:
                handle.write(f"\n[{relative}] {type(exc).__name__}: {exc}\n")
                handle.write(traceback.format_exc())
        if seen % batch_size == 0:
            conn.commit()
        if seen % 10_000 == 0:
            elapsed = time.time() - started
            rate = seen / elapsed if elapsed else 0
            print(f"seen={seen:,} parsed={parsed:,} included={included:,} errors={errors:,} rate={rate:.1f}/s", flush=True)
    conn.commit()
    audit_db_path = Path(config["source_audit_database"])
    if not audit_db_path.is_absolute():
        audit_db_path = Path(config["_project_root"]) / audit_db_path
    conn.execute("ATTACH DATABASE ? AS source_audit", (str(audit_db_path),))
    conn.execute("""UPDATE source_files SET content_sha256=(
      SELECT a.content_sha256 FROM source_audit.audit_files a
      WHERE a.source_file=source_files.source_file)""")
    conn.commit()
    conn.execute("DETACH DATABASE source_audit")
    conn.executescript(FINAL_INDEXES)
    conn.commit()
    elapsed = time.time() - started
    counts = {
        "new_files_seen": seen,
        "new_files_parsed": parsed,
        "new_ae_studies": included,
        "new_errors": errors,
        "elapsed_seconds": round(elapsed, 2),
    }
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
