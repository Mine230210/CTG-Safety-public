"""Compare two independent AI reviews and apply a supplied adjudication file.

Inputs are JSONL files keyed by ``record_id``. This script contains no sampled
terminology and can therefore be shared without redistributing MedDRA content.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def read_jsonl(path: Path) -> dict[str, dict]:
    rows = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            key = str(row["record_id"])
            if key in rows:
                raise ValueError("Duplicate record ID in a review file")
            rows[key] = row
    return rows


def judgment(row):
    value = row.get("verdict") or row.get("decision")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing verdict or decision")
    return value.strip().casefold()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--review-a", type=Path, required=True)
    parser.add_argument("--review-b", type=Path, required=True)
    parser.add_argument("--adjudication", type=Path, required=True)
    args = parser.parse_args()
    a, b, final = map(read_jsonl, (args.review_a, args.review_b, args.adjudication))
    if a.keys() != b.keys() or not a:
        raise SystemExit("The two AI review files must cover the same nonempty sample")
    if final.keys() - a.keys():
        raise SystemExit("Manual adjudication contains unexpected record IDs")
    disagreements = sum(judgment(a[key]) != judgment(b[key]) for key in a)
    manual_count = sum(bool(judgment(row)) for row in final.values())
    missing_final = len(a) - manual_count
    print(json.dumps({
        "records_reviewed_by_both": len(a),
        "reviewer_disagreements": disagreements,
        "records_manually_adjudicated": manual_count,
        "records_without_manual_adjudication": missing_final,
    }, indent=2))
    if missing_final:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
