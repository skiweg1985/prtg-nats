"""The first-setup checklist, and the one fact about it worth keeping.

That fact is when the installation first had a probe PRTG really sees. It is
a decision of the platform, not of a single browser, so it lives in the
database (ADR 0002 leaves exactly this kind of state to it): the runtime has
no file it would belong in.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.domain.setup_checklist import SetupChecklist, SetupInputs, evaluate_setup
from app.persistence.models.inventory import Setting
from app.persistence.session import session_scope

logger = get_logger(__name__)

SETTING_KEY = "setup_checklist"


def _completed_at(row: Setting | None) -> datetime | None:
    if row is None or not isinstance(row.value, dict):
        return None
    raw = row.value.get("completed_at")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def setup_checklist(db: AsyncSession, inputs: SetupInputs) -> SetupChecklist:
    """The checklist now, recording the milestone the first time it is seen.

    Recorded while somebody looks at the dashboard rather than by a worker:
    the checklist is only ever shown there, so nothing is lost by noticing the
    milestone a little later, and an installation upgraded from a version
    without the checklist settles on its first dashboard load.
    """
    completed_at = _completed_at(await db.get(Setting, SETTING_KEY))
    checklist = evaluate_setup(inputs, completed_at)
    if completed_at is None and checklist.milestone_reached:
        recorded = await _record_milestone()
        # Should the write fail, the milestone is still true for this answer;
        # the next dashboard load records it.
        checklist = evaluate_setup(inputs, recorded or datetime.now(UTC))
    return checklist


async def _record_milestone() -> datetime | None:
    """Write the milestone once, and return the time that stands.

    A transaction of its own rather than the request's: the dashboard has
    read a lot by now, and on SQLite a read transaction that turns into a
    writer fails at once when another writer got there first. BEGIN
    IMMEDIATE takes the writer up front and waits its turn instead, as the
    PRTG status sync does. Whoever comes second finds the first one's time
    and keeps it.
    """
    try:
        async with session_scope() as db:
            if db.get_bind().dialect.name == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            row = await db.get(Setting, SETTING_KEY)
            existing = _completed_at(row)
            if existing is not None:
                return existing
            now = datetime.now(UTC)
            value = {"completed_at": now.isoformat()}
            # A row that is there but unreadable is replaced, so it cannot
            # keep the checklist open for ever.
            if row is None:
                db.add(Setting(key=SETTING_KEY, value=value))
            else:
                row.value = value
            return now
    except SQLAlchemyError:
        logger.warning("could not record the end of the first setup", exc_info=True)
        return None
