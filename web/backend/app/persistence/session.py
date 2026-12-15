"""Database engine and session handling."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, SessionTransaction

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _configure_sqlite(dbapi_connection: Any, _: Any) -> None:
    """SQLite needs three pragmas to behave like a database under concurrency.

    WAL lets the job workers write while the API reads. busy_timeout turns the
    "database is locked" error into a short wait, which is what every caller
    would do anyway. foreign_keys is off by default in SQLite, which would
    silently ignore every ON DELETE CASCADE in the schema.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def create_engine(settings: Settings) -> AsyncEngine:
    url = settings.effective_database_url
    engine = create_async_engine(
        url,
        echo=settings.debug and settings.environment != "production",
        future=True,
        # SQLite ignores pool size, PostgreSQL later will not.
        pool_pre_ping=True,
    )
    if url.startswith("sqlite"):
        event.listen(engine.sync_engine, "connect", _configure_sqlite)
    return engine


def init_engine(settings: Settings) -> AsyncEngine:
    global _engine, _session_factory
    if _engine is None:
        _engine = create_engine(settings)
        _session_factory = async_sessionmaker(
            _engine, expire_on_commit=False, class_=AsyncSession
        )
    return _engine


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError("database engine is not initialised")
    return _session_factory


async def get_db_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request, committed on success.

    Routes do not call commit themselves. Either the request succeeds and its
    writes land together, or an exception rolls all of them back - including
    the audit record, which must not survive an action that did not happen.
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Same contract, for background work that has no request around it."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# --- Side effects that belong to a commit -----------------------------------

_AFTER_COMMIT = "prtg_nats.after_commit"


@dataclass(eq=False)
class _AfterCommit:
    callback: Callable[[], None]
    # The savepoint the work happened in and every transaction around it, root
    # last. All of them have to commit; any one ending otherwise drops the work.
    waiting: list[SessionTransaction] = field(default_factory=list)


def run_after_commit(session: AsyncSession, callback: Callable[[], None]) -> None:
    """Run ``callback`` once the writes made so far are durably committed.

    Only for effects outside the database - a broadcast, dropping a value held
    in memory. A savepoint that commits inside a transaction that later rolls
    back has committed nothing, and an outer commit after a rolled-back
    savepoint does not bring back what the savepoint wrote. Listening to the
    session's commit alone confuses both cases, because SQLAlchemy reports a
    savepoint release as a commit too.
    """
    sync = session.sync_session
    current = sync.get_nested_transaction() or sync.get_transaction()
    if current is None:
        raise RuntimeError("run_after_commit needs a transaction in progress")
    waiting: list[SessionTransaction] = []
    transaction: SessionTransaction | None = current
    while transaction is not None:
        # Subtransactions only exist inside a flush and never commit on their
        # own; their outcome is their parent's.
        if transaction.parent is None or transaction.nested:
            waiting.append(transaction)
        transaction = transaction.parent
    sync.info.setdefault(_AFTER_COMMIT, []).append(
        _AfterCommit(callback=callback, waiting=waiting)
    )


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    pending: list[_AfterCommit] | None = session.info.get(_AFTER_COMMIT)
    if not pending:
        return
    # A savepoint commits before the root, and while it does the session still
    # names it as the nested transaction.
    committed = session.get_nested_transaction() or session.get_transaction()
    for entry in list(pending):
        if committed in entry.waiting:
            entry.waiting.remove(committed)
        if entry.waiting:
            continue
        pending.remove(entry)
        try:
            entry.callback()
        except Exception:
            # The data is committed; a failed notification must not turn that
            # into an error for the caller.
            logger.exception("after-commit callback failed")


@event.listens_for(Session, "after_transaction_end")
def _after_transaction_end(session: Session, transaction: SessionTransaction) -> None:
    pending: list[_AfterCommit] | None = session.info.get(_AFTER_COMMIT)
    if not pending:
        return
    # A commit removed the transaction above before it closed. Still waiting
    # here means it rolled back or was closed without committing.
    pending[:] = [entry for entry in pending if transaction not in entry.waiting]
