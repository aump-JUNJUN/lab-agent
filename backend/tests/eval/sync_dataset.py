"""把本地 cases.jsonl 同步到 LangSmith 数据集（按 inputs.id 对齐）。"""

from __future__ import annotations

import json
from pathlib import Path

from langsmith import Client

DATASET_NAME = "lab-agent-l3-v2"
CASES = Path(__file__).with_name("cases.jsonl")


def load_cases() -> list[dict]:
    return [
        json.loads(line)
        for line in CASES.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def main() -> int:
    cases = load_cases()
    local = {case["inputs"]["id"]: case for case in cases}
    client = Client()
    datasets = list(client.list_datasets(dataset_name=DATASET_NAME))

    if not datasets:
        dataset = client.create_dataset(
            dataset_name=DATASET_NAME, description="L4 评测集"
        )
        client.create_examples(
            dataset_id=dataset.id,
            examples=[
                {
                    "inputs": case["inputs"],
                    "outputs": case["outputs"],
                    "metadata": {"id": case["inputs"]["id"]},
                }
                for case in cases
            ],
        )
        print(f"created {DATASET_NAME}: {len(cases)}")
        return 0

    remote = {
        example.inputs.get("id"): example
        for example in client.list_examples(dataset_name=DATASET_NAME)
    }
    missing = sorted(set(local) - set(remote))
    extra = sorted(set(remote) - set(local))
    if missing or extra:
        print(f"id 不一致 missing={missing} extra={extra}")
        return 1

    changed = 0
    for case_id, case in local.items():
        example = remote[case_id]
        if example.inputs != case["inputs"] or (example.outputs or {}) != case["outputs"]:
            client.update_example(
                example.id,
                inputs=case["inputs"],
                outputs=case["outputs"],
            )
            changed += 1
    print(f"{DATASET_NAME}: updated {changed}, total {len(local)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
