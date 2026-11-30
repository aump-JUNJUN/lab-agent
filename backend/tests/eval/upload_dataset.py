import json
from pathlib import Path
from langsmith import Client

DATASET_NAME = "lab-agent-l3-v3"
CASES = Path("tests/eval/cases.jsonl")

client = Client()
existing = list(client.list_datasets(dataset_name=DATASET_NAME))
if existing:
    raise SystemExit(f"数据集已存在：{DATASET_NAME}，换个名字或先删掉线上的")

ds = client.create_dataset(
    dataset_name=DATASET_NAME,
    description="L4.2 评测量准后的 17 题",
)
rows = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
client.create_examples(
    dataset_id=ds.id,
    examples=[
        {
            "inputs": row["inputs"],
            "outputs": row["outputs"],
            "metadata": {"id": row["inputs"].get("id")},
        }
        for row in rows
    ],
)
print(f"已上传 {len(rows)} 条到 {DATASET_NAME} id={ds.id}")
