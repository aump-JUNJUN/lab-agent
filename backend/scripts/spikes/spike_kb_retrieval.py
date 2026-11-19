"""L1.0 KB 检索预研：整篇 embedding 的命中率与分数分布。

只读：复用 `kb_service.get_collcetion()`，不改集合、不写产品代码。
在 backend 目录执行：

    python scripts/spikes/spike_kb_retrieval.py
    python scripts/spikes/spike_kb_retrieval.py --json

结果写入同目录 `KB_SPIKE_RESULTS.md`。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from common import ensure_backend_path

ensure_backend_path()

# 当前 search() 里硬编码的兜底阈值，不是「有没有答案」的判定线
KB_MIN_SCORE = 0.5
MIN_RESULTS = 1


# (query, 期望 top1, 可接受的其它 top1)
IN_SCOPE: list[tuple[str, str, tuple[str, ...]]] = [
    ("爽约几次就不能再预约了？", "爽约与限制", ()),
    ("签到晚了算不算爽约？", "爽约与限制", ()),
    ("签到时间窗口有多长？", "签到与签退", ()),
    ("忘记签退会怎么样？", "签到与签退", ()),
    ("我可以取消已经通过的预约吗？", "取消与闭馆", ()),
    ("为什么我的预约被系统取消了？", "取消与闭馆", ()),
    ("临时闭馆会取消我的预约吗？", "取消与闭馆", ()),
    ("进入实验室要穿什么？", "安全规范", ()),
    ("实验室里可以吃东西吗？", "安全规范", ()),
    ("电子显微镜使用前后要注意什么？", "设备使用", ()),
    ("设备培训过期了还能预约吗？", "培训规则", ()),
    ("哪些设备需要先培训？", "培训规则", ()),
    ("提交预约后多久审核？", "预约总流程", ()),
    ("预约状态是已通过之后该做什么？", "预约总流程", ()),
    ("为什么提示实验室容量不足？", "预约资格与规则", ()),
    ("同一个人同一时间能约两间实验室吗？", "预约资格与规则", ()),
    ("预约时课程或课题什么时候必填？", "预约资格与规则", ()),
    ("实验室周末开门吗？", "开放时间与作息", ()),
    # top1=取消与闭馆 在语义上更准确，期望标签保留原值，按「可接受」统计
    ("闭馆当天还能不能预约？", "开放时间与作息", ("取消与闭馆",)),
    ("维修中的设备可以预约吗？", "设备使用", ()),
]

# 库里确实没有答案的问题：用来证明分数区间和域内问题重叠
OUT_OF_SCOPE: list[str] = [
    "量子实验室怎么预约？",
    "访客可以进实验室参观吗？",
    "实验室可以过夜吗？",
    "预约最多可以提前几天？",
    "怎么申请成为实验室管理员？",
    "实验室有 Wi-Fi 吗？",
    "可以带校外人员进实验室吗？",
    "设备坏了要赔钱吗？",
]


def _query(col, query: str, n: int) -> list[dict]:
    res = col.query(query_texts=[query], n_results=n)
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    distances = (res.get("distances") or [[]])[0]
    hits = []
    for doc, meta, dist in zip(docs, metas, distances):
        hits.append(
            {
                "source": (meta or {}).get("source", ""),
                "stem": (meta or {}).get("source", "").replace(".md", ""),
                "score": round(1 / (1 + dist), 3),
                "content": doc,
            }
        )
    hits.sort(key=lambda item: item["score"], reverse=True)
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description="KB 检索 spike")
    parser.add_argument("--json", action="store_true", help="输出 JSON 而非表格")
    args = parser.parse_args()

    from app.services.kb_service import get_collcetion

    col = get_collcetion()
    count = col.count()
    if count == 0:
        print("KB collection is empty: data/kb 下没有可入库的文档", file=sys.stderr)
        return 1

    n = min(3, count)

    in_scope_rows = []
    strict_ok = 0
    lenient_ok = 0
    for query, expected, accepted in IN_SCOPE:
        hits = _query(col, query, n)
        top1 = hits[0] if hits else {"stem": "", "score": 0.0}
        strict = top1["stem"] == expected
        lenient = strict or top1["stem"] in accepted
        strict_ok += int(strict)
        lenient_ok += int(lenient)
        in_scope_rows.append(
            {
                "query": query,
                "expected": expected,
                "accepted": list(accepted),
                "top1": top1["stem"],
                "score": top1["score"],
                "strict": strict,
                "lenient": lenient,
                "top3": hits,
            }
        )

    out_of_scope_rows = []
    for query in OUT_OF_SCOPE:
        hits = _query(col, query, n)
        top1 = hits[0] if hits else {"stem": "", "score": 0.0}
        out_of_scope_rows.append(
            {
                "query": query,
                "top1": top1["stem"],
                "score": top1["score"],
                "top3": hits,
            }
        )

    in_scores = [row["score"] for row in in_scope_rows]
    out_scores = [row["score"] for row in out_of_scope_rows]
    summary = {
        "docs": count,
        "in_scope_total": len(in_scope_rows),
        "strict_top1": f"{strict_ok}/{len(in_scope_rows)}",
        "strict_accuracy": round(strict_ok / len(in_scope_rows), 3),
        "lenient_top1": f"{lenient_ok}/{len(in_scope_rows)}",
        "lenient_accuracy": round(lenient_ok / len(in_scope_rows), 3),
        "in_scope_score_range": [min(in_scores), max(in_scores)],
        "out_of_scope_score_range": [min(out_scores), max(out_scores)],
        "threshold_separates": max(out_scores) < min(in_scores),
        "kb_min_score": KB_MIN_SCORE,
        "above_min_score": {
            "in_scope": sum(score >= KB_MIN_SCORE for score in in_scores),
            "out_of_scope": sum(score >= KB_MIN_SCORE for score in out_scores),
        },
    }

    if args.json:
        print(
            json.dumps(
                {
                    "summary": summary,
                    "in_scope": in_scope_rows,
                    "out_of_scope": out_of_scope_rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"collection lab_kb: {count} docs\n")
    print("=== 域内问题（应命中） ===")
    for row in in_scope_rows:
        mark = "OK " if row["strict"] else ("~  " if row["lenient"] else "XX ")
        print(f"{mark}{row['query']}")
        print(
            f"     top1={row['top1']} ({row['score']:.3f})"
            f"  top2={row['top3'][1]['stem']} ({row['top3'][1]['score']:.3f})"
            f"  expected={row['expected']}"
        )

    print("\n=== 域外问题（库里没有答案） ===")
    for row in out_of_scope_rows:
        print(f"    {row['query']}")
        print(
            f"     top1={row['top1']} ({row['score']:.3f})"
            f"  top2={row['top3'][1]['stem']} ({row['top3'][1]['score']:.3f})"
        )

    print("\n=== SUMMARY ===")
    print(f"strict top1 : {summary['strict_top1']} = {summary['strict_accuracy']:.1%}")
    print(f"lenient top1: {summary['lenient_top1']} = {summary['lenient_accuracy']:.1%}")
    print(f"in-scope score range : {in_scores and f'{min(in_scores):.3f} ~ {max(in_scores):.3f}'}")
    print(
        f"out-of-scope range   : {out_scores and f'{min(out_scores):.3f} ~ {max(out_scores):.3f}'}"
    )
    print(f"threshold separates  : {summary['threshold_separates']}")
    print(
        "score >= 0.5         : "
        f"in-scope {summary['above_min_score']['in_scope']}/{len(in_scores)}, "
        f"out-of-scope {summary['above_min_score']['out_of_scope']}/{len(out_scores)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
