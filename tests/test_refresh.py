import asyncio
from contextlib import suppress
from unittest.mock import AsyncMock

from sqlalchemy import select

from app import operations
from app.config import REFRESH_SECONDS, Settings
from app.models import SearchRun


async def test_idle_queue_checks_do_not_start_searches(engine, session, monkeypatch):
    assert REFRESH_SECONDS == 300
    checks = 0
    idle = asyncio.Event()
    real_tick = operations.tick

    async def count_checks(engine, settings):
        nonlocal checks
        result = await real_tick(engine, settings)
        checks += 1
        if checks == 3:
            idle.set()
        return result

    monkeypatch.setattr(operations, "tick", count_checks)
    monkeypatch.setattr(operations, "REFRESH_SECONDS", 0.02)
    actions = ["run_collection", "reverify", "review_shortlist", "discover", "alert_priority"]
    for action in actions:
        monkeypatch.setattr(operations, action, AsyncMock(return_value=None))

    worker = asyncio.create_task(operations.scheduler(engine, Settings(), once=False))
    try:
        await asyncio.wait_for(idle.wait(), timeout=5)
        assert session.scalar(select(SearchRun.id)) is None
        for action in actions:
            getattr(operations, action).assert_not_called()
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


async def test_manual_search_wakes_idle_worker_before_five_minute_timeout(
    engine, session, source, monkeypatch
):
    from app.main import search_now

    idle = asyncio.Event()
    started = asyncio.Event()
    real_tick = operations.tick

    async def mark_idle(engine, settings):
        result = await real_tick(engine, settings)
        idle.set()
        return result

    async def fake_collection(engine, settings):
        started.set()

    monkeypatch.setattr(operations, "tick", mark_idle)
    monkeypatch.setattr(operations, "run_collection", fake_collection)
    worker = asyncio.create_task(operations.scheduler(engine, Settings(), once=False))
    try:
        await asyncio.wait_for(idle.wait(), timeout=5)
        assert not started.is_set()
        run_id = search_now(session)["run_id"]
        await asyncio.wait_for(started.wait(), timeout=5)
        assert session.scalars(select(SearchRun.id)).all() == [run_id]
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
