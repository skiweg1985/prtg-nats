"""The first-setup checklist, and the one fact about it worth keeping.

That fact is when the installation first had a probe PRTG really sees. It is
a decision of the platform, not of a single browser, so it lives in the
database (ADR 0002 leaves exactly this kind of state to it): the runtime has
no file it would belong in.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.setup_checklist import SetupChecklist, SetupInputs, evaluate_setup
from app.persistence.models.inventory import Setting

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
    row = await db.get(Setting, SETTING_KEY)
    completed_at = _completed_at(row)
    checklist = evaluate_setup(inputs, completed_at)
    if completed_at is None and checklist.milestone_reached:
        now = datetime.now(UTC)
        # Two dashboards loading at the same moment both see the milestone;
        # the first one to write keeps its time, the other changes nothing.
        await db.execute(
            insert(Setting)
            .values(key=SETTING_KEY, value={"completed_at": now.isoformat()})
            .on_conflict_do_nothing(index_elements=["key"])
        )
        # A row that was there but unreadable is replaced, so it cannot
        # keep the checklist open for ever.
        if row is not None:
            row.value = {"completed_at": now.isoformat()}
        await db.flush()
        checklist = evaluate_setup(inputs, now)
    return checklist
