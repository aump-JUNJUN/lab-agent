"""同一 thread 同时只跑一轮。"""

from __future__ import annotations

import asyncio

import pytest

from harness_engineering.api_view.thread_locks import (
    ThreadBusy,
    reset_thread_locks_for_tests,
    thread_turn,
)


def _run(coro):
    return asyncio.run(coro)


def setup_function():
    reset_thread_locks_for_tests()


def teardown_function():
    reset_thread_locks_for_tests()


def test_second_turn_times_out():
    started = asyncio.Event()

    async def hold():
        async with thread_turn("1:t", timeout=0.2):
            started.set()
            await asyncio.sleep(0.4)

    async def main():
        task = asyncio.create_task(hold())
        await started.wait()
        with pytest.raises(ThreadBusy):
            async with thread_turn("1:t", timeout=0.05):
                pass
        await task

    _run(main())


def test_different_keys_run_together():
    async def main():
        async with thread_turn("1:a", timeout=0.2):
            async with thread_turn("2:a", timeout=0.2):
                return True

    assert _run(main()) is True
