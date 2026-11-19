"""rank_hits：阈值、去重、排序、截断。不连 Chroma。"""

from app.services.kb_ranking import rank_hits


def test_rank_hits_filters_dedupes_and_truncates():
    hits = rank_hits(
        [
            {"source": "a.md", "score": 0.49, "content": "low"},
            {"source": "b.md", "score": 0.8126, "content": "b-low"},
            {"source": "b.md", "score": 0.9012, "content": "b-high"},
            {"source": "c.md", "score": 0.7, "content": "c"},
            {"source": "", "score": 0.99, "content": "drop"},
            {"source": "d.md", "score": None, "content": "drop"},
        ],
        top_k=2,
    )
    assert hits == [
        {"source": "b.md", "score": 0.901, "content": "b-high"},
        {"source": "c.md", "score": 0.7, "content": "c"},
    ]


def test_rank_hits_empty():
    assert rank_hits([]) == []
