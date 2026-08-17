from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from src.common import clean_text, connect_db, load_config, norm_key


SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_rxnorm_cache (
  query_key TEXT PRIMARY KEY,
  query_name TEXT NOT NULL,
  source_rxcui TEXT,
  source_name TEXT,
  source_tty TEXT,
  ingredient_json TEXT NOT NULL,
  candidate_rxcuis_json TEXT NOT NULL,
  candidate_count INTEGER,
  mapping_method TEXT NOT NULL,
  mapping_status TEXT NOT NULL,
  error_message TEXT,
  queried_at TEXT NOT NULL,
  cache_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_component_rxnorm (
  llm_component_id INTEGER PRIMARY KEY REFERENCES llm_regimen_components(llm_component_id),
  is_rxnorm_applicable INTEGER NOT NULL,
  query_source TEXT,
  query_term TEXT,
  query_key TEXT,
  source_rxcui TEXT,
  source_name TEXT,
  source_tty TEXT,
  ingredient_json TEXT,
  candidate_rxcuis_json TEXT,
  candidate_count INTEGER,
  mapping_method TEXT NOT NULL,
  mapping_status TEXT NOT NULL,
  rxnorm_version TEXT,
  legacy_cui TEXT,
  concordance_status TEXT NOT NULL,
  error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_component_rxnorm_rxcui
  ON llm_component_rxnorm(source_rxcui);
CREATE INDEX IF NOT EXISTS idx_llm_component_rxnorm_status
  ON llm_component_rxnorm(mapping_status);
"""

BASE = "https://rxnav.nlm.nih.gov/REST"
_rate_lock = threading.Lock()
_last_request = 0.0


def meaningful(value: object) -> bool:
    return value is not None and str(value).strip().casefold() not in {
        "", "none", "null", "n/a", "na", "unknown", "unmapped", "not specified",
    }


def get_json(url: str, min_interval: float = 0.06) -> dict:
    global _last_request
    with _rate_lock:
        delay = min_interval - (time.monotonic() - _last_request)
        if delay > 0:
            time.sleep(delay)
        _last_request = time.monotonic()
    request = urllib.request.Request(
        url, headers={"User-Agent": "CTG-Safety-legacy-LLM-migration/0.1"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def map_name(name: str) -> tuple:
    key = norm_key(name)
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        query = urllib.parse.urlencode({"name": name})
        result = get_json(f"{BASE}/rxcui.json?{query}")
        ids = list(dict.fromkeys(result.get("idGroup", {}).get("rxnormId", []) or []))
        candidates_json = json.dumps(ids, ensure_ascii=False)
        if not ids:
            return (
                key, name, None, None, None, "[]", candidates_json, 0,
                "rxnorm_name_lookup", "unmapped", None, now, "live_api",
            )
        if len(ids) != 1:
            return (
                key, name, None, None, None, "[]", candidates_json, len(ids),
                "rxnorm_name_lookup", "ambiguous", None, now, "live_api",
            )
        rxcui = ids[0]
        props = get_json(
            f"{BASE}/rxcui/{urllib.parse.quote(rxcui)}/properties.json"
        ).get("properties", {})
        source_name = props.get("name")
        tty = props.get("tty")
        related = get_json(
            f"{BASE}/rxcui/{urllib.parse.quote(rxcui)}/related.json?tty=IN+MIN+PIN"
        )
        ingredients = []
        for group in related.get("relatedGroup", {}).get("conceptGroup", []) or []:
            for concept in group.get("conceptProperties", []) or []:
                ingredients.append(
                    {
                        "rxcui": concept.get("rxcui"),
                        "name": concept.get("name"),
                        "tty": concept.get("tty"),
                    }
                )
        if tty in {"IN", "MIN", "PIN"}:
            ingredients.append({"rxcui": rxcui, "name": source_name, "tty": tty})
        ingredients = [dict(item) for item in {tuple(sorted(x.items())) for x in ingredients}]
        ingredients.sort(key=lambda item: (item.get("tty") or "", item.get("name") or ""))
        return (
            key, name, rxcui, source_name, tty,
            json.dumps(ingredients, ensure_ascii=False), candidates_json, 1,
            "rxnorm_name_lookup", "mapped", None, now, "live_api",
        )
    except Exception as exc:
        return (
            key, name, None, None, None, "[]", "[]", None,
            "rxnorm_name_lookup", "error", clean_text(str(exc))[:1000], now, "live_api",
        )


def concordance(legacy_cui: str | None, new_rxcui: str | None, applicable: bool) -> str:
    if not applicable:
        return "not_applicable"
    legacy_valid = meaningful(legacy_cui)
    new_valid = meaningful(new_rxcui)
    if legacy_valid and new_valid:
        return "exact_match" if str(legacy_cui).strip() == str(new_rxcui).strip() else "different"
    if legacy_valid:
        return "legacy_only"
    if new_valid:
        return "newly_mapped"
    return "both_unmapped"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    config = load_config(args.config)
    conn = connect_db(config["database"])
    conn.executescript(SCHEMA)
    applicable_types = {norm_key(value) for value in config["rxnorm_applicable_types"]}

    component_rows = conn.execute(
        """SELECT llm_component_id,component_type_norm,name_original,
        standard_name_legacy,legacy_cui FROM llm_regimen_components
        ORDER BY llm_component_id"""
    ).fetchall()
    queries: dict[int, tuple[bool, str | None, str | None, str | None, str | None]] = {}
    needed_names: dict[str, str] = {}
    for component_id, component_type, name, standard_name, legacy_cui in component_rows:
        applicable = component_type in applicable_types
        if meaningful(standard_name):
            query_source, query_term = "standard_name_legacy", str(standard_name).strip()
        elif meaningful(name):
            query_source, query_term = "name_original", str(name).strip()
        else:
            query_source, query_term = None, None
        key = norm_key(query_term)
        queries[component_id] = (applicable, query_source, query_term, key, legacy_cui)
        if applicable and key and key not in needed_names:
            needed_names[key] = query_term

    existing_cache = {row[0] for row in conn.execute(
        "SELECT query_key FROM llm_rxnorm_cache WHERE mapping_status<>'error'"
    )}
    base_columns = {row[1] for row in conn.execute("PRAGMA table_info(rxnorm_cache)")}
    seeded = 0
    if base_columns:
        for row in conn.execute(
            """SELECT query_key,query_name,source_rxcui,source_name,source_tty,
            ingredient_json,candidate_count,mapping_method,mapping_status,error_message,
            queried_at FROM rxnorm_cache WHERE mapping_status<>'error'"""
        ):
            key = row[0]
            if key not in needed_names or key in existing_cache:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO llm_rxnorm_cache
                (query_key,query_name,source_rxcui,source_name,source_tty,ingredient_json,
                 candidate_rxcuis_json,candidate_count,mapping_method,mapping_status,
                 error_message,queried_at,cache_source)
                VALUES (?,?,?,?,?,?,?, ?,?,?,?,?,?)""",
                (
                    row[0], row[1], row[2], row[3], row[4], row[5] or "[]",
                    "[]", row[6], row[7], row[8], row[9], row[10],
                    "protocol_rxnorm_cache",
                ),
            )
            seeded += 1
    conn.commit()
    cached = {
        row[0] for row in conn.execute(
            "SELECT query_key FROM llm_rxnorm_cache WHERE mapping_status<>'error'"
        )
    }
    names = [needed_names[key] for key in sorted(needed_names) if key not in cached]
    if args.limit is not None:
        names = names[: args.limit]
    print(
        f"applicable_components={sum(1 for value in queries.values() if value[0]):,} "
        f"unique_queries={len(needed_names):,} seeded={seeded:,} live_queries={len(names):,}",
        flush=True,
    )
    workers = args.workers or int(config.get("rxnorm_workers", 8))
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(map_name, name): name for name in names}
        for future in as_completed(futures):
            conn.execute(
                """INSERT OR REPLACE INTO llm_rxnorm_cache
                (query_key,query_name,source_rxcui,source_name,source_tty,ingredient_json,
                 candidate_rxcuis_json,candidate_count,mapping_method,mapping_status,
                 error_message,queried_at,cache_source)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                future.result(),
            )
            completed += 1
            if completed % 100 == 0:
                conn.commit()
                print(f"completed={completed:,}/{len(names):,}", flush=True)
    conn.commit()
    cache = {
        row[0]: row[1:]
        for row in conn.execute(
            """SELECT query_key,source_rxcui,source_name,source_tty,ingredient_json,
            candidate_rxcuis_json,candidate_count,mapping_method,mapping_status,error_message
            FROM llm_rxnorm_cache"""
        )
    }
    version_row = conn.execute(
        "SELECT value FROM build_metadata WHERE key='rxnorm_api_version'"
    ).fetchone()
    version = version_row[0] if version_row else None
    if names:
        try:
            version = get_json(f"{BASE}/version.json").get("version") or version
        except Exception:
            pass

    conn.execute("DELETE FROM llm_component_rxnorm")
    mapped_rows = []
    for component_id, (applicable, query_source, query_term, key, legacy_cui) in queries.items():
        if not applicable:
            mapped_rows.append(
                (
                    component_id, 0, query_source, query_term, key,
                    None, None, None, "[]", "[]", None,
                    "not_applicable_component_type", "not_applicable", version,
                    legacy_cui, "not_applicable", None,
                )
            )
            continue
        if not key:
            mapped_rows.append(
                (
                    component_id, 1, query_source, query_term, key,
                    None, None, None, "[]", "[]", None,
                    "missing_query_term", "unmapped", version,
                    legacy_cui, concordance(legacy_cui, None, True), None,
                )
            )
            continue
        values = cache.get(key)
        if values is None:
            mapped_rows.append(
                (
                    component_id, 1, query_source, query_term, key,
                    None, None, None, "[]", "[]", None,
                    "not_queried", "not_attempted", version,
                    legacy_cui, concordance(legacy_cui, None, True), None,
                )
            )
            continue
        (
            rxcui, source_name, tty, ingredient_json, candidates_json,
            candidate_count, method, status, error,
        ) = values
        mapped_rows.append(
            (
                component_id, 1, query_source, query_term, key,
                rxcui, source_name, tty, ingredient_json, candidates_json,
                candidate_count, method, status, version, legacy_cui,
                concordance(legacy_cui, rxcui, True), error,
            )
        )
    conn.executemany(
        """INSERT INTO llm_component_rxnorm
        (llm_component_id,is_rxnorm_applicable,query_source,query_term,query_key,
         source_rxcui,source_name,source_tty,ingredient_json,candidate_rxcuis_json,
         candidate_count,mapping_method,mapping_status,rxnorm_version,legacy_cui,
         concordance_status,error_message)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        mapped_rows,
    )
    metadata = {
        "llm_rxnorm_standardizer_version": "0.1.0",
        "llm_rxnorm_version": str(version),
        "llm_rxnorm_applicable_types": json.dumps(sorted(applicable_types), ensure_ascii=False),
        "llm_rxnorm_standardization_completed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    conn.executemany(
        "INSERT OR REPLACE INTO llm_build_metadata VALUES (?,?)", metadata.items()
    )
    conn.commit()
    result = {
        "components": len(component_rows),
        "applicable_components": sum(1 for value in queries.values() if value[0]),
        "unique_queries": len(needed_names),
        "seeded_queries": seeded,
        "live_queries_this_run": len(names),
        "cache_status": dict(conn.execute(
            "SELECT mapping_status,COUNT(*) FROM llm_rxnorm_cache GROUP BY mapping_status"
        )),
        "component_status": dict(conn.execute(
            "SELECT mapping_status,COUNT(*) FROM llm_component_rxnorm GROUP BY mapping_status"
        )),
        "concordance": dict(conn.execute(
            "SELECT concordance_status,COUNT(*) FROM llm_component_rxnorm GROUP BY concordance_status"
        )),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
