import asyncio
import logging

import pytest
from starlette.requests import Request

from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    global_excpetion_hadler,
)
from app.services import reservation_service


def _request(path="/api/reservation", method="POST"):
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "headers": [],
            "query_string": b"",
        }
    )


def test_scan_summary(caplog, monkeypatch, db):
    monkeypatch.setattr(reservation_service, "expire_pending_reservations", lambda: 2)
    monkeypatch.setattr(
        reservation_service, "auto_close_overdue_reservations", lambda: 1
    )
    monkeypatch.setattr(reservation_service, "mark_no_show_reservations", lambda: 3)

    with caplog.at_level(logging.INFO):
        reservation_service.run_reservation_scan_once()

    assert "reservation scan finished: expired=2 auto_closed=1 no_show=3" in caplog.text


def test_scan_failure_is_logged(caplog, monkeypatch):
    def boom():
        raise RuntimeError("scan boom")

    async def stop_sleep(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(reservation_service, "run_reservation_scan_once", boom)
    monkeypatch.setattr(reservation_service.asyncio, "sleep", stop_sleep)

    with caplog.at_level(logging.ERROR):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(reservation_service.run_reservation_scan())

    assert "reservation scan failed" in caplog.text
    assert "scan boom" in caplog.text


def test_global_handler_logs_before_500(caplog):
    request = _request()

    async def call():
        try:
            raise RuntimeError("db down")
        except RuntimeError as exc:
            return await global_excpetion_hadler(request, exc)

    with caplog.at_level(logging.ERROR):
        body = asyncio.run(call())

    assert body.status_code == 500
    assert "unhandled error: POST /api/reservation" in caplog.text
    assert "db down" in caplog.text
    assert "password" not in caplog.text


def test_business_reject_is_info_without_stack(caplog):
    request = _request()
    exc = BusinessException(
        message="近 90 天内未核销爽约已达 2 次，暂时不能预约",
        reason_code="NO_SHOW_LIMIT",
    )

    with caplog.at_level(logging.INFO):
        asyncio.run(bussiness_excpetion_hadler(request, exc))

    assert "business rejected" in caplog.text
    assert "NO_SHOW_LIMIT" in caplog.text
    assert "Traceback" not in caplog.text
    assert request.state.business_message == exc.message
    assert request.state.business_code == exc.code
    assert request.state.business_reason == "NO_SHOW_LIMIT"
