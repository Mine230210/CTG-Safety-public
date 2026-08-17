from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path

from src.common import load_config


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def present(value: object) -> bool:
    return value is not None and str(value).strip().casefold() not in {
        "", "none", "null", "n/a", "na", "unknown", "not specified",
    }


def resolve(config: dict, key: str) -> Path:
    path = Path(config[key])
    return path if path.is_absolute() else Path(config["_project_root"]) / path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    args = parser.parse_args()
    config = load_config(args.config)
    legacy_path = resolve(config, "llm_structured_json")
    database_path = resolve(config, "database")
    out_path = resolve(config, "llm_audit_summary")

    with legacy_path.open("r", encoding="utf-8") as handle:
        legacy = json.load(handle)
    if not isinstance(legacy, dict):
        raise SystemExit("Legacy JSON top level must be an object keyed by NCT ID.")

    conn = sqlite3.connect(f"file:{database_path.resolve()}?mode=ro&immutable=1", uri=True)
    current_studies = {row[0] for row in conn.execute("SELECT nct_id FROM studies")}
    current_arms = {
        (row[0], row[1]) for row in conn.execute("SELECT nct_id,group_id FROM results_arms")
    }
    conn.close()

    legacy_trials = set(legacy)
    error_trials: set[str] = set()
    successful_trials: set[str] = set()
    legacy_arms: set[tuple[str, str]] = set()
    totals: Counter = Counter()
    roles: Counter = Counter()
    types: Counter = Counter()
    schema_issues: Counter = Counter()
    legacy_cui: Counter = Counter()
    error_categories: Counter = Counter()
    for nct_id, value in legacy.items():
        if not re.fullmatch(r"NCT\d{8}", str(nct_id)):
            schema_issues["invalid_nct_key"] += 1
        if not isinstance(value, dict):
            schema_issues["trial_not_object"] += 1
            continue
        if "error" in value:
            error_trials.add(nct_id)
            error_text = str(value.get("error") or "")
            if "429" in error_text or "rate-limit" in error_text.casefold():
                error_categories["rate_limit"] += 1
            elif "expecting value" in error_text.casefold():
                error_categories["json_parse"] += 1
            else:
                error_categories["other"] += 1
            continue
        successful_trials.add(nct_id)
        for group_id, arm in value.items():
            legacy_arms.add((nct_id, str(group_id)))
            totals["arms"] += 1
            if not isinstance(arm, dict):
                schema_issues["arm_not_object"] += 1
                continue
            roles[str(arm.get("inferred_role"))] += 1
            totals["role_present"] += int(present(arm.get("inferred_role")))
            totals["regimen_present"] += int(present(arm.get("regimen_name")))
            interventions = arm.get("interventions")
            if not isinstance(interventions, list):
                schema_issues["interventions_not_list"] += 1
                continue
            totals["arms_with_interventions"] += int(bool(interventions))
            totals["components"] += len(interventions)
            for component in interventions:
                if not isinstance(component, dict):
                    schema_issues["component_not_object"] += 1
                    continue
                component_type = str(component.get("type"))
                types[component_type] += 1
                totals["name_present"] += int(present(component.get("name")))
                totals["standard_name_present"] += int(present(component.get("standard_name")))
                cui = component.get("cui")
                if present(cui) and str(cui).strip().upper() != "UNMAPPED":
                    legacy_cui["mapped"] += 1
                else:
                    legacy_cui["unmapped_or_missing"] += 1
                details = component.get("drug_details")
                if isinstance(details, dict):
                    for field in ("dose", "frequency", "route"):
                        totals[f"{field}_present"] += int(present(details.get(field)))

    overlap_trials = legacy_trials & current_studies
    overlap_arms = legacy_arms & current_arms
    source_hash = sha256(legacy_path)
    expected_database_hash = str(config.get("database_sha256") or "").casefold()
    actual_database_hash = sha256(database_path)
    summary = {
        "release_id": config["release_id"],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "legacy_json": {
            "path": str(legacy_path),
            "bytes": legacy_path.stat().st_size,
            "modified_ns": legacy_path.stat().st_mtime_ns,
            "sha256": source_hash,
            "top_type": "dict",
            "trials": len(legacy_trials),
            "successful_trials": len(successful_trials),
            "error_trials": len(error_trials),
            "arms": len(legacy_arms),
        },
        "database": {
            "path": str(database_path),
            "bytes": database_path.stat().st_size,
            "sha256": actual_database_hash,
            "expected_sha256": expected_database_hash or None,
            "hash_match": not expected_database_hash or actual_database_hash.casefold() == expected_database_hash,
            "studies": len(current_studies),
            "results_arms": len(current_arms),
        },
        "exact_key_overlap": {
            "trial_overlap": len(overlap_trials),
            "legacy_only_trials": len(legacy_trials - current_studies),
            "current_uncovered_trials": len(current_studies - successful_trials),
            "arm_overlap": len(overlap_arms),
            "legacy_arm_overlap_pct": round(100 * len(overlap_arms) / len(legacy_arms), 4),
            "current_arm_coverage_pct": round(100 * len(overlap_arms) / len(current_arms), 4),
            "legacy_only_arms": len(legacy_arms - current_arms),
            "current_uncovered_arms": len(current_arms - legacy_arms),
        },
        "field_totals": dict(totals),
        "roles": dict(roles),
        "component_types": dict(types),
        "legacy_cui": dict(legacy_cui),
        "schema_issues": dict(schema_issues),
        "legacy_error_categories": dict(error_categories),
    }
    summary["audit_pass"] = bool(
        summary["database"]["hash_match"]
        and not summary["schema_issues"]
        and summary["exact_key_overlap"]["legacy_only_trials"] == 0
        and summary["exact_key_overlap"]["legacy_only_arms"] == 0
        and summary["exact_key_overlap"]["arm_overlap"] == summary["legacy_json"]["arms"]
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    raise SystemExit(0 if summary["audit_pass"] else 1)


if __name__ == "__main__":
    main()
