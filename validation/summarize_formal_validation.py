from __future__ import annotations

import argparse
import json
from pathlib import Path

from validation.common import result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=Path("validation/formal_results.json"))
    args = parser.parse_args()
    raw = json.loads(args.input.read_text(encoding="utf-8"))
    summary = {
        "xml_extraction": result(raw["xml_extraction"]["acceptable"], raw["xml_extraction"]["sample"]),
        "results_arm_linkage": result(raw["results_arm_linkage"]["acceptable"], raw["results_arm_linkage"]["sample"]),
        "strict_mapping": result(raw["terminology"]["strict_mapping"]["acceptable"], raw["terminology"]["strict_mapping"]["sample"]),
        "semantic_enhancement": result(raw["terminology"]["semantic_enhancement"]["acceptable"], raw["terminology"]["semantic_enhancement"]["sample"]),
        "unmapped_decisions": result(raw["terminology"]["unmapped_decisions"]["acceptable"], raw["terminology"]["unmapped_decisions"]["sample"]),
        "llm_regimen_usability": result(raw["llm_regimen"]["usable"], raw["llm_regimen"]["sample"]),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
