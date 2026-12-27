"""Admission-control tests for memory-intensive processing jobs."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import BackgroundTasks

from backend.app.modules.document_ingestion.capacity import reserve_processing_slot


def test_processing_slot_bounds_pending_work_and_releases_after_completion() -> None:
    reservation = reserve_processing_slot()
    assert reservation is not None
    assert reserve_processing_slot() is None

    completed: list[str] = []
    background_tasks = BackgroundTasks()
    reservation.schedule(background_tasks, completed.append, "finished")
    reservation.release()
    assert reserve_processing_slot() is None

    asyncio.run(background_tasks())

    assert completed == ["finished"]
    next_reservation = reserve_processing_slot()
    assert next_reservation is not None
    next_reservation.release()


def test_processing_slot_releases_when_worker_raises() -> None:
    reservation = reserve_processing_slot()
    assert reservation is not None
    background_tasks = BackgroundTasks()

    def fail_worker() -> None:
        raise RuntimeError("synthetic worker failure")

    reservation.schedule(background_tasks, fail_worker)
    reservation.release()
    with pytest.raises(RuntimeError, match="synthetic worker failure"):
        asyncio.run(background_tasks())

    next_reservation = reserve_processing_slot()
    assert next_reservation is not None
    next_reservation.release()


def test_processing_slot_releases_when_worker_is_cancelled() -> None:
    reservation = reserve_processing_slot()
    assert reservation is not None
    background_tasks = BackgroundTasks()

    def cancel_worker() -> None:
        raise asyncio.CancelledError()

    reservation.schedule(background_tasks, cancel_worker)
    reservation.release()
    task = background_tasks.tasks[0]
    with pytest.raises(asyncio.CancelledError):
        task.func(*task.args, **task.kwargs)

    next_reservation = reserve_processing_slot()
    assert next_reservation is not None
    next_reservation.release()


def test_only_one_concurrent_request_can_reserve_processing_slot() -> None:
    start = Barrier(8)

    def reserve_after_barrier():
        start.wait()
        return reserve_processing_slot()

    with ThreadPoolExecutor(max_workers=8) as executor:
        reservations = list(executor.map(lambda _: reserve_after_barrier(), range(8)))

    acquired = [reservation for reservation in reservations if reservation is not None]
    try:
        assert len(acquired) == 1
    finally:
        for reservation in acquired:
            reservation.release()
