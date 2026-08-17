"""Reproduce the strict automatic screen for statin–placebo trials."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

TARGET_RXCUIS = {
    "atorvastatin": "83367", "fluvastatin": "41127", "pravastatin": "42463",
    "rosuvastatin": "301542", "simvastatin": "36567",
}
PLACEBO = re.compile(r"\b(placebo|saline|vehicle|matching|sugar pill|water|starch|dummy|sham)\b", re.I)


def components_by_arm(connection: sqlite3.Connection) -> dict[int, list[dict]]:
    rows = connection.execute("""
      SELECT r.result_arm_id, c.component_type_original, c.name_original,
             c.standard_name_legacy, c.non_drug_details, x.source_rxcui,
             x.source_name, x.mapping_status, x.ingredient_json
      FROM llm_arm_regimens r
      LEFT JOIN llm_regimen_components c ON c.llm_regimen_id=r.llm_regimen_id
      LEFT JOIN llm_component_rxnorm x ON x.llm_component_id=c.llm_component_id
    """)
    output: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        if row[1] is not None:
            output[row[0]].append({
                "type": (row[1] or "").casefold(), "name": row[2] or "",
                "legacy_name": row[3] or "", "non_drug": row[4] or "",
                "rxcui": str(row[5] or ""), "rxnorm_name": row[6] or "",
                "status": (row[7] or "").casefold(), "ingredients": row[8] or "[]",
            })
    return output


def ingredient_names(component: dict) -> set[str]:
    try:
        values = json.loads(component["ingredients"])
    except json.JSONDecodeError:
        values = []
    return {
        str(value.get("name")).casefold()
        for value in values
        if isinstance(value, dict) and str(value.get("tty", "")).casefold() == "in" and value.get("name")
    }


def classify(role: str, parts: list[dict]) -> tuple[bool, bool, set[str]]:
    role = (role or "").casefold()
    targets: set[str] = set()
    active_ingredients: set[str] = set()
    every_allowed = bool(parts)
    all_placebo = bool(parts)
    unresolved_drug = False
    non_placebo_non_drug = False
    for part in parts:
        text = " | ".join([part["name"], part["legacy_name"], part["rxnorm_name"], part["non_drug"]])
        placebo_like = bool(PLACEBO.search(text))
        ingredients = set() if placebo_like else ingredient_names(part)
        active_ingredients.update(ingredients)
        for name, rxcui in TARGET_RXCUIS.items():
            if part["rxcui"] == rxcui or name in ingredients or re.search(rf"\b{re.escape(name)}\b", text, re.I):
                targets.add(name)
        if not placebo_like:
            all_placebo = False
        is_drug = part["type"] == "drug"
        if is_drug and not placebo_like and part["status"] != "mapped":
            unresolved_drug = True
        if not is_drug and not placebo_like:
            non_placebo_non_drug = True
        if not placebo_like:
            if not is_drug or not targets.intersection(ingredients | {part["rxnorm_name"].casefold(), part["name"].casefold()}):
                every_allowed = False
            if ingredients.difference(TARGET_RXCUIS):
                every_allowed = False
    single_statin = (
        len(targets) == 1 and not active_ingredients.difference(TARGET_RXCUIS)
        and every_allowed and not unresolved_drug and not non_placebo_non_drug
    )
    pure_placebo = role == "placebo comparator" and all_placebo and not active_ingredients
    return single_statin, pure_placebo, targets


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    connection = sqlite3.connect(f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    component_map = components_by_arm(connection)
    rows = connection.execute("""
      SELECT s.nct_id, s.brief_title, s.masking, r.result_arm_id, r.group_id,
             r.group_title, r.group_description, g.inferred_role, g.regimen_name
      FROM studies s JOIN results_arms r USING(nct_id)
      JOIN llm_arm_regimens g ON g.result_arm_id=r.result_arm_id
      WHERE lower(coalesce(s.study_type,''))='interventional'
        AND lower(coalesce(s.allocation,''))='randomized'
        AND lower(coalesce(s.intervention_model,''))='parallel assignment'
        AND (lower(coalesce(s.masking,'')) LIKE '%participant%'
             OR lower(trim(coalesce(s.masking,''))) IN ('double','triple','quadruple'))
      ORDER BY s.nct_id, r.result_arm_id
    """)
    trials: dict[str, dict[str, list[tuple[sqlite3.Row, set[str]]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        single, placebo, targets = classify(row["inferred_role"], component_map[row["result_arm_id"]])
        role = (row["inferred_role"] or "").casefold()
        if single and role in {"experimental", "active comparator"}:
            trials[row["nct_id"]]["statin"].append((row, targets))
        if placebo:
            trials[row["nct_id"]]["placebo"].append((row, targets))
    output = []
    for nct_id, groups in trials.items():
        if not groups["statin"] or not groups["placebo"]:
            continue
        output.append({
            "nct_id": nct_id,
            "brief_title": groups["statin"][0][0]["brief_title"],
            "experimental_result_arm_ids": ";".join(str(x[0]["result_arm_id"]) for x in groups["statin"]),
            "placebo_result_arm_ids": ";".join(str(x[0]["result_arm_id"]) for x in groups["placebo"]),
            "experimental_group_ids": ";".join(x[0]["group_id"] for x in groups["statin"]),
            "placebo_group_ids": ";".join(x[0]["group_id"] for x in groups["placebo"]),
            "experimental_arm_count": len(groups["statin"]), "placebo_arm_count": len(groups["placebo"]),
            "target_statins": ";".join(sorted(set().union(*(x[1] for x in groups["statin"])))),
            "pairing_status": "automatic_candidate_pending_review",
        })
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(output[0]) if output else ["nct_id"])
        writer.writeheader(); writer.writerows(output)
    print({"candidate_trials": len(output), "candidate_results_arms": sum(row["experimental_arm_count"] + row["placebo_arm_count"] for row in output)})
    connection.close()


if __name__ == "__main__":
    main()
