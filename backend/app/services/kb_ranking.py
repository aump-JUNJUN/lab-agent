"""知识库命中排序。不依赖 Chroma，方便单测。"""

KB_MIN_SCORE = 0.5
KB_DEFAULT_TOP_K = 2


def rank_hits(
    candidates: list[dict],
    *,
    top_k: int = KB_DEFAULT_TOP_K,
    min_score: float = KB_MIN_SCORE,
) -> list[dict]:
    """按 source 去重、过滤最低分、按原始分数降序、截断 top_k。"""
    best: dict[str, tuple[float, str]] = {}
    for item in candidates:
        source = item.get("source") or ""
        content = item.get("content")
        score = item.get("score")
        if not source or content is None or score is None:
            continue
        if score < min_score:
            continue
        prev = best.get(source)
        if prev is None or score > prev[0]:
            best[source] = (score, content)

    ordered = sorted(best.items(), key=lambda pair: pair[1][0], reverse=True)
    return [
        {"source": source, "score": round(score, 3), "content": content}
        for source, (score, content) in ordered[:top_k]
    ]
