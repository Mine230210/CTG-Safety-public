"""Quality checks for semantic terminology mappings without exporting terms."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    connection = sqlite3.connect(f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True)
    checks = {
        "duplicate_mapping_units": connection.execute("""
            SELECT COUNT(*) FROM (
              SELECT terminology, source_key, COUNT(*) n
              FROM semantic_enhancement_mappings
              GROUP BY terminology, source_key HAVING n>1
            )
        """).fetchone()[0],
        "missing_required_values": connection.execute("""
            SELECT COUNT(*) FROM semantic_enhancement_mappings
            WHERE selected_code IS NULL OR trim(selected_code)=''
               OR selected_name IS NULL OR trim(selected_name)=''
               OR original_term IS NULL OR trim(original_term)=''
        """).fetchone()[0],
        "score_out_of_range": connection.execute("""
            SELECT COUNT(*) FROM semantic_enhancement_mappings
            WHERE similarity_score < 85 OR similarity_score > 100
        """).fetchone()[0],
    }
    summary = [dict(zip(("terminology", "mappings", "minimum", "mean", "maximum"), row))
               for row in connection.execute("""
                 SELECT terminology, COUNT(*), MIN(similarity_score),
                        AVG(similarity_score), MAX(similarity_score)
                 FROM semantic_enhancement_mappings GROUP BY terminology
               """)]
    connection.close()
    passed = not any(checks.values())
    print(json.dumps({"status": "PASS" if passed else "FAIL", "checks": checks, "summary": summary}, indent=2))
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
