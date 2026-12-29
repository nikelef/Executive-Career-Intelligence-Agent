"""Wake the local worker after a manual request. Only the database can supply work."""

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

LOG = logging.getLogger(__name__)


def _marker(engine: Engine) -> Path | None:
    name = engine.url.database
    if engine.dialect.name != "sqlite" or not name or name == ":memory:":
        return None
    database = Path(name).absolute()
    return database.parent / f".{database.name}.worker" / "request"


def notify_worker(engine: Engine) -> None:
    marker = _marker(engine)
    try:
        if marker and marker.parent.is_dir():
            marker.touch()
    except OSError:
        LOG.warning("Worker signal unavailable. The request remains queued.")


@contextmanager
def queue_events(engine: Engine) -> Iterator[asyncio.Event]:
    """Watch only a dedicated marker so ordinary database access cannot wake the worker."""
    wake = asyncio.Event()
    marker = _marker(engine)
    if marker is None:
        yield wake
        return

    loop = asyncio.get_running_loop()

    class Requests(FileSystemEventHandler):
        def on_any_event(self, event: FileSystemEvent) -> None:
            if (
                event.event_type in {"created", "modified"}
                and Path(os.fsdecode(event.src_path)) == marker
            ):
                loop.call_soon_threadsafe(wake.set)

    try:
        marker.parent.mkdir(exist_ok=True)
        observer = Observer()
        observer.schedule(Requests(), str(marker.parent))
        observer.start()
    except (OSError, RuntimeError):
        LOG.warning("Worker signals unavailable. Using periodic queue checks.")
        yield wake
        return

    try:
        yield wake
    finally:
        observer.stop()
        observer.join()
