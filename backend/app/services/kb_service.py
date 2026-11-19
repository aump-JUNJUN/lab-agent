import logging

from pydoc import doc
from typing import final
from chromadb.api.models.Collection import Collection
from chromadb.utils import embedding_functions
import chromadb
from app.config import BASE_DIR
from app.services.kb_ranking import KB_DEFAULT_TOP_K, KB_MIN_SCORE, rank_hits

logger = logging.getLogger(__name__)

KB_DIR = BASE_DIR / "data" / "kb"
CHROMA_DIR = BASE_DIR / "data" / "chroma"
EMBEDDING_MODEL_NAME = "BAAI/bge-small-zh-v1.5"

_collection = None

_embedding_fn = None


def get_embedding_fn():
    global _embedding_fn
    if _embedding_fn is not None:
        return _embedding_fn
    _embedding_fn = embedding_functions.SentenceTransformerEmbeddingFunction(
        model_name=EMBEDDING_MODEL_NAME
    )
    return _embedding_fn


def get_collcetion() -> Collection:
    """向量库的初始化"""
    global _collection
    if _collection is not None:
        return _collection
    KB_DIR.mkdir(parents=True, exist_ok=True)
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    col = client.get_or_create_collection(
        name="lab_kb", embedding_function=get_embedding_fn()
    )
    if col.count() == 0:
        ids = []
        docs = []
        metas = []
        for path in sorted(KB_DIR.glob("*.md")):
            text = path.read_text(encoding="UTF-8").strip()
            if not text:
                continue
            docs.append(text)
            ids.append(path.stem)
            metas.append({"source": path.name})
        if docs:
            col.add(ids=ids, documents=docs, metadatas=metas)
    _collection = col
    return col


def warmup():
    """启动的时候初始化向量库  启动预热"""
    col = get_collcetion()
    if col.count() > 0:
        col.query(query_texts=["预热"], n_results=1)



def search_hits(query: str, top_k: int = KB_DEFAULT_TOP_K) -> list[dict]:
    """返回 [{source, score, content}]，按 score 降序，最多 top_k 条。"""
    cleaned = (query or "").strip()
    if not cleaned:
        return []

    col = get_collcetion()
    total = col.count()
    if total == 0:
        return []

    n = min(top_k * 2, total)
    res = col.query(query_texts=[cleaned], n_results=n)

    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    distances = (res.get("distances") or [[]])[0]

    candidates = [
        {
            "source": (meta or {}).get("source") or "",
            "score": 1 / (1 + dist),
            "content": doc,
        }
        for doc, meta, dist in zip(docs, metas, distances)
    ]
    return rank_hits(candidates, top_k=top_k, min_score=KB_MIN_SCORE)


