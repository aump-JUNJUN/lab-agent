"""显式重建知识库集合 lab_kb。

改过 backend/data/kb 下的文档后，先停后端再运行：

    python scripts/rebuild_kb.py

跑完必须重启后端，让 kb_service 重新加载集合。
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import chromadb

from app.services.kb_service import CHROMA_DIR, KB_DIR, get_embedding_fn


def main() -> int:
    docs = []
    ids = []
    metas = []
    for path in sorted(KB_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        docs.append(text)
        ids.append(path.stem)
        metas.append({"source": path.name})
    if not docs:
        print("FAIL: backend/data/kb 下没有可入库的文档")
        return 1

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    try:
        client.delete_collection("lab_kb")
    except Exception:
        pass
    collection = client.create_collection(
        name="lab_kb",
        embedding_function=get_embedding_fn(),
    )
    collection.add(ids=ids, documents=docs, metadatas=metas)
    print(f"rebuilt lab_kb count={len(ids)}")
    print("ids:", ", ".join(ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
