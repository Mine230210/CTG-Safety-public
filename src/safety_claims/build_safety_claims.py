"""Build arm classifications, arm pairs, and safety claims for CTG Safety.

The source SQLite database is opened read-only. Generated tables are written to
a separate SQLite file and can then be incorporated into the public database.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


VERSION = "0.1.1"
Z_975 = 1.959963984540054
RD_COLUMNS = ("risk_difference", "rd_ci_lower", "rd_ci_upper")
PLACEBO_PATTERNS = (
    r"\bplacebos?\b",
    r"\bnormal saline\b",
    r"\bsaline(?: solution)?\b",
    r"\bvehicle(?: gel| cream| solution| spray| tablet| capsule)?\b",
    r"\bsugar pill\b",
    r"\bdummy\b",
    r"\bsham\b",
    r"\bstarch\b",
    r"\bsterile water\b",
)
PLACEBO_RE = re.compile("|".join(PLACEBO_PATTERNS), re.IGNORECASE)
ACTIVE_ROLES = {"experimental", "active comparator"}

# Match the same submitted AE record in both results arms. Inner joins and the
# non-null filters distinguish an observed zero from an unavailable record.
MATCHED_AE_QUERY = """
    SELECT t.ae_term_id, t.nct_id, t.event_type, t.organ_system_original,
           t.event_name_original, t.mapping_status,
           ai.subjects_affected AS a, ai.subjects_at_risk AS n1,
           ap.subjects_affected AS c, ap.subjects_at_risk AS n0
    FROM ae_terms AS t
    JOIN ae_counts AS ai ON ai.ae_term_id=t.ae_term_id AND ai.result_arm_id=?
    JOIN ae_counts AS ap ON ap.ae_term_id=t.ae_term_id AND ap.result_arm_id=?
    WHERE t.nct_id=?
      AND t.event_name_original IS NOT NULL AND trim(t.event_name_original)<>''
      AND coalesce(t.mapping_status,'') <> 'metadata'
      AND ai.subjects_affected IS NOT NULL AND ai.subjects_at_risk IS NOT NULL
      AND ap.subjects_affected IS NOT NULL AND ap.subjects_at_risk IS NOT NULL
"""


def normalize(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def component_text(row: sqlite3.Row) -> str:
    return " | ".join(
        value
        for value in (
            normalize(row["name_original"]),
            normalize(row["name_norm"]),
            normalize(row["standard_name_legacy"]),
            normalize(row["source_name"]),
            normalize(row["query_term"]),
            normalize(row["non_drug_details"]),
        )
        if value
    )


def is_placebo_component(row: sqlite3.Row) -> bool:
    ctype = normalize(row["component_type_norm"]).casefold()
    return ctype == "placebo" or bool(PLACEBO_RE.search(component_text(row)))


def ingredient_names(row: sqlite3.Row) -> list[str]:
    try:
        values = json.loads(row["ingredient_json"] or "[]")
    except json.JSONDecodeError:
        values = []
    names = {
        normalize(item.get("name"))
        for item in values
        if normalize(item.get("tty")).upper() == "IN" and normalize(item.get("name"))
    }
    return sorted(names, key=str.casefold)


def component_label(row: sqlite3.Row) -> tuple[str, str]:
    if is_placebo_component(row):
        return "placebo", "placebo_rule"
    ingredients = ingredient_names(row)
    if ingredients:
        return " + ".join(ingredients), "rxnorm_ingredient"
    if normalize(row["mapping_status"]).casefold() == "mapped" and normalize(row["source_name"]):
        return normalize(row["source_name"]), "rxnorm_concept"
    label = normalize(row["name_original"] or row["standard_name_legacy"] or row["non_drug_details"])
    return label or normalize(row["component_type_norm"]) or "unspecified intervention", "original_component"


def classify_arms(source: sqlite3.Connection) -> list[dict[str, Any]]:
    sql = """
        SELECT a.llm_regimen_id, a.result_arm_id, a.nct_id, a.group_id,
               a.inferred_role, a.regimen_name,
               r.group_title, r.group_description,
               c.llm_component_id, c.component_type_norm, c.name_original,
               c.name_norm, c.standard_name_legacy, c.non_drug_details,
               x.source_name, x.query_term, x.ingredient_json, x.mapping_status
        FROM llm_arm_regimens AS a
        JOIN results_arms AS r ON r.result_arm_id = a.result_arm_id
        LEFT JOIN llm_regimen_components AS c
          ON c.llm_regimen_id = a.llm_regimen_id
        LEFT JOIN llm_component_rxnorm AS x
          ON x.llm_component_id = c.llm_component_id
        ORDER BY a.result_arm_id, c.component_index
    """
    grouped: dict[int, dict[str, Any]] = {}
    for row in source.execute(sql):
        arm_id = int(row["result_arm_id"])
        item = grouped.setdefault(
            arm_id,
            {
                "result_arm_id": arm_id,
                "llm_regimen_id": int(row["llm_regimen_id"]),
                "nct_id": row["nct_id"],
                "group_id": row["group_id"],
                "group_title": row["group_title"],
                "group_description": row["group_description"],
                "inferred_role": row["inferred_role"],
                "regimen_name": row["regimen_name"],
                "components": [],
            },
        )
        if row["llm_component_id"] is not None:
            label, source_name = component_label(row)
            item["components"].append(
                {
                    "llm_component_id": int(row["llm_component_id"]),
                    "label": label,
                    "label_source": source_name,
                    "is_placebo": is_placebo_component(row),
                }
            )

    arms: list[dict[str, Any]] = []
    for item in grouped.values():
        components = item.pop("components")
        role = normalize(item["inferred_role"]).casefold()
        all_placebo = bool(components) and all(c["is_placebo"] for c in components)
        any_active = bool(components) and any(not c["is_placebo"] for c in components)
        if role == "placebo comparator" and all_placebo:
            arm_class = "pure_placebo"
        elif role in ACTIVE_ROLES and any_active:
            arm_class = "intervention"
        else:
            arm_class = "ineligible"
        labels = sorted({c["label"] for c in components if c["label"]}, key=str.casefold)
        item.update(
            {
                "arm_class": arm_class,
                "component_count": len(components),
                "all_components_placebo_like": int(all_placebo),
                "intervention_label": " + ".join(labels) if labels else normalize(item["regimen_name"]),
                "component_ids_json": json.dumps(
                    [c["llm_component_id"] for c in components], separators=(",", ":")
                ),
                "component_labels_json": json.dumps(labels, ensure_ascii=False, separators=(",", ":")),
            }
        )
        arms.append(item)
    return arms


def wilson_interval(x: int, n: int) -> tuple[float, float]:
    p = x / n
    z2 = Z_975**2
    center = (x + z2 / 2) / (n + z2)
    half = Z_975 * math.sqrt(n * p * (1 - p) + z2 / 4) / (n + z2)
    return (0.0 if x == 0 else center - half,
            1.0 if x == n else center + half)


def newcombe_interval(a: int, n1: int, c: int, n0: int) -> tuple[float, float, float]:
    p1, p0 = a / n1, c / n0
    l1, u1 = wilson_interval(a, n1)
    l0, u0 = wilson_interval(c, n0)
    rd = p1 - p0
    return (rd, rd - math.hypot(p1 - l1, u0 - p0),
            rd + math.hypot(u1 - p1, p0 - l0))


def effect_estimate(a: int, n1: int, c: int, n0: int) -> dict[str, Any]:
    if None in (a, n1, c, n0):
        return {"estimability_status": "invalid_counts"}
    if min(a, c) < 0 or min(n1, n0) <= 0 or a > n1 or c > n0:
        return {"estimability_status": "invalid_counts"}
    rd = dict(zip(RD_COLUMNS, newcombe_interval(a, n1, c, n0)))
    if a == 0 and c == 0:
        return {"estimability_status": "double_zero_not_estimable", **rd}
    b, d = n1 - a, n0 - c
    correction = 0.5 if 0 in (a, b, c, d) else 0.0
    aa, bb, cc, dd = a + correction, b + correction, c + correction, d + correction
    risk1 = aa / (aa + bb)
    risk0 = cc / (cc + dd)
    rr = risk1 / risk0
    log_rr = math.log(rr)
    se = math.sqrt(1 / aa - 1 / (aa + bb) + 1 / cc - 1 / (cc + dd))
    lower = math.exp(log_rr - Z_975 * se)
    upper = math.exp(log_rr + Z_975 * se)
    p_value = math.erfc(abs(log_rr / se) / math.sqrt(2)) if se > 0 else 1.0
    if p_value < 0.05 and rr > 1:
        direction = "higher_risk"
    elif p_value < 0.05 and rr < 1:
        direction = "lower_risk"
    else:
        direction = "no_clear_difference"
    return {
        **rd,
        "estimability_status": "estimable",
        "continuity_correction": correction,
        "risk_ratio": rr,
        "ci_lower": lower,
        "ci_upper": upper,
        "p_value": p_value,
        "direction_label": direction,
    }


def claim_sentence(
    conditions: str,
    intervention: str,
    event_name: str,
    event_type: str,
    a: int,
    n1: int,
    c: int,
    n0: int,
) -> str:
    return (
        f"Among participants with {normalize(conditions)}, {normalize(event_name)} ({event_type}) "
        f"was reported in {a} of {n1} participants ({a/n1:.1%}) in the intervention arm "
        f"({normalize(intervention) or 'regimen unspecified'}) and in {c} of {n0} participants "
        f"({c/n0:.1%}) in the placebo arm."
    )


def write_csv_gz(path: Path, fieldnames: list[str], rows: Iterable[dict[str, Any]]) -> int:
    count = 0
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="Path to a local SQLite input with registry, AE and structured regimen tables (opened read only)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("outputs/safety_claims"),
    )
    args = parser.parse_args()
    source_path = args.source.resolve()
    out = args.output.resolve()
    data_dir = out / "data"
    claims_path = data_dir / "ctg_safety_claims.sqlite"
    if claims_path.exists():
        parser.error("The output database already exists; choose a new --output directory.")
    data_dir.mkdir(parents=True, exist_ok=True)

    source = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    source.execute("PRAGMA query_only=ON")
    arms = classify_arms(source)

    target = sqlite3.connect(claims_path)
    target.executescript(
        """
        CREATE TABLE arm_classification (
          result_arm_id INTEGER PRIMARY KEY, llm_regimen_id INTEGER NOT NULL,
          nct_id TEXT NOT NULL, group_id TEXT NOT NULL, group_title TEXT,
          inferred_role TEXT, regimen_name TEXT, arm_class TEXT NOT NULL,
          component_count INTEGER NOT NULL, all_components_placebo_like INTEGER NOT NULL,
          intervention_label TEXT, component_ids_json TEXT, component_labels_json TEXT
        );
        CREATE INDEX idx_arm_class_nct_class ON arm_classification(nct_id, arm_class);
        CREATE TABLE arm_pairs (
          arm_pair_id TEXT PRIMARY KEY, nct_id TEXT NOT NULL,
          intervention_result_arm_id INTEGER NOT NULL, placebo_result_arm_id INTEGER NOT NULL,
          intervention_group_id TEXT NOT NULL, placebo_group_id TEXT NOT NULL,
          intervention_label TEXT NOT NULL, intervention_group_title TEXT,
          placebo_group_title TEXT, intervention_llm_regimen_id INTEGER NOT NULL,
          placebo_llm_regimen_id INTEGER NOT NULL, pairing_method TEXT NOT NULL,
          eligibility_status TEXT NOT NULL
        );
        CREATE INDEX idx_arm_pairs_nct ON arm_pairs(nct_id);
        CREATE TABLE safety_claims (
          claim_id TEXT PRIMARY KEY, arm_pair_id TEXT NOT NULL, nct_id TEXT NOT NULL,
          condition_original TEXT, condition_mesh_names TEXT,
          intervention_result_arm_id INTEGER NOT NULL, placebo_result_arm_id INTEGER NOT NULL,
          intervention_group_id TEXT NOT NULL, placebo_group_id TEXT NOT NULL,
          intervention_label TEXT NOT NULL, intervention_group_title TEXT,
          placebo_group_title TEXT, ae_term_id INTEGER NOT NULL, event_type TEXT NOT NULL,
          organ_system_original TEXT, event_name_original TEXT NOT NULL,
          ae_mapping_status TEXT, intervention_subjects_affected INTEGER NOT NULL,
          intervention_subjects_at_risk INTEGER NOT NULL,
          placebo_subjects_affected INTEGER NOT NULL, placebo_subjects_at_risk INTEGER NOT NULL,
          risk_ratio REAL, ci_lower REAL, ci_upper REAL, p_value REAL,
          continuity_correction REAL, estimability_status TEXT NOT NULL,
          direction_label TEXT, multiplicity_adjustment TEXT NOT NULL,
          effect_method TEXT NOT NULL, p_value_method TEXT NOT NULL,
          claim_text TEXT NOT NULL, calculation_version TEXT NOT NULL,
          risk_difference REAL NOT NULL, rd_ci_lower REAL NOT NULL, rd_ci_upper REAL NOT NULL
        );
        CREATE INDEX idx_claims_nct ON safety_claims(nct_id);
        CREATE INDEX idx_claims_event ON safety_claims(event_type, event_name_original);
        CREATE INDEX idx_claims_direction ON safety_claims(direction_label);
        """
    )
    arm_columns = [
        "result_arm_id", "llm_regimen_id", "nct_id", "group_id", "group_title",
        "inferred_role", "regimen_name", "arm_class", "component_count",
        "all_components_placebo_like", "intervention_label", "component_ids_json",
        "component_labels_json",
    ]
    target.executemany(
        f"INSERT INTO arm_classification ({','.join(arm_columns)}) VALUES ({','.join('?' for _ in arm_columns)})",
        ([arm.get(c) for c in arm_columns] for arm in arms),
    )

    eligible_studies = {
        row["nct_id"]
        for row in source.execute(
            """SELECT nct_id FROM studies
               WHERE lower(coalesce(study_type,''))='interventional'
                 AND lower(coalesce(allocation,''))='randomized'
                 AND lower(coalesce(intervention_model,''))='parallel assignment'"""
        )
    }
    by_nct: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for arm in arms:
        if arm["nct_id"] in eligible_studies and arm["arm_class"] in {"intervention", "pure_placebo"}:
            by_nct[arm["nct_id"]][arm["arm_class"]].append(arm)

    pairs: list[dict[str, Any]] = []
    for nct_id, classes in by_nct.items():
        for intervention in classes.get("intervention", []):
            for placebo in classes.get("pure_placebo", []):
                key = f"{nct_id}|{intervention['result_arm_id']}|{placebo['result_arm_id']}"
                pairs.append(
                    {
                        "arm_pair_id": "PAIR_" + hashlib.sha256(key.encode()).hexdigest()[:20],
                        "nct_id": nct_id,
                        "intervention_result_arm_id": intervention["result_arm_id"],
                        "placebo_result_arm_id": placebo["result_arm_id"],
                        "intervention_group_id": intervention["group_id"],
                        "placebo_group_id": placebo["group_id"],
                        "intervention_label": intervention["intervention_label"],
                        "intervention_group_title": intervention["group_title"],
                        "placebo_group_title": placebo["group_title"],
                        "intervention_llm_regimen_id": intervention["llm_regimen_id"],
                        "placebo_llm_regimen_id": placebo["llm_regimen_id"],
                        "pairing_method": "same_nct_randomized_parallel_strict_pure_placebo",
                        "eligibility_status": "automated_eligible",
                    }
                )
    pair_columns = list(pairs[0]) if pairs else []
    target.executemany(
        f"INSERT INTO arm_pairs ({','.join(pair_columns)}) VALUES ({','.join('?' for _ in pair_columns)})",
        ([pair[c] for c in pair_columns] for pair in pairs),
    )
    target.commit()

    conditions: dict[str, tuple[str, str]] = {}
    condition_rows: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in source.execute(
        "SELECT nct_id, condition_original, mesh_descriptor_name FROM conditions ORDER BY nct_id, condition_index"
    ):
        condition_rows[row["nct_id"]].append(row)
    for nct_id, rows in condition_rows.items():
        originals = list(dict.fromkeys(normalize(r["condition_original"]) for r in rows if normalize(r["condition_original"])))
        mesh = list(dict.fromkeys(normalize(r["mesh_descriptor_name"]) for r in rows if normalize(r["mesh_descriptor_name"])))
        conditions[nct_id] = ("; ".join(originals) or "the registered condition", "; ".join(mesh))

    claim_column_count = target.execute(
        "SELECT count(*) FROM pragma_table_info('safety_claims')"
    ).fetchone()[0]
    claims_insert = (
        "INSERT INTO safety_claims VALUES ("
        + ",".join("?" for _ in range(claim_column_count))
        + ")"
    )
    claim_rows: list[tuple[Any, ...]] = []
    batch_size = 25000
    counts = defaultdict(int)
    for pair in pairs:
        condition_original, condition_mesh = conditions.get(pair["nct_id"], ("the registered condition", ""))
        for row in source.execute(
            MATCHED_AE_QUERY,
            (pair["intervention_result_arm_id"], pair["placebo_result_arm_id"], pair["nct_id"]),
        ):
            a, n1, c, n0 = int(row["a"]), int(row["n1"]), int(row["c"]), int(row["n0"])
            effect = effect_estimate(a, n1, c, n0)
            event_type = "SAE" if row["event_type"] == "serious" else "OAE"
            counts[effect["estimability_status"]] += 1
            counts[event_type + "_candidate"] += 1
            if effect["estimability_status"] == "invalid_counts":
                continue
            claim_key = f"{pair['arm_pair_id']}|{row['ae_term_id']}|{row['event_type']}"
            claim_id = "CLAIM_" + hashlib.sha256(claim_key.encode()).hexdigest()[:24]
            sentence = claim_sentence(
                condition_original, pair["intervention_label"], row["event_name_original"],
                event_type, a, n1, c, n0,
            )
            claim_rows.append(
                (
                    claim_id, pair["arm_pair_id"], pair["nct_id"], condition_original,
                    condition_mesh, pair["intervention_result_arm_id"], pair["placebo_result_arm_id"],
                    pair["intervention_group_id"], pair["placebo_group_id"], pair["intervention_label"],
                    pair["intervention_group_title"], pair["placebo_group_title"], row["ae_term_id"],
                    event_type, row["organ_system_original"], row["event_name_original"],
                    row["mapping_status"], a, n1, c, n0,
                    effect.get("risk_ratio"), effect.get("ci_lower"), effect.get("ci_upper"),
                    effect.get("p_value"), effect.get("continuity_correction"),
                    effect["estimability_status"], effect.get("direction_label"), "none",
                    "risk_ratio_log_wald_95ci", "two_sided_wald_log_rr",
                    sentence, VERSION, *(effect[field] for field in RD_COLUMNS),
                )
            )
            counts[effect.get("direction_label") or "no_direction"] += 1
            counts[event_type] += 1
            if len(claim_rows) >= batch_size:
                target.executemany(claims_insert, claim_rows)
                target.commit()
                claim_rows.clear()
    if claim_rows:
        target.executemany(claims_insert, claim_rows)
        target.commit()

    for table in ("arm_classification", "arm_pairs", "safety_claims"):
        target.execute(f"ANALYZE {table}")
    target.commit()

    arm_csv = data_dir / "arm_classification.csv.gz"
    pair_csv = data_dir / "arm_pairs.csv.gz"
    claim_csv = data_dir / "safety_claims.csv.gz"
    write_csv_gz(arm_csv, arm_columns, arms)
    write_csv_gz(pair_csv, pair_columns, pairs)
    claim_columns = [row[1] for row in target.execute("PRAGMA table_info(safety_claims)")]
    with gzip.open(claim_csv, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(claim_columns)
        for row in target.execute("SELECT * FROM safety_claims ORDER BY nct_id, arm_pair_id, ae_term_id"):
            writer.writerow(row)

    sample_path = data_dir / "safety_claims_sample.csv"
    with sample_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(claim_columns)
        rows = target.execute(
            """SELECT * FROM safety_claims
               ORDER BY CASE direction_label WHEN 'higher_risk' THEN 0
                            WHEN 'lower_risk' THEN 1 ELSE 2 END,
                        p_value, nct_id LIMIT 100"""
        )
        writer.writerows(rows)

    summary = {
        "release_id": f"CTG_Safety_2024-03-24_v{VERSION}",
        "version": VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_snapshot_date": "2024-03-24",
        "target_release": "CTG_Safety_2024-03-24_v0.1.1",
        "source_sqlite": str(source_path),
        "source_sha256": sha256_file(source_path),
        "eligibility": {
            "study_type": "Interventional",
            "allocation": "Randomized",
            "intervention_model": "Parallel Assignment",
            "intervention_roles": sorted(ACTIVE_ROLES),
            "placebo_role": "Placebo Comparator",
            "pure_placebo_rule": "all LLM regimen components are placebo-like",
        },
        "statistics": {
            "effect": "risk ratio",
            "risk_difference": "intervention minus placebo, raw counts, Newcombe method 10 95% CI",
            "confidence_interval": "two-sided 95% log-Wald",
            "p_value": "two-sided Wald test of log(RR)=0",
            "zero_cell_rule": "add 0.5 to all four cells only when any cell is zero",
            "double_zero_rule": "retain for RD, set RR, RR CI, P value and direction to null",
            "multiplicity_adjustment": "none",
        },
        "counts": {
            "arm_classification": target.execute("SELECT count(*) FROM arm_classification").fetchone()[0],
            "intervention_arms": target.execute("SELECT count(*) FROM arm_classification WHERE arm_class='intervention'").fetchone()[0],
            "pure_placebo_arms": target.execute("SELECT count(*) FROM arm_classification WHERE arm_class='pure_placebo'").fetchone()[0],
            "eligible_arm_pairs": target.execute("SELECT count(*) FROM arm_pairs").fetchone()[0],
            "eligible_studies_with_pairs": target.execute("SELECT count(DISTINCT nct_id) FROM arm_pairs").fetchone()[0],
            "claims": target.execute("SELECT count(*) FROM safety_claims").fetchone()[0],
            **dict(counts),
        },
        "files": {},
        "licenses": {"data": "CC BY 4.0", "code": "MIT"},
        "licensing_note": "No MedDRA preferred-term names or codes are redistributed.",
    }
    target.close()
    source.close()
    for path in (claims_path, arm_csv, pair_csv, claim_csv, sample_path):
        summary["files"][path.name] = {
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    (data_dir / "safety_claim_manifest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary["counts"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
