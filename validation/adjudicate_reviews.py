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
            row = json.loads(line)
            rows[row["record_id"]] = row
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--review-a", type=Path, required=True)
    parser.add_argument("--review-b", type=Path, required=True)
    parser.add_argument("--adjudication", type=Path, required=True)
    args = parser.parse_args()
    a, b, final = map(read_jsonl, (args.review_a, args.review_b, args.adjudication))
    ids = sorted(set(a) & set(b))
    disagreements = [key for key in ids if a[key].get("decision") != b[key].get("decision")]
    missing_final = [key for key in disagreements if key not in final]
    print(json.dumps({
        "records_reviewed_by_both": len(ids),
        "reviewer_disagreements": len(disagreements),
        "disagreements_without_adjudication": len(missing_final),
    }, indent=2))
    if missing_final:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
