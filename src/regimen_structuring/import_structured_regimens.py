from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

from src.common import clean_text, connect_db, load_config, norm_key


SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_build_metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_source_trials (
  nct_id TEXT PRIMARY KEY,
  source_status TEXT NOT NULL,
  source_error TEXT,
  arm_count INTEGER NOT NULL,
  raw_trial_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_arm_regimens (
  llm_regimen_id INTEGER PRIMARY KEY,
  result_arm_id INTEGER NOT NULL UNIQUE REFERENCES results_arms(result_arm_id),
  nct_id TEXT NOT NULL,
  group_id TEXT NOT NULL,
  inferred_role TEXT,
  regimen_name TEXT,
  raw_arm_json TEXT NOT NULL,
  UNIQUE(nct_id,group_id)
);
CREATE TABLE IF NOT EXISTS llm_regimen_components (
  llm_component_id INTEGER PRIMARY KEY,
  llm_regimen_id INTEGER NOT NULL REFERENCES llm_arm_regimens(llm_regimen_id),
  component_index INTEGER NOT NULL,
  component_type_original TEXT,
  component_type_norm TEXT,
  name_original TEXT,
  name_norm TEXT,
  standard_name_legacy TEXT,
  legacy_cui TEXT,
  dose TEXT,
  frequency TEXT,
  route TEXT,
  non_drug_details TEXT,
  raw_component_json TEXT NOT NULL,
  UNIQUE(llm_regimen_id,component_index)
);
CREATE INDEX IF NOT EXISTS idx_llm_regimen_nct_group ON llm_arm_regimens(nct_id,group_id);
CREATE INDEX IF NOT EXISTS idx_llm_component_regimen ON llm_regimen_components(llm_regimen_id);
CREATE INDEX IF NOT EXISTS idx_llm_component_name ON llm_regimen_components(name_norm);
CREATE INDEX IF NOT EXISTS idx_llm_component_type ON llm_regimen_components(component_type_norm);
"""


def resolve(config: dict, key: str) -> Path:
    path = Path(config[key])
    return path if path.is_absolute() else Path(config["_project_root"]) / path


def source_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    audit_path = resolve(config, "llm_audit_summary")
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    if not audit.get("audit_pass"):
        raise SystemExit("Legacy JSON audit must pass before migration.")
    json_path = resolve(config, "llm_structured_json")
    db_path = resolve(config, "database")
    if not db_path.is_file():
        raise SystemExit("The target CTG Safety database does not exist.")
    with json_path.open("r", encoding="utf-8") as handle:
        legacy = json.load(handle)

    conn = connect_db(str(db_path))
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM llm_regimen_components")
    conn.execute("DELETE FROM llm_arm_regimens")
    conn.execute("DELETE FROM llm_source_trials")
    arms = {
        (nct_id, group_id): result_arm_id
        for result_arm_id, nct_id, group_id in conn.execute(
            "SELECT result_arm_id,nct_id,group_id FROM results_arms"
        )
    }
    started = time.time()
    trials = regimens = components = error_trials = 0
    unmatched: list[dict] = []
    for nct_id, trial_value in legacy.items():
        trials += 1
        raw_trial = json.dumps(trial_value, ensure_ascii=False, separators=(",", ":"))
        if not isinstance(trial_value, dict):
            conn.execute(
                "INSERT INTO llm_source_trials VALUES (?,?,?,?,?)",
                (nct_id, "invalid", "trial_not_object", 0, raw_trial),
            )
            continue
        if "error" in trial_value:
            error_trials += 1
            conn.execute(
                "INSERT INTO llm_source_trials VALUES (?,?,?,?,?)",
                (nct_id, "error", source_text(trial_value.get("error")), 0, raw_trial),
            )
            continue
        conn.execute(
            "INSERT INTO llm_source_trials VALUES (?,?,?,?,?)",
            (nct_id, "success", None, len(trial_value), raw_trial),
        )
        for group_id, arm in trial_value.items():
            result_arm_id = arms.get((nct_id, str(group_id)))
            if result_arm_id is None:
                unmatched.append({"nct_id": nct_id, "group_id": str(group_id)})
                continue
            raw_arm = json.dumps(arm, ensure_ascii=False, separators=(",", ":"))
            cur = conn.execute(
                """INSERT INTO llm_arm_regimens
                (result_arm_id,nct_id,group_id,inferred_role,regimen_name,raw_arm_json)
                VALUES (?,?,?,?,?,?)""",
                (
                    result_arm_id, nct_id, str(group_id),
                    source_text(arm.get("inferred_role")) if isinstance(arm, dict) else None,
                    source_text(arm.get("regimen_name")) if isinstance(arm, dict) else None,
                    raw_arm,
                ),
            )
            regimen_id = cur.lastrowid
            regimens += 1
            intervention_rows = arm.get("interventions", []) if isinstance(arm, dict) else []
            for index, component in enumerate(intervention_rows):
                raw_component = json.dumps(component, ensure_ascii=False, separators=(",", ":"))
                details = component.get("drug_details") if isinstance(component, dict) else None
                if not isinstance(details, dict):
                    details = {}
                component_type = source_text(component.get("type")) if isinstance(component, dict) else None
                name = source_text(component.get("name")) if isinstance(component, dict) else None
                conn.execute(
                    """INSERT INTO llm_regimen_components
                    (llm_regimen_id,component_index,component_type_original,component_type_norm,
                     name_original,name_norm,standard_name_legacy,legacy_cui,dose,frequency,route,
                     non_drug_details,raw_component_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        regimen_id, index, component_type, norm_key(component_type), name, norm_key(name),
                        source_text(component.get("standard_name")) if isinstance(component, dict) else None,
                        source_text(component.get("cui")) if isinstance(component, dict) else None,
                        source_text(details.get("dose")), source_text(details.get("frequency")),
                        source_text(details.get("route")),
                        source_text(component.get("non_drug_details")) if isinstance(component, dict) else None,
                        raw_component,
                    ),
                )
                components += 1
        if trials % 1_000 == 0:
            conn.commit()
            print(
                f"trials={trials:,} regimens={regimens:,} components={components:,}",
                flush=True,
            )
    if unmatched:
        raise RuntimeError(f"Unexpected unmatched legacy arms: {unmatched[:20]}")
    metadata = {
        "release_id": config["release_id"],
        "legacy_json_path": str(json_path),
        "legacy_json_sha256": audit["legacy_json"]["sha256"],
        "database_sha256": config.get("database_sha256", ""),
        "migration_version": "0.1.0",
        "migration_completed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    conn.executemany(
        "INSERT OR REPLACE INTO llm_build_metadata VALUES (?,?)", metadata.items()
    )
    conn.commit()
    result = {
        "trials": trials,
        "error_trials": error_trials,
        "regimens": regimens,
        "components": components,
        "unmatched_legacy_arms": len(unmatched),
        "elapsed_seconds": round(time.time() - started, 2),
    }
    log = Path(config["_project_root"]) / "logs" / "migration_summary.json"
    log.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
