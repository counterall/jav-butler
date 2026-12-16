"""Lifecycle of the worker that looks up bookmark thumbnails and actress names."""

from __future__ import annotations

from ...watching.covers import BookmarkCoverWorker
from .. import state


def start_bookmark_cover_worker() -> None:
    with state.BOOKMARK_COVERS_LOCK:
        if state.BOOKMARK_COVERS is None and not state.SERVER_STOPPING.is_set():
            worker = BookmarkCoverWorker()
            worker.start()
            state.BOOKMARK_COVERS = worker


def lift_bookmark_lookup_pauses(*, casts: bool = False) -> None:
    """Call before queueing a retry, or a pause could put the retry off again."""
    with state.BOOKMARK_COVERS_LOCK:
        worker = state.BOOKMARK_COVERS
    if worker is not None:
        worker.lift_pauses(casts=casts)


def wake_bookmark_cover_worker() -> None:
    with state.BOOKMARK_COVERS_LOCK:
        worker = state.BOOKMARK_COVERS
    if worker is not None:
        worker.wake()


def stop_bookmark_cover_worker(*, timeout: float) -> bool:
    with state.BOOKMARK_COVERS_LOCK:
        worker = state.BOOKMARK_COVERS
    if worker is None:
        return True
    stopped = worker.stop(timeout=timeout)
    if stopped:
        with state.BOOKMARK_COVERS_LOCK:
            if state.BOOKMARK_COVERS is worker:
                state.BOOKMARK_COVERS = None
    return stopped
