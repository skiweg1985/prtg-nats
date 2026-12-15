"""The update channel: who may choose it, and what the page shows after.

The tests run without Docker, so the updater never answers. That is enough
for the two things that matter here: the choice is kept and audited, and a
reading taken for the old channel is not shown as what the new one offers.
"""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.permissions import RoleName
from app.persistence.models.audit import AuditEvent
from app.persistence.models.updates import StackVersion
from tests.conftest import SETUP_CODE

PASSWORD = "correct-horse-battery"
CHANNEL = "/api/v1/system/update/channel"


async def sign_in(client: AsyncClient, role: RoleName = RoleName.ADMINISTRATOR) -> None:
    first = await client.post(
        "/api/v1/auth/setup",
        json={"setup_code": SETUP_CODE, "username": "admin", "password": PASSWORD},
    )
    assert first.status_code == 201, first.text
    if role is RoleName.ADMINISTRATOR:
        return
    created = await client.post(
        "/api/v1/users",
        json={
            "username": role.value,
            "password": PASSWORD,
            "roles": [role.value],
            "must_change_password": False,
        },
    )
    assert created.status_code == 201, created.text
    await client.post("/api/v1/auth/logout")
    signed_in = await client.post(
        "/api/v1/auth/login", json={"username": role.value, "password": PASSWORD}
    )
    assert signed_in.status_code == 200, signed_in.text


async def test_the_chosen_channel_is_kept_and_audited(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await sign_in(client)

    changed = await client.put(CHANNEL, json={"channel": "preview"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["channel"] == "preview"

    again = await client.get("/api/v1/system/update")
    assert again.json()["channel"] == "preview"

    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "system.update_channel")
        )
    assert event is not None
    assert event.after_state == {"channel": "preview"}


async def test_an_unknown_channel_is_refused(client: AsyncClient) -> None:
    await sign_in(client)
    refused = await client.put(CHANNEL, json={"channel": "nightly"})
    assert refused.status_code == 422


async def test_an_operator_may_not_choose_the_channel(client: AsyncClient) -> None:
    """The channel decides which code the next update runs as root."""
    await sign_in(client, RoleName.OPERATOR)
    refused = await client.put(CHANNEL, json={"channel": "development"})
    assert refused.status_code == 403


async def test_a_reading_for_the_old_channel_is_not_offered(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Switched from development to stable, before the next check has run.

    The cached tip of dev is newer than the checkout. Shown as it is, the page
    would offer to install development code on an installation that has just
    asked for releases only.
    """
    async with session_factory() as db:
        db.add(
            StackVersion(
                channel="development",
                branch="dev",
                checkout_commit="aaa",
                remote_commit="bbb",
                remote_relation="newer",
                reachable=True,
                commits=[{"sha": "bbb", "subject": "work in progress", "date": ""}],
            )
        )
        await db.commit()

    await sign_in(client)
    shown = await client.put(CHANNEL, json={"channel": "stable"})
    body = shown.json()
    assert body["channel"] == "stable"
    assert body["state"] != "update_available"
    assert body["remote_commit"] == ""
    assert body["commits"] == []
