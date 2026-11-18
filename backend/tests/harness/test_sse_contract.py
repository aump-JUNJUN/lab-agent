"""SSE 帧契约：data: {json}\\n\\n，终止事件后不再追加业务帧。"""

from __future__ import annotations

import json
import re

from app.api.ai import _sse_line


_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")


def _parse(frames: list[str]) -> list[dict]:
    events = []
    for frame in frames:
        assert frame.startswith("data: ")
        assert frame.endswith("\n\n")
        assert "event:" not in frame
        events.append(json.loads(frame[len("data: ") :].strip()))
    return events


def test_frames_are_data_json():
    frames = [
        _sse_line({"type": "status", "message": "正在准备…"}),
        _sse_line({"type": "token", "content": "你好"}),
        _sse_line({"type": "done", "thread_id": "abc"}),
    ]
    events = _parse(frames)
    assert events[-1]["type"] == "done"
    assert events[-1]["thread_id"] == "abc"
    blob = "".join(frames)
    assert "Bearer " not in blob
    assert not _JWT.search(blob)


def test_error_is_terminal_shape():
    frame = _sse_line(
        {
            "type": "error",
            "error_code": "AUTH_EXPIRED",
            "message": "登录已失效，请重新登录",
        }
    )
    event = _parse([frame])[0]
    assert event["type"] == "error"
    assert event["message"]
    assert event["error_code"] == "AUTH_EXPIRED"
