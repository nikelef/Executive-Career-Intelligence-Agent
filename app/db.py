from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url

from app.config import ROOT, Settings


def utcnow() -> datetime:
    # Naive UTC is used consistently across SQLite and PostgreSQL.
    return datetime.now(UTC).replace(tzinfo=None)


def engine_for(settings: Settings | None = None) -> Engine:
    raw_url = (settings or Settings()).database_url
    if raw_url.startswith(("postgres://", "postgresql://")):
        raw_url = "postgresql+psycopg://" + raw_url.split("://", 1)[1]
    url = make_url(raw_url)
    if url.get_backend_name() == "sqlite" and url.database not in {None, "", ":memory:"}:
        path = ROOT / Path(url.database or "")
        path.parent.mkdir(parents=True, exist_ok=True)
        url = url.set(database=str(path))
    engine = create_engine(url, pool_pre_ping=True, hide_parameters=True)
    if url.get_backend_name() == "sqlite":

        @event.listens_for(engine, "connect")
        def sqlite_options(connection, _record):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=10000")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine
