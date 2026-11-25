"""L3 契约检查：不连 LLM/MCP/DB。

用法：
    python -m scripts.check_l3_contract
    python scripts/check_l3_contract.py

退出码：0 通过 / 1 失败 / 2 前置缺失
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = BACKEND_ROOT.parent / "frontend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

FAILED: list[dict] = []


def emit(check: str, ok: bool, error: str | None = None) -> None:
    row = {"check": check, "ok": ok}
    if error:
        row["error"] = error
    print(json.dumps(row, ensure_ascii=False))
    if not ok:
        FAILED.append(row)


def check_schemas() -> None:
    from pydantic import ValidationError

    from app.schemas.ai import ChatRequest, ResumeDecision, ThreadStateResponse

    # C1
    if "client" not in ChatRequest.model_fields:
        emit("schemas.chat_request_client", False, "缺少 client 字段")
    else:
        try:
            ChatRequest(
                messages=[{"role": "user", "content": "hi"}],
                client="l3",
            )
        except ValidationError as exc:
            emit("schemas.chat_request_client", False, f"client='l3' 被拒绝: {exc}")
        else:
            try:
                ChatRequest(
                    messages=[{"role": "user", "content": "hi"}],
                    client="l4",
                )
            except ValidationError:
                emit("schemas.chat_request_client", True)
            else:
                emit("schemas.chat_request_client", False, "client='l4' 未被拒绝")

    # C2
    expected = {"type", "message", "args"}
    actual = set(ResumeDecision.model_fields)
    if actual != expected:
        emit("schemas.resume_decision", False, f"fields={sorted(actual)}")
    else:
        bad_field = None
        for bad in ("user_id", "username", "role", "thread_id"):
            try:
                ResumeDecision(type="approve", **{bad: "x"})
            except ValidationError:
                continue
            bad_field = bad
            break
        if bad_field:
            emit(
                "schemas.resume_decision",
                False,
                f"多余身份字段 {bad_field} 未被拒绝",
            )
        else:
            emit("schemas.resume_decision", True)

    # C3
    expected_state = {
        "thread_id",
        "interrupted",
        "expired",
        "interrupt_type",
        "summary",
        "allowed_decisions",
        "expires_at",
    }
    actual_state = set(ThreadStateResponse.model_fields)
    ok = actual_state == expected_state
    emit(
        "schemas.thread_state",
        ok,
        None if ok else f"fields={sorted(actual_state)}",
    )


def check_interrupt_frame() -> None:
    from harness_engineering.api_view.interrupts import NormalizedInterrupt

    frame = NormalizedInterrupt(
        interrupt_id="i1",
        mode="batched",
        interrupt_type="reservation_create",
        action_names=("reservation_create",),
        action_count=1,
        allowed_decisions=("approve", "reject"),
        summary="请确认",
        summary_synthesized=False,
        missing_fields=(),
    ).to_frame()
    allowed = {
        "type",
        "interrupt_type",
        "summary",
        "allowed_decisions",
        "missing_fields",
    }
    extra = set(frame) - allowed
    if extra:
        emit("frames.interrupt", False, f"unexpected keys: {sorted(extra)}")
        return
    if frame.get("type") != "interrupt":
        emit("frames.interrupt", False, "type 不是 interrupt")
        return
    emit("frames.interrupt", True)


def check_frontend() -> None:
    ai_path = FRONTEND_ROOT / "src" / "api" / "ai.js"
    card_path = FRONTEND_ROOT / "src" / "components" / "agent" / "ConfirmCard.vue"
    if not ai_path.exists() or not card_path.exists():
        emit("frontend.client", False, "前端源文件缺失")
        emit("frontend.confirm_card_text", False, "前端源文件缺失")
        return

    ai_js = ai_path.read_text(encoding="utf-8")
    if "body.client = 'l3'" not in ai_js:
        emit("frontend.client", False, "chatStreamApi 未固定带 client='l3'")
    else:
        resume_block = ai_js.split("export function resumeChatApi", 1)[-1].split(
            "export async function getThreadStateApi", 1
        )[0]
        if "client:" in resume_block or "client =" in resume_block:
            emit("frontend.client", False, "resumeChatApi 不应携带 client")
        else:
            emit("frontend.client", True)

    card = card_path.read_text(encoding="utf-8")
    if "{{ card.summary" in card and "v-html" not in card:
        emit("frontend.confirm_card_text", True)
    else:
        emit(
            "frontend.confirm_card_text",
            False,
            "summary 必须纯文本插值，且组件内不能出现 v-html",
        )


def check_rubric_scope() -> None:
    adapter_path = (
        BACKEND_ROOT / "harness_engineering" / "api_view" / "stream_adapter.py"
    )
    adapter = adapter_path.read_text(encoding="utf-8")
    tree = ast.parse(adapter)
    leaked = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Yield) and isinstance(node.value, ast.Dict):
            keys = [
                k.value
                for k in node.value.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            if "rubric" in keys:
                leaked.append(node.lineno)
    if leaked:
        emit("rubric.not_in_sse", False, f"yield dict 含 rubric: lines={leaked}")
    else:
        emit("rubric.not_in_sse", True)

    # C8：运行时断言比 AST 稳
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    trace = TurnTrace(
        ctx=LabContext(
            user_id=1,
            username="u",
            name="u",
            role="student",
            today="2026-11-25",
        ),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="check",
        thread_id="t",
        model="none",
        writer=None,
    )
    trace.mark_rubric_event(
        {
            "result": "pass",
            "iteration": 1,
            "criteria": [{"name": "11. x", "gap": "SECRET"}],
            "explanation": "SECRET",
        }
    )
    rubric = trace.record().get("rubric") or {}
    allowed = {"result", "iteration", "failed"}
    if not set(rubric) <= allowed:
        emit("rubric.trace_fields", False, f"trace rubric keys={sorted(rubric)}")
        return
    blob = json.dumps(trace.record(), ensure_ascii=False)
    if "SECRET" in blob or "explanation" in blob or "gap" in blob:
        emit("rubric.trace_fields", False, "trace 泄露 explanation/gap")
        return
    emit("rubric.trace_fields", True)


def main() -> int:
    if not FRONTEND_ROOT.exists():
        print(
            json.dumps(
                {"check": "precondition", "ok": False, "error": "frontend 目录不存在"},
                ensure_ascii=False,
            )
        )
        return 2

    check_schemas()
    check_interrupt_frame()
    check_frontend()
    check_rubric_scope()

    ok = not FAILED
    print(
        json.dumps(
            {"check": "summary", "ok": ok, "failed": FAILED},
            ensure_ascii=False,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
