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


def test_same_key_serialized():
    order: list[str] = []

    async def one():
        async with thread_turn("1:t", timeout=1.0):
            order.append("a-enter")
            await asyncio.sleep(0.05)
            order.append("a-exit")

    async def two():
        await asyncio.sleep(0.01)
        async with thread_turn("1:t", timeout=1.0):
            order.append("b-enter")
            order.append("b-exit")

    async def main():
        await asyncio.gather(one(), two())

    _run(main())
    assert order == ["a-enter", "a-exit", "b-enter", "b-exit"]


def test_different_keys_parallel():
    entered = asyncio.Event()
    both = asyncio.Event()

    async def hold(key: str):
        async with thread_turn(key, timeout=1.0):
            if not entered.is_set():
                entered.set()
                await both.wait()
            else:
                both.set()
            await asyncio.sleep(0.02)

    async def main():
        await asyncio.wait_for(
            asyncio.gather(hold("1:a"), hold("2:a")), timeout=1.0
        )

    _run(main())


def test_timeout_releases_refcount():
    from harness_engineering.api_view import thread_locks as tl

    started = asyncio.Event()

    async def hold():
        async with thread_turn("1:t", timeout=0.2):
            started.set()
            await asyncio.sleep(0.3)

    async def main():
        task = asyncio.create_task(hold())
        await started.wait()
        with pytest.raises(ThreadBusy):
            async with thread_turn("1:t", timeout=0.05):
                pass
        await task
        assert "1:t" not in tl._locks
        async with thread_turn("1:t", timeout=0.2):
            return True

    assert _run(main()) is True


def test_cancel_releases_lock():
    started = asyncio.Event()

    async def hold():
        try:
            async with thread_turn("1:t", timeout=1.0):
                started.set()
                await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise

    async def main():
        task = asyncio.create_task(hold())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with thread_turn("1:t", timeout=0.2):
            return True

    assert _run(main()) is True


def test_reset_for_tests():
    from harness_engineering.api_view import thread_locks as tl

    async def main():
        async with thread_turn("1:t", timeout=0.2):
            pass
        assert "1:t" not in tl._locks
        reset_thread_locks_for_tests()
        assert tl._locks == {}

    _run(main())
