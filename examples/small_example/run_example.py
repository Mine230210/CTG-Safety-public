from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from src.safety_claims.build_safety_claims import claim_sentence, effect_estimate


def main() -> None:
    path = Path(__file__).with_name("NCT00534248_reduced.xml")
    root = ET.parse(path).getroot()
    nct_id = root.findtext("./id_info/nct_id")
    condition = root.findtext("./condition") or "the registered condition"
    arms = {node.attrib["group_id"]: node.attrib for node in root.findall("./results_arms/arm")}
    event = root.find("./adverse_event")
    assert event is not None
    counts = {node.attrib["group_id"]: node.attrib for node in event.findall("./count")}
    active = next(key for key, arm in arms.items() if arm["role"] == "Experimental")
    placebo = next(key for key, arm in arms.items() if arm["role"] == "Placebo Comparator")
    a, n1 = int(counts[active]["affected"]), int(counts[active]["at_risk"])
    c, n0 = int(counts[placebo]["affected"]), int(counts[placebo]["at_risk"])
    effect = effect_estimate(a, n1, c, n0)
    claim = claim_sentence(condition, arms[active]["regimen"], event.attrib["name"], event.attrib["type"], a, n1, c, n0)
    print(json.dumps({
        "nct_id": nct_id,
        "results_arms": arms,
        "terminology_mapping_status": "unmapped in this licence-free example",
        "arm_pair": [active, placebo],
        "risk_ratio": effect["risk_ratio"],
        "ci_95": [effect["ci_lower"], effect["ci_upper"]],
        "risk_difference": effect["risk_difference"],
        "rd_ci_95": [effect["rd_ci_lower"], effect["rd_ci_upper"]],
        "p_value": effect["p_value"],
        "direction_label": effect["direction_label"],
        "claim": claim,
    }, indent=2))


if __name__ == "__main__":
    main()
