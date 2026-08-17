"""Submit regimen-structuring requests to an OpenAI-compatible endpoint.

The script writes raw JSON responses only. Import and validation are performed
by the adjacent scripts so model output is never trusted as database content
without schema checks.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path


def request_completion(endpoint: str, api_key: str, payload: dict) -> dict:
    request = urllib.request.Request(
        endpoint.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True, help="JSONL trial contexts")
    parser.add_argument("--output", type=Path, required=True, help="Raw response JSONL")
    parser.add_argument("--prompt", type=Path, default=Path("prompts/arm_regimen_prompt.md"))
    parser.add_argument("--model", default="deepseek/deepseek-chat")
    parser.add_argument("--endpoint", default=os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1"))
    parser.add_argument("--temperature", type=float, default=0.1)
    args = parser.parse_args()
    api_key = os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("Set LLM_API_KEY (or OPENAI_API_KEY) in the environment.")
    system_prompt = args.prompt.read_text(encoding="utf-8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.input.open(encoding="utf-8") as source, args.output.open("w", encoding="utf-8") as target:
        for line in source:
            record = json.loads(line)
            payload = {
                "model": args.model,
                "temperature": args.temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(record, ensure_ascii=False)},
                ],
            }
            response = request_completion(args.endpoint, api_key, payload)
            target.write(json.dumps({"input": record, "response": response}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
