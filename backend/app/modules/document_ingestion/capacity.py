"""Single-process admission control for memory-intensive document jobs."""

from collections.abc import Callable
from threading import BoundedSemaphore
from typing import Any

from fastapi import BackgroundTasks

_PROCESSING_SLOTS = BoundedSemaphore(1)


class ProcessingSlot:
    """A reserved processing slot transferred to a background worker."""

    def __init__(self) -> None:
        self._reserved = True

    def schedule(
        self,
        background_tasks: BackgroundTasks,
        worker: Callable[..., Any],
        *args: Any,
    ) -> None:
        if not self._reserved:
            raise RuntimeError("Processing slot is no longer reserved")
        background_tasks.add_task(_run_reserved_worker, worker, *args)
        self._reserved = False

    def release(self) -> None:
        if self._reserved:
            _PROCESSING_SLOTS.release()
            self._reserved = False


def reserve_processing_slot() -> ProcessingSlot | None:
    """Reserve the sole active-or-pending document processing slot."""
    if not _PROCESSING_SLOTS.acquire(blocking=False):
        return None
    return ProcessingSlot()


def _run_reserved_worker(worker: Callable[..., Any], *args: Any) -> Any:
    try:
        return worker(*args)
    finally:
        _PROCESSING_SLOTS.release()
