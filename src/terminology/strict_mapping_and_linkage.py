from __future__ import annotations

import argparse
import csv
import difflib
import json
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

from src.common import connect_db, load_config, norm_key


DERIVED_SCHEMA = """
CREATE TABLE IF NOT EXISTS arm_links (
  result_arm_id INTEGER PRIMARY KEY REFERENCES results_arms(result_arm_id),
  protocol_arm_id INTEGER REFERENCES protocol_arms(protocol_arm_id),
  link_method TEXT,
  link_status TEXT,
  similarity REAL,
  second_similarity REAL,
  review_status TEXT
);
CREATE TABLE IF NOT EXISTS arm_interventions (
  result_arm_id INTEGER NOT NULL REFERENCES results_arms(result_arm_id),
  protocol_intervention_id INTEGER NOT NULL REFERENCES protocol_interventions(protocol_intervention_id),
  link_method TEXT NOT NULL,
  link_status TEXT NOT NULL,
  review_status TEXT,
  PRIMARY KEY(result_arm_id, protocol_intervention_id)
);
CREATE TABLE IF NOT EXISTS terminology_summary (
  domain TEXT NOT NULL,
  mapping_method TEXT NOT NULL,
  mapping_status TEXT NOT NULL,
  unique_items INTEGER NOT NULL,
  row_items INTEGER NOT NULL,
  PRIMARY KEY(domain, mapping_method, mapping_status)
);
CREATE INDEX IF NOT EXISTS idx_arm_links_protocol ON arm_links(protocol_arm_id);
CREATE INDEX IF NOT EXISTS idx_arm_interventions_intervention ON arm_interventions(protocol_intervention_id);
"""


def read_dollar_file(path: Path) -> list[list[str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [row for row in csv.reader(handle, delimiter="$")]


def load_meddra(root: Path) -> dict:
    pt_by_code: dict[str, tuple[str, str]] = {}
    pt_candidates: dict[str, set[str]] = defaultdict(set)
    for row in read_dollar_file(root / "pt.asc"):
        if len(row) < 4:
            continue
        code, name, soc_code = row[0], row[1], row[3]
        pt_by_code[code] = (name, soc_code)
        key = norm_key(name)
        if key:
            pt_candidates[key].add(code)
    pt_exact = {key: next(iter(codes)) for key, codes in pt_candidates.items() if len(codes) == 1}

    llt_candidates: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for row in read_dollar_file(root / "llt.asc"):
        if len(row) < 10:
            continue
        llt_code, llt_name, pt_code, currency = row[0], row[1], row[2], row[9]
        if currency.upper() != "Y":
            continue
        key = norm_key(llt_name)
        if key:
            llt_candidates[key].add((llt_code, pt_code))
    llt_exact = {key: next(iter(values)) for key, values in llt_candidates.items() if len(values) == 1}

    soc_by_code = {}
    for row in read_dollar_file(root / "soc.asc"):
        if len(row) >= 2:
            soc_by_code[row[0]] = row[1]
    return {
        "pt_by_code": pt_by_code,
        "pt_candidates": pt_candidates,
        "pt_exact": pt_exact,
        "llt_candidates": llt_candidates,
        "llt_exact": llt_exact,
        "soc_by_code": soc_by_code,
        "pt_ambiguous_keys": len(pt_candidates) - len(pt_exact),
        "llt_ambiguous_keys": len(llt_candidates) - len(llt_exact),
    }


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def load_mesh(path: Path) -> dict:
    descriptor_by_id: dict[str, str] = {}
    candidates: dict[str, set[str]] = defaultdict(set)
    for _event, elem in ET.iterparse(path, events=("end",)):
        if elem.tag != "DescriptorRecord":
            continue
        ui_node = elem.find("./DescriptorUI")
        name_node = elem.find("./DescriptorName/String")
        if ui_node is None or name_node is None or not ui_node.text or not name_node.text:
            elem.clear()
            continue
        ui = ui_node.text.strip()
        name = name_node.text.strip()
        descriptor_by_id[ui] = name
        for value in [name] + [n.text.strip() for n in elem.findall(".//TermList/Term/String") if n.text]:
            key = norm_key(value)
            if key:
                candidates[key].add(ui)
        elem.clear()
    exact = {key: next(iter(ids)) for key, ids in candidates.items() if len(ids) == 1}
    return {
        "descriptor_by_id": descriptor_by_id,
        "candidates": candidates,
        "exact": exact,
        "ambiguous_keys": len(candidates) - len(exact),
    }


def standardize_conditions(conn: sqlite3.Connection, mesh_path: Path, mesh_version: str) -> dict:
    ensure_column(conn, "conditions", "mesh_version", "TEXT")
    ensure_column(conn, "conditions", "mapping_candidates_json", "TEXT")
    ensure_column(conn, "browse_terms", "mesh_descriptor_id", "TEXT")
    ensure_column(conn, "browse_terms", "mesh_descriptor_name", "TEXT")
    ensure_column(conn, "browse_terms", "mapping_method", "TEXT")
    ensure_column(conn, "browse_terms", "mapping_status", "TEXT")
    ensure_column(conn, "browse_terms", "mapping_candidates_json", "TEXT")
    mesh = load_mesh(mesh_path)
    browse_by_study: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    browse_updates = []
    for nct_id, browse_type, term_index, term in conn.execute(
        "SELECT nct_id,browse_type,term_index,term FROM browse_terms"
    ):
        key = norm_key(term)
        descriptor_id = mesh["exact"].get(key)
        descriptor_name = mesh["descriptor_by_id"].get(descriptor_id)
        candidate_ids = sorted(mesh["candidates"].get(key, set()))
        candidate_json = json.dumps(
            [{"descriptor_id": item, "descriptor_name": mesh["descriptor_by_id"].get(item)}
             for item in candidate_ids],
            ensure_ascii=False,
        )
        if descriptor_id:
            method, status = f"mesh_{mesh_version}_exact_label_or_entry_term", "mapped"
        elif candidate_ids:
            method, status = f"mesh_{mesh_version}_exact_ambiguous", "ambiguous"
        else:
            method, status = "not_mapped", "unmapped"
        browse_updates.append(
            (descriptor_id, descriptor_name, method, status, candidate_json, nct_id, browse_type, term_index)
        )
        if browse_type == "condition_mesh" and key and descriptor_id:
            browse_by_study[nct_id][key] = (descriptor_id, descriptor_name)
    conn.executemany("""UPDATE browse_terms SET mesh_descriptor_id=?,mesh_descriptor_name=?,
      mapping_method=?,mapping_status=?,mapping_candidates_json=?
      WHERE nct_id=? AND browse_type=? AND term_index=?""", browse_updates)
    updates = []
    for condition_id, nct_id, original in conn.execute(
        "SELECT condition_id,nct_id,condition_original FROM conditions"
    ):
        key = norm_key(original)
        descriptor_id = mesh["exact"].get(key)
        descriptor_name = mesh["descriptor_by_id"].get(descriptor_id)
        candidate_ids = sorted(mesh["candidates"].get(key, set()))
        candidate_json = json.dumps(
            [{"descriptor_id": item, "descriptor_name": mesh["descriptor_by_id"].get(item)}
             for item in candidate_ids],
            ensure_ascii=False,
        )
        if descriptor_id:
            updates.append((key, descriptor_id, descriptor_name, mesh_version,
                            f"mesh_{mesh_version}_exact_label_or_entry_term", "mapped",
                            candidate_json, condition_id))
        elif key in browse_by_study.get(nct_id, {}):
            descriptor_id, descriptor_name = browse_by_study[nct_id][key]
            updates.append((key, descriptor_id, descriptor_name, mesh_version,
                            f"ctgov_browse_exact_mesh_{mesh_version}", "mapped",
                            candidate_json, condition_id))
        elif candidate_ids:
            updates.append((key, None, None, mesh_version,
                            f"mesh_{mesh_version}_exact_ambiguous", "ambiguous",
                            candidate_json, condition_id))
        else:
            updates.append((key, None, None, mesh_version, "not_mapped", "unmapped",
                            candidate_json, condition_id))
    conn.executemany("""UPDATE conditions SET condition_norm=?,mesh_descriptor_id=?,mesh_descriptor_name=?,
      mesh_version=?,mapping_method=?,mapping_status=?,mapping_candidates_json=? WHERE condition_id=?""", updates)
    conn.commit()
    return {
        "mesh_descriptors": len(mesh["descriptor_by_id"]),
        "mesh_exact_labels_and_terms": len(mesh["exact"]),
        "mesh_ambiguous_keys": mesh["ambiguous_keys"],
    }


def standardize_ae(conn: sqlite3.Connection, meddra_root: Path, version: str) -> dict:
    ensure_column(conn, "ae_terms", "mapping_candidates_json", "TEXT")
    dictionary = load_meddra(meddra_root)
    names = [row[0] for row in conn.execute(
        "SELECT DISTINCT event_name_original FROM ae_terms WHERE event_name_original IS NOT NULL"
    )]
    metadata = {
        "total, serious adverse events",
        "total, other adverse events",
        "total serious adverse events",
        "total other adverse events",
    }
    mapped = {}
    for name in names:
        key = norm_key(name)
        if key in metadata:
            mapped[name] = (None, None, None, None, None, None, "metadata_rule", "metadata", "[]")
            continue
        pt_code = dictionary["pt_exact"].get(key)
        llt_code = None
        method = "meddra_pt_exact"
        candidate_rows = []
        pt_candidates = sorted(dictionary["pt_candidates"].get(key, set()))
        llt_candidates = sorted(dictionary["llt_candidates"].get(key, set()))
        for candidate_pt in pt_candidates:
            candidate_name, candidate_soc = dictionary["pt_by_code"][candidate_pt]
            candidate_rows.append({
                "match_level": "PT", "pt_code": candidate_pt, "pt_name": candidate_name,
                "primary_soc_code": candidate_soc,
            })
        if pt_code is None:
            llt = dictionary["llt_exact"].get(key)
            if llt:
                llt_code, pt_code = llt
                method = "meddra_current_llt_exact"
            elif llt_candidates:
                for candidate_llt, candidate_pt in llt_candidates:
                    candidate_name, candidate_soc = dictionary["pt_by_code"][candidate_pt]
                    candidate_rows.append({
                        "match_level": "LLT", "llt_code": candidate_llt,
                        "pt_code": candidate_pt, "pt_name": candidate_name,
                        "primary_soc_code": candidate_soc,
                    })
        if pt_code:
            pt_name, soc_code = dictionary["pt_by_code"][pt_code]
            mapped[name] = (
                version, pt_code, pt_name, soc_code, dictionary["soc_by_code"].get(soc_code),
                llt_code, method, "mapped", json.dumps(candidate_rows, ensure_ascii=False),
            )
        elif candidate_rows:
            mapped[name] = (
                None, None, None, None, None, None, "meddra_exact_ambiguous", "ambiguous",
                json.dumps(candidate_rows, ensure_ascii=False),
            )
        else:
            mapped[name] = (None, None, None, None, None, None, "not_mapped", "unmapped", "[]")
    updates = [values + (name,) for name, values in mapped.items()]
    conn.executemany("""UPDATE ae_terms SET meddra_version=?,meddra_pt_code=?,meddra_pt_name=?,
      meddra_primary_soc_code=?,meddra_primary_soc_name=?,meddra_matched_llt_code=?,
      mapping_method=?,mapping_status=?,mapping_candidates_json=? WHERE event_name_original=?""", updates)
    conn.execute("""UPDATE ae_terms SET mapping_method='not_applicable_missing_source_term',
      mapping_status='not_applicable',mapping_candidates_json='[]'
      WHERE event_name_original IS NULL""")
    conn.commit()
    return {
        "unique_event_names": len(names),
        "pt_terms": len(dictionary["pt_exact"]),
        "current_llt_terms": len(dictionary["llt_exact"]),
        "pt_ambiguous_keys": dictionary["pt_ambiguous_keys"],
        "llt_ambiguous_keys": dictionary["llt_ambiguous_keys"],
    }


def link_arms(conn: sqlite3.Connection) -> None:
    ensure_column(conn, "arm_links", "candidate_protocol_arm_ids_json", "TEXT")
    ensure_column(conn, "arm_links", "candidate_count", "INTEGER")
    conn.execute("DELETE FROM arm_interventions")
    conn.execute("DELETE FROM arm_links")
    protocol_by_study: dict[str, list[tuple[int, str | None]]] = defaultdict(list)
    for protocol_arm_id, nct_id, label in conn.execute(
        "SELECT protocol_arm_id,nct_id,arm_label FROM protocol_arms"
    ):
        protocol_by_study[nct_id].append((protocol_arm_id, label))

    result_rows = list(conn.execute(
        "SELECT result_arm_id,nct_id,group_title FROM results_arms ORDER BY result_arm_id"
    ))
    result_count_by_study: dict[str, int] = defaultdict(int)
    for _result_arm_id, nct_id, _title in result_rows:
        result_count_by_study[nct_id] += 1
    link_rows = []
    for result_arm_id, nct_id, title in result_rows:
        title_key = norm_key(title)
        candidates = protocol_by_study.get(nct_id, [])
        if not candidates:
            link_rows.append((result_arm_id, None, "not_applicable_no_protocol_arms",
                              "not_applicable", None, None, None, "[]", 0))
            continue
        exact = [(arm_id, label) for arm_id, label in candidates if title_key and norm_key(label) == title_key]
        if len(exact) == 1:
            link_rows.append((result_arm_id, exact[0][0], "normalized_exact", "linked",
                              1.0, None, None, json.dumps([exact[0][0]]), 1))
            continue
        if len(exact) > 1:
            exact_ids = sorted(item[0] for item in exact)
            link_rows.append((result_arm_id, None, "normalized_exact_ambiguous", "conflict",
                              1.0, 1.0, "pending", json.dumps(exact_ids), len(exact_ids)))
            continue
        if len(candidates) == 1 and result_count_by_study[nct_id] == 1:
            link_rows.append((result_arm_id, candidates[0][0], "single_arm_structure",
                              "linked", None, None, None, json.dumps([candidates[0][0]]), 1))
            continue
        scored = []
        if title_key:
            for arm_id, label in candidates:
                label_key = norm_key(label)
                if label_key:
                    scored.append((difflib.SequenceMatcher(None, title_key, label_key).ratio(), arm_id))
        scored.sort(reverse=True)
        best = scored[0] if scored else (None, None)
        second = scored[1][0] if len(scored) > 1 else None
        if best[0] is not None and best[0] >= 0.90 and (second is None or best[0] - second >= 0.08):
            link_rows.append((result_arm_id, best[1], "fuzzy_candidate", "review_required",
                              best[0], second, "pending", json.dumps([best[1]]), 1))
        else:
            scored_ids = [item[1] for item in scored]
            link_rows.append((result_arm_id, None, "not_linked", "unlinked", best[0], second,
                              None, json.dumps(scored_ids), len(scored_ids)))
    conn.executemany("""INSERT INTO arm_links
      (result_arm_id,protocol_arm_id,link_method,link_status,similarity,second_similarity,
       review_status,candidate_protocol_arm_ids_json,candidate_count)
      VALUES (?,?,?,?,?,?,?,?,?)""", link_rows)

    intervention_labels: dict[tuple[str, str], set[int]] = defaultdict(set)
    for intervention_id, nct_id, label in conn.execute("""SELECT i.protocol_intervention_id,i.nct_id,l.arm_label
      FROM protocol_interventions i JOIN intervention_arm_labels l
      ON i.protocol_intervention_id=l.protocol_intervention_id"""):
        key = norm_key(label)
        if key:
            intervention_labels[(nct_id, key)].add(intervention_id)

    arm_links = conn.execute("""SELECT r.result_arm_id,r.nct_id,r.group_title,p.arm_label,a.link_method,a.link_status
      FROM results_arms r LEFT JOIN arm_links a ON r.result_arm_id=a.result_arm_id
      LEFT JOIN protocol_arms p ON a.protocol_arm_id=p.protocol_arm_id""").fetchall()
    rows = []
    for result_arm_id, nct_id, result_title, protocol_label, method, status in arm_links:
        link_label = protocol_label if status == "linked" else result_title
        ids = intervention_labels.get((nct_id, norm_key(link_label)), set())
        for intervention_id in ids:
            rows.append((result_arm_id, intervention_id, "ctgov_arm_label_exact", "linked", None))
    conn.executemany("INSERT INTO arm_interventions VALUES (?,?,?,?,?)", rows)
    conn.commit()


def refresh_summary(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM terminology_summary")
    conn.execute("""INSERT INTO terminology_summary
      SELECT 'condition',COALESCE(mapping_method,'missing'),COALESCE(mapping_status,'missing'),
      COUNT(DISTINCT condition_original),COUNT(*) FROM conditions GROUP BY 2,3""")
    conn.execute("""INSERT INTO terminology_summary
      SELECT 'adverse_event',COALESCE(mapping_method,'missing'),COALESCE(mapping_status,'missing'),
      COUNT(DISTINCT event_name_original),COUNT(*) FROM ae_terms GROUP BY 2,3""")
    conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    conn = connect_db(config["database"])
    conn.executescript(DERIVED_SCHEMA)
    started = time.time()
    print("Standardizing conditions...", flush=True)
    mesh_path = Path(config["mesh_descriptor_xml"])
    if not mesh_path.is_absolute():
        mesh_path = Path(config["_project_root"]) / mesh_path
    condition_info = standardize_conditions(conn, mesh_path, config["mesh_version"])
    print("Standardizing adverse-event terms...", flush=True)
    ae_info = standardize_ae(conn, Path(config["meddra_root"]), config["meddra_version"])
    print("Linking results arms to protocol arms and interventions...", flush=True)
    link_arms(conn)
    refresh_summary(conn)
    conn.execute("INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
                 ("registry_standardization_completed_at", time.strftime("%Y-%m-%dT%H:%M:%S")))
    conn.execute("INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
                 ("registry_standardizer_version", "0.2.0-20240324"))
    conn.commit()
    info = {
        **condition_info,
        **ae_info,
        "elapsed_seconds": round(time.time() - started, 2),
        "arm_link_status": dict(conn.execute(
            "SELECT link_status,COUNT(*) FROM arm_links GROUP BY link_status"
        )),
        "arm_intervention_links": conn.execute("SELECT COUNT(*) FROM arm_interventions").fetchone()[0],
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
