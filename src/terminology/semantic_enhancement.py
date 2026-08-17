from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import re
import sqlite3
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".vendor"))

from rapidfuzz import fuzz  # noqa: E402

from src.common import load_config  # noqa: E402
from src.terminology.strict_mapping_and_linkage import read_dollar_file  # noqa: E402


SCHEMA = """
CREATE TABLE semantic_enhancement_mappings (
  terminology TEXT NOT NULL,
  source_table TEXT NOT NULL,
  source_key TEXT NOT NULL,
  original_term TEXT NOT NULL,
  original_mapping_status TEXT NOT NULL,
  source_row_count INTEGER NOT NULL,
  selected_code TEXT NOT NULL,
  selected_name TEXT NOT NULL,
  selected_aux_code TEXT,
  selected_aux_name TEXT,
  matched_alias TEXT NOT NULL,
  similarity_score REAL NOT NULL,
  selection_method TEXT NOT NULL,
  candidate_count INTEGER NOT NULL,
  terminology_version TEXT NOT NULL,
  validation_status TEXT NOT NULL DEFAULT 'not_reviewed',
  PRIMARY KEY (terminology, source_key)
);
CREATE INDEX idx_semantic_enhancement_code
  ON semantic_enhancement_mappings(terminology, selected_code);

CREATE TABLE semantic_enhancement_run (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Candidate:
    alias: str
    code: str
    name: str
    aux_code: str | None = None
    aux_name: str | None = None


def semantic_key(value: str | None) -> str:
    if not value:
        return ""
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[\u2010-\u2015]", "-", value)
    value = re.sub(r"[^0-9a-z]+", " ", value)
    return " ".join(value.split())


def compact_key(value: str) -> str:
    return value.replace(" ", "")


def ngrams(value: str) -> set[str]:
    value = compact_key(value)
    if not value:
        return set()
    size = 3 if len(value) >= 5 else 2
    if len(value) <= size:
        return {value}
    return {value[index:index + size] for index in range(len(value) - size + 1)}


class CandidateIndex:
    def __init__(self, candidates: list[Candidate]) -> None:
        deduped = {
            (semantic_key(item.alias), item.code, item.name, item.aux_code, item.aux_name): item
            for item in candidates
            if semantic_key(item.alias)
        }
        self.items = [
            Candidate(alias=key[0], code=key[1], name=key[2],
                      aux_code=key[3], aux_name=key[4])
            for key in sorted(deduped)
        ]
        self.postings: dict[str, list[int]] = defaultdict(list)
        self.lengths: list[int] = []
        for item_id, item in enumerate(self.items):
            self.lengths.append(len(compact_key(item.alias)))
            for gram in ngrams(item.alias):
                self.postings[gram].append(item_id)

    def shortlist(self, query: str, limit: int = 100) -> list[int]:
        grams = ngrams(query)
        if not grams:
            return []
        useful = sorted(
            (gram for gram in grams if gram in self.postings),
            key=lambda gram: (len(self.postings[gram]), gram),
        )[:5]
        overlap: Counter[int] = Counter()
        for gram in useful:
            overlap.update(self.postings[gram])
        query_length = len(compact_key(query))
        ranked = sorted(
            overlap,
            key=lambda item_id: (
                -overlap[item_id],
                abs(self.lengths[item_id] - query_length),
                self.items[item_id].alias,
                self.items[item_id].code,
            ),
        )
        return ranked[:limit]

    def best(
        self,
        term: str,
        threshold: float,
        allow_contained_alias: bool = False,
    ) -> tuple[Candidate, float, int] | None:
        query = semantic_key(term)
        if len(compact_key(query)) < 4:
            return None
        scored: list[tuple[float, Candidate]] = []
        for item_id in self.shortlist(query):
            item = self.items[item_id]
            score = float(max(
                fuzz.ratio(query, item.alias),
                fuzz.token_sort_ratio(query, item.alias),
            ))
            if (
                allow_contained_alias
                and len(compact_key(item.alias)) >= 5
                and (
                    item.alias in query
                    or compact_key(item.alias) in compact_key(query)
                )
            ):
                score = max(score, 95.0)
            if score >= threshold and passes_similarity_guard(query, item.alias, score, threshold):
                scored.append((score, item))
        if not scored:
            return None
        scored.sort(key=lambda row: (-row[0], row[1].code, row[1].name, row[1].alias))
        score, item = scored[0]
        return item, score, len(scored)


def passes_similarity_guard(query: str, alias: str, score: float, threshold: float) -> bool:
    query_tokens = query.split()
    alias_tokens = alias.split()
    if (
        len(compact_key(query)) <= 6
        or len(compact_key(alias)) <= 6
        or (len(query_tokens) == 1 and len(alias_tokens) == 1)
    ):
        if score < max(threshold, 92.0):
            return False
    if len(query_tokens) == len(alias_tokens) and len(query_tokens) >= 2:
        forward = [
            max(fuzz.ratio(token, candidate) for candidate in alias_tokens)
            for token in query_tokens
        ]
        reverse = [
            max(fuzz.ratio(token, candidate) for candidate in query_tokens)
            for token in alias_tokens
        ]
        if min(forward + reverse) < 80.0:
            return False
    return True


def load_mesh_candidates(path: Path) -> list[Candidate]:
    rows: list[Candidate] = []
    for _event, elem in ET.iterparse(path, events=("end",)):
        if elem.tag != "DescriptorRecord":
            continue
        ui_node = elem.find("./DescriptorUI")
        name_node = elem.find("./DescriptorName/String")
        if ui_node is None or name_node is None or not ui_node.text or not name_node.text:
            elem.clear()
            continue
        code = ui_node.text.strip()
        name = name_node.text.strip()
        aliases = [name]
        aliases.extend(
            node.text.strip()
            for node in elem.findall(".//TermList/Term/String")
            if node.text
        )
        rows.extend(Candidate(alias, code, name) for alias in aliases)
        elem.clear()
    return rows


def load_meddra_candidates(root: Path) -> list[Candidate]:
    pt_by_code: dict[str, tuple[str, str]] = {}
    for row in read_dollar_file(root / "pt.asc"):
        if len(row) >= 4:
            pt_by_code[row[0]] = (row[1], row[3])
    soc_by_code = {
        row[0]: row[1]
        for row in read_dollar_file(root / "soc.asc")
        if len(row) >= 2
    }
    rows = [
        Candidate(name, code, name, soc_code, soc_by_code.get(soc_code))
        for code, (name, soc_code) in pt_by_code.items()
    ]
    for row in read_dollar_file(root / "llt.asc"):
        if len(row) < 10 or row[9].upper() != "Y" or row[2] not in pt_by_code:
            continue
        pt_name, soc_code = pt_by_code[row[2]]
        rows.append(Candidate(row[1], row[2], pt_name, soc_code, soc_by_code.get(soc_code)))
    return rows


def load_rxnorm_candidates(conn: sqlite3.Connection) -> list[Candidate]:
    rows: list[Candidate] = []
    for query_name, code, name, ingredient_json in conn.execute("""
        SELECT query_name,source_rxcui,source_name,ingredient_json
        FROM rxnorm_cache
        WHERE mapping_status='mapped'
          AND source_rxcui IS NOT NULL
          AND source_name IS NOT NULL
    """):
        try:
            ingredients = json.loads(ingredient_json or "[]")
        except json.JSONDecodeError:
            ingredients = []
        unique_ingredients = {
            ingredient.get("rxcui"): ingredient.get("name")
            for ingredient in ingredients
            if ingredient.get("rxcui") and ingredient.get("name")
        }
        if len(unique_ingredients) == 1:
            ingredient_code, ingredient_name = next(iter(unique_ingredients.items()))
            rows.append(Candidate(query_name, ingredient_code, ingredient_name))
            rows.append(Candidate(name, ingredient_code, ingredient_name))
        else:
            rows.append(Candidate(query_name, code, name))
            rows.append(Candidate(name, code, name))
        for ingredient_code, ingredient_name in unique_ingredients.items():
            rows.append(Candidate(ingredient_name, ingredient_code, ingredient_name))
    return rows


def source_terms(conn: sqlite3.Connection, terminology: str) -> list[tuple[str, str, str, int]]:
    if terminology == "mesh":
        sql = """
          SELECT condition_norm,MIN(condition_original),mapping_status,COUNT(*)
          FROM conditions
          WHERE mapping_status IN ('unmapped','ambiguous')
            AND condition_norm IS NOT NULL
          GROUP BY condition_norm,mapping_status
          ORDER BY condition_norm
        """
    elif terminology == "meddra":
        sql = """
          SELECT lower(trim(event_name_original)),MIN(event_name_original),mapping_status,COUNT(*)
          FROM ae_terms
          WHERE mapping_status IN ('unmapped','ambiguous')
            AND event_name_original IS NOT NULL
          GROUP BY lower(trim(event_name_original)),mapping_status
          ORDER BY lower(trim(event_name_original))
        """
    elif terminology == "rxnorm":
        sql = """
          SELECT query_key,query_name,mapping_status,1
          FROM rxnorm_cache
          WHERE mapping_status IN ('unmapped','ambiguous')
          ORDER BY query_key
        """
    else:
        raise ValueError(terminology)
    return list(conn.execute(sql))


def write_mappings(
    output: Path,
    rows: list[tuple],
    metadata: dict[str, object],
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    conn = sqlite3.connect(output)
    conn.executescript(SCHEMA)
    conn.executemany("""
      INSERT INTO semantic_enhancement_mappings (
        terminology,source_table,source_key,original_term,original_mapping_status,
        source_row_count,selected_code,selected_name,selected_aux_code,selected_aux_name,
        matched_alias,similarity_score,selection_method,candidate_count,
        terminology_version,validation_status
      ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'not_reviewed')
    """, rows)
    conn.executemany(
        "INSERT INTO semantic_enhancement_run(key,value) VALUES (?,?)",
        [(key, json.dumps(value, ensure_ascii=False)) for key, value in sorted(metadata.items())],
    )
    conn.commit()
    conn.execute("PRAGMA optimize")
    conn.close()


def export_csv(path: Path, rows: list[tuple]) -> None:
    fields = [
        "terminology", "source_table", "source_key", "original_term",
        "original_mapping_status", "source_row_count", "selected_code", "selected_name",
        "selected_aux_code", "selected_aux_name", "matched_alias", "similarity_score",
        "selection_method", "candidate_count", "terminology_version",
    ]
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(fields)
        writer.writerows(rows)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    parser.add_argument("--threshold", type=float, default=85.0)
    parser.add_argument(
        "--domains", nargs="+", choices=("mesh", "meddra", "rxnorm"),
        default=("mesh", "meddra", "rxnorm"),
    )
    parser.add_argument(
        "--output", default="data/ctg_safety_20240324_semantic_enhancement.sqlite"
    )
    args = parser.parse_args()
    config = load_config(args.config)
    base_db = Path(config["database"])
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    source = sqlite3.connect(f"file:{base_db.resolve()}?mode=ro&immutable=1", uri=True)

    mesh_path = Path(config["mesh_descriptor_xml"])
    if not mesh_path.is_absolute():
        mesh_path = ROOT / mesh_path
    meddra_root = Path(config["meddra_root"])
    versions = {
        "mesh": str(config["mesh_version"]),
        "meddra": str(config["meddra_version"]),
        "rxnorm": source.execute(
            "SELECT value FROM build_metadata WHERE key='rxnorm_api_version'"
        ).fetchone()[0],
    }
    source_tables = {
        "mesh": "conditions",
        "meddra": "ae_terms",
        "rxnorm": "rxnorm_cache",
    }
    loaders = {
        "mesh": lambda: load_mesh_candidates(mesh_path),
        "meddra": lambda: load_meddra_candidates(meddra_root),
        "rxnorm": lambda: load_rxnorm_candidates(source),
    }

    all_rows: list[tuple] = []
    summary: dict[str, dict[str, object]] = {}
    started = time.time()
    for domain in args.domains:
        domain_started = time.time()
        terms = source_terms(source, domain)
        print(f"{domain}: source terms={len(terms):,}", flush=True)
        candidates = loaders[domain]()
        print(f"{domain}: candidate aliases={len(candidates):,}", flush=True)
        index = CandidateIndex(candidates)
        mapped_terms = 0
        mapped_source_rows = 0
        score_counts: Counter[str] = Counter()
        for position, (source_key, original_term, original_status, row_count) in enumerate(terms, 1):
            result = index.best(
                original_term,
                args.threshold,
                allow_contained_alias=domain == "rxnorm",
            )
            if result:
                item, score, candidate_count = result
                all_rows.append((
                    domain, source_tables[domain], source_key, original_term, original_status,
                    row_count, item.code, item.name, item.aux_code, item.aux_name, item.alias,
                    round(score, 3), f"rapidfuzz_global_or_token_sort_guarded_top1_cutoff_{args.threshold:g}",
                    candidate_count, versions[domain],
                ))
                mapped_terms += 1
                mapped_source_rows += row_count
                score_counts[f"{int(score // 5) * 5:02d}-{min(100, int(score // 5) * 5 + 4):02d}"] += 1
            if position % 1_000 == 0:
                print(f"{domain}: processed={position:,}/{len(terms):,}", flush=True)
        summary[domain] = {
            "eligible_unique_terms": len(terms),
            "enhanced_unique_terms": mapped_terms,
            "enhanced_unique_term_rate": mapped_terms / len(terms) if terms else None,
            "eligible_source_rows": sum(row[3] for row in terms),
            "enhanced_source_rows": mapped_source_rows,
            "enhanced_source_row_rate": mapped_source_rows / sum(row[3] for row in terms) if terms else None,
            "candidate_aliases": len(index.items),
            "threshold": args.threshold,
            "score_distribution": dict(sorted(score_counts.items())),
            "elapsed_seconds": round(time.time() - domain_started, 3),
        }
        print(json.dumps({domain: summary[domain]}, ensure_ascii=False), flush=True)

    source.close()
    metadata = {
        "base_database": str(base_db),
        "base_database_sha256": sha256(base_db),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "algorithm_version": "semantic_top1_v1.3.0",
        "threshold": args.threshold,
        "tie_break": "similarity_desc,concept_code_asc,preferred_name_asc,alias_asc",
        "domains": list(args.domains),
        "summary": summary,
        "elapsed_seconds": round(time.time() - started, 3),
    }
    write_mappings(output, all_rows, metadata)
    csv_path = output.with_suffix(".csv.gz")
    export_csv(csv_path, all_rows)
    manifest = {
        **metadata,
        "files": [
            {"path": str(output), "bytes": output.stat().st_size, "sha256": sha256(output)},
            {"path": str(csv_path), "bytes": csv_path.stat().st_size, "sha256": sha256(csv_path)},
        ],
    }
    manifest_path = output.with_suffix(".manifest.json")
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
