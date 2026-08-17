from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from pathlib import Path

from src.common import connect_db, load_config, norm_key


SCHEMA = """
CREATE TABLE IF NOT EXISTS rxnorm_cache (
  query_key TEXT PRIMARY KEY,
  query_name TEXT NOT NULL,
  source_rxcui TEXT,
  source_name TEXT,
  source_tty TEXT,
  ingredient_json TEXT,
  mapping_method TEXT NOT NULL,
  mapping_status TEXT NOT NULL,
  candidate_count INTEGER,
  error_message TEXT,
  queried_at TEXT NOT NULL,
  cache_source TEXT
);
"""


BASE = "https://rxnav.nlm.nih.gov/REST"
_rate_lock = threading.Lock()
_last_request = 0.0


def get_json(url: str, min_interval: float = 0.06) -> dict:
    global _last_request
    with _rate_lock:
        delay = min_interval - (time.monotonic() - _last_request)
        if delay > 0:
            time.sleep(delay)
        _last_request = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": "CTG-Safety-research-dataset/0.1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def map_name(name: str) -> tuple:
    key = norm_key(name)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        query = urllib.parse.urlencode({"name": name})
        result = get_json(f"{BASE}/rxcui.json?{query}")
        ids = list(dict.fromkeys(result.get("idGroup", {}).get("rxnormId", []) or []))
        if not ids:
            return key, name, None, None, None, "[]", "rxnorm_name_lookup", "unmapped", 0, None, now, "live_api"
        if len(ids) != 1:
            return key, name, None, None, None, "[]", "rxnorm_name_lookup", "ambiguous", len(ids), None, now, "live_api"
        rxcui = ids[0]
        props = get_json(f"{BASE}/rxcui/{urllib.parse.quote(rxcui)}/properties.json").get("properties", {})
        source_name = props.get("name")
        tty = props.get("tty")
        related = get_json(f"{BASE}/rxcui/{urllib.parse.quote(rxcui)}/related.json?tty=IN+MIN+PIN")
        ingredients = []
        for group in related.get("relatedGroup", {}).get("conceptGroup", []) or []:
            for concept in group.get("conceptProperties", []) or []:
                ingredients.append({
                    "rxcui": concept.get("rxcui"),
                    "name": concept.get("name"),
                    "tty": concept.get("tty"),
                })
        if tty in {"IN", "MIN", "PIN"}:
            ingredients.append({"rxcui": rxcui, "name": source_name, "tty": tty})
        ingredients = [dict(item) for item in {tuple(sorted(x.items())) for x in ingredients}]
        ingredients.sort(key=lambda x: (x.get("tty") or "", x.get("name") or ""))
        return (key, name, rxcui, source_name, tty, json.dumps(ingredients, ensure_ascii=False),
                "rxnorm_name_lookup", "mapped", 1, None, now, "live_api")
    except Exception as exc:
        return key, name, None, None, None, "[]", "rxnorm_name_lookup", "error", None, str(exc)[:1000], now, "live_api"


def seed_cache(conn, config: dict, needed_keys: set[str]) -> str | None:
    seed_value = config.get("rxnorm_seed_database")
    if not seed_value:
        return None
    seed_path = Path(seed_value)
    if not seed_path.is_absolute():
        seed_path = Path(config["_project_root"]) / seed_path
    if not seed_path.is_file():
        raise SystemExit(f"RxNorm seed database not found: {seed_path}")
    seed = sqlite3.connect(f"file:{seed_path.resolve()}?mode=ro&immutable=1", uri=True)
    columns = {row[1] for row in seed.execute("PRAGMA table_info(rxnorm_cache)")}
    if not columns:
        raise SystemExit(f"RxNorm cache table absent from seed: {seed_path}")
    rows = seed.execute("""SELECT query_key,query_name,source_rxcui,source_name,source_tty,
      ingredient_json,mapping_method,mapping_status,candidate_count,error_message,queried_at
      FROM rxnorm_cache WHERE mapping_status<>'error'""")
    inserted = 0
    for row in rows:
        if row[0] not in needed_keys:
            continue
        conn.execute(
            """INSERT OR IGNORE INTO rxnorm_cache
            (query_key,query_name,source_rxcui,source_name,source_tty,ingredient_json,
             mapping_method,mapping_status,candidate_count,error_message,queried_at,cache_source)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(row) + (f"seed:{seed_path}",),
        )
        inserted += 1
        if inserted % 5_000 == 0:
            conn.commit()
    version_row = seed.execute(
        "SELECT value FROM build_metadata WHERE key='rxnorm_api_version'"
    ).fetchone()
    seed.close()
    conn.commit()
    conn.execute(
        "INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
        ("rxnorm_seed_database", str(seed_path)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
        ("rxnorm_seed_rows_considered", str(inserted)),
    )
    seed_manifest = seed_path.parent / "release_manifest.json"
    if seed_manifest.is_file():
        manifest = json.loads(seed_manifest.read_text(encoding="utf-8"))
        database_hash = next(
            (item.get("sha256") for item in manifest.get("files", [])
             if item.get("table") == "sqlite_database"),
            None,
        )
        if database_hash:
            conn.execute(
                "INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
                ("rxnorm_seed_database_sha256", database_hash),
            )
    return version_row[0] if version_row else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config/build_config.json")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    config = load_config(args.config)
    conn = connect_db(config["database"])
    conn.executescript(SCHEMA)
    cache_columns = {row[1] for row in conn.execute("PRAGMA table_info(rxnorm_cache)")}
    if "cache_source" not in cache_columns:
        conn.execute("ALTER TABLE rxnorm_cache ADD COLUMN cache_source TEXT")
    needed_keys = {
        norm_key(name)
        for (name,) in conn.execute("""SELECT DISTINCT intervention_name
          FROM protocol_interventions
          WHERE lower(COALESCE(intervention_type,'')) IN ('drug','biological')
          AND intervention_name IS NOT NULL""")
        if norm_key(name)
    }
    seed_version = seed_cache(conn, config, needed_keys)
    existing_columns = {row[1] for row in conn.execute("PRAGMA table_info(protocol_interventions)")}
    for column, definition in (("rxnorm_source_tty", "TEXT"), ("rxnorm_version", "TEXT")):
        if column not in existing_columns:
            conn.execute(f"ALTER TABLE protocol_interventions ADD COLUMN {column} {definition}")
    conn.execute("""UPDATE protocol_interventions SET rxnorm_mapping_method='not_applicable',
      rxnorm_mapping_status='not_applicable' WHERE lower(COALESCE(intervention_type,''))
      NOT IN ('drug','biological')""")
    cached = {row[0] for row in conn.execute(
        "SELECT query_key FROM rxnorm_cache WHERE mapping_status<>'error'"
    )}
    names_by_key = {}
    for (name,) in conn.execute("""SELECT DISTINCT intervention_name FROM protocol_interventions
      WHERE lower(COALESCE(intervention_type,'')) IN ('drug','biological')
      AND intervention_name IS NOT NULL"""):
        key = norm_key(name)
        if key not in cached and key not in names_by_key:
            names_by_key[key] = name
    names = [names_by_key[key] for key in sorted(names_by_key)]
    if args.limit is not None:
        names = names[:args.limit]
    print(f"RxNorm queries to process: {len(names):,}", flush=True)
    version = seed_version
    if names:
        try:
            version = get_json(f"{BASE}/version.json").get("version") or version
        except Exception:
            pass
    if version:
        conn.execute("INSERT OR REPLACE INTO build_metadata VALUES (?,?)", ("rxnorm_api_version", str(version)))
    completed = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(map_name, name): name for name in names}
        for future in as_completed(futures):
            row = future.result()
            conn.execute("""INSERT OR REPLACE INTO rxnorm_cache
              (query_key,query_name,source_rxcui,source_name,source_tty,ingredient_json,
               mapping_method,mapping_status,candidate_count,error_message,queried_at,cache_source)
              VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", row)
            completed += 1
            if completed % 100 == 0:
                conn.commit()
                print(f"completed={completed:,}/{len(names):,}", flush=True)
    conn.commit()
    cache = {row[0]: row[1:] for row in conn.execute("""SELECT query_key,source_rxcui,source_name,
      source_tty,ingredient_json,mapping_method,mapping_status FROM rxnorm_cache""")}
    updates = []
    for intervention_id, name in conn.execute(
        "SELECT protocol_intervention_id,intervention_name FROM protocol_interventions"
    ):
        values = cache.get(norm_key(name))
        if values:
            updates.append(values + (version, intervention_id,))
    conn.executemany("""UPDATE protocol_interventions SET rxnorm_source_rxcui=?,rxnorm_source_name=?,
      rxnorm_source_tty=?,rxnorm_ingredient_json=?,rxnorm_mapping_method=?,rxnorm_mapping_status=?,
      rxnorm_version=?
      WHERE protocol_intervention_id=?""", updates)
    conn.execute("INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
                 ("rxnorm_standardization_completed_at", time.strftime("%Y-%m-%dT%H:%M:%S")))
    conn.execute("INSERT OR REPLACE INTO build_metadata VALUES (?,?)",
                 ("rxnorm_standardizer_version", "0.2.0-20240324"))
    conn.execute("""DELETE FROM terminology_summary
      WHERE domain='protocol_intervention_rxnorm'""")
    conn.execute("""INSERT INTO terminology_summary
      SELECT 'protocol_intervention_rxnorm',
      COALESCE(rxnorm_mapping_method,'missing'),COALESCE(rxnorm_mapping_status,'missing'),
      COUNT(DISTINCT intervention_name),COUNT(*)
      FROM protocol_interventions GROUP BY 2,3""")
    conn.commit()
    print(json.dumps(dict(conn.execute(
        "SELECT mapping_status,COUNT(*) FROM rxnorm_cache GROUP BY mapping_status"
    )), ensure_ascii=False, indent=2))
    conn.close()


if __name__ == "__main__":
    main()
