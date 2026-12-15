"""Emergency access uses the web database, even with no API process running."""

from __future__ import annotations

import argparse
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import ops
from app.core.config import Settings
from app.core.permissions import RoleName
from app.core.security import password_problems, verify_password
from app.persistence.models.audit import AuditEvent
from app.persistence.models.identity import WebUser
from app.persistence.session import dispose_engine
from app.services.auth import AuthService

OLD_PASSWORD = "correct-horse-battery"
ADMIN = RoleName.ADMINISTRATOR.value


@pytest.fixture
def auth(db: AsyncSession, settings: Settings) -> AuthService:
    return AuthService(db, settings)


async def _reset(db: AsyncSession, username: str | None) -> None:
    # Start with a closed engine, as in the separate CLI process. Read back
    # through the fixture's session without reusing any of its cached objects.
    await db.commit()
    db.expunge_all()
    await dispose_engine()
    await ops._cmd_admin_reset(argparse.Namespace(username=username))


async def _check_password_and_audit(
    db: AsyncSession,
    capsys: pytest.CaptureFixture[str],
    user: WebUser,
    *,
    created: bool,
) -> str:
    output = capsys.readouterr()
    (password,) = re.findall(r"One-time password: (\S+)", output.out)
    assert output.out.count(password) == 1
    assert password not in output.err
    assert not password_problems(password)
    assert verify_password(password, user.password_hash)
    assert user.must_change_password
    assert user.is_active
    assert user.failed_login_count == 0
    assert user.locked_until is None

    event = (await db.scalars(select(AuditEvent))).one()
    assert event.action == "user.password_reset_emergency"
    assert event.actor_name == "cli"
    assert event.actor_id is None
    assert event.object_type == "web_user"
    assert event.object_id == user.id
    assert event.object_label == user.username
    assert event.after_state["created"] is created
    assert password not in repr(vars(event))
    assert user.password_hash not in repr(vars(event))
    return password


@pytest.mark.parametrize("state", ["active", "locked", "expired", "disabled"])
async def test_reset_restores_access_and_ends_only_this_users_sessions(
    db: AsyncSession,
    auth: AuthService,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    monkeypatch.setenv("PRTG_RECOVERY_MODE", "offline")
    monkeypatch.setenv("SUDO_USER", "operator")
    admin = await auth.create_initial_administrator("Admin", OLD_PASSWORD)
    other = await auth.create_user(
        username="other", password=OLD_PASSWORD, roles={ADMIN}
    )
    first = await auth.issue_session(admin)
    second = await auth.issue_session(admin)
    unaffected = await auth.issue_session(other)
    if state == "locked":
        admin.failed_login_count = 10
        admin.locked_until = datetime.now(UTC) + timedelta(hours=1)
    if state == "disabled":
        admin.is_active = False
    if state == "expired":
        admin.locked_until = datetime.now(UTC) - timedelta(hours=1)

    await _reset(db, " admin ")

    recovered = await db.get(WebUser, admin.id)
    assert recovered is not None
    assert recovered.username == "Admin"
    assert not verify_password(OLD_PASSWORD, recovered.password_hash)
    output = capsys.readouterr()
    assert ("disabled and is active again" in output.out) == (state == "disabled")
    print(output.out, end="")
    password = await _check_password_and_audit(db, capsys, recovered, created=False)
    assert password not in caplog.text
    event = (await db.scalars(select(AuditEvent))).one()
    assert event.before_state == {
        "is_active": state != "disabled",
        "locked": state == "locked",
    }
    assert event.after_state == {
        "created": False,
        "mode": "offline",
        "sudo_user": "operator",
    }
    assert await auth.resolve_session(first.token) is None
    assert await auth.resolve_session(second.token) is None
    assert await auth.resolve_session(unaffected.token) is not None
    signed_in = await auth.authenticate("Admin", password)
    assert auth.principal_for(signed_in).must_change_password


@pytest.mark.parametrize("disabled_admin", [False, True])
async def test_creation_when_no_active_administrator_remains(
    db: AsyncSession,
    auth: AuthService,
    capsys: pytest.CaptureFixture[str],
    disabled_admin: bool,
) -> None:
    await auth.create_user(username="viewer", password=OLD_PASSWORD)
    if disabled_admin:
        old = await auth.create_user(
            username="old", password=OLD_PASSWORD, roles={ADMIN}
        )
        old.is_active = False

    await _reset(db, "new-admin")

    user = await db.scalar(select(WebUser).where(WebUser.username == "new-admin"))
    assert user is not None
    assert user.role_names == {ADMIN}
    await _check_password_and_audit(db, capsys, user, created=True)


@pytest.mark.parametrize(
    ("username", "active", "reason"),
    [
        ("VIEWER", True, "not a web administrator"),
        ("viewer", False, "not a web administrator"),
        ("unknown", True, "Unknown web user"),
    ],
)
async def test_refusal_lists_only_admin_names_and_changes_nothing(
    db: AsyncSession,
    auth: AuthService,
    capsys: pytest.CaptureFixture[str],
    username: str,
    active: bool,
    reason: str,
) -> None:
    admin = await auth.create_initial_administrator("Admin", OLD_PASSWORD, "Full Name")
    admin.is_active = active
    admin.locked_until = datetime.now(UTC) + timedelta(hours=1)
    viewer = await auth.create_user(username="viewer", password=OLD_PASSWORD)
    session = await auth.issue_session(viewer)

    with pytest.raises(SystemExit) as exc:
        await _reset(db, username)

    assert exc.value.code != 0
    output = capsys.readouterr()
    assert not output.out
    assert reason in output.err
    assert output.err.strip().endswith("Administrators: 'Admin'")
    assert "Full Name" not in output.err
    assert await db.scalar(select(AuditEvent)) is None
    assert set(await db.scalars(select(WebUser.username))) == {"Admin", "viewer"}
    assert await auth.resolve_session(session.token) is not None
    unchanged = await auth.authenticate("viewer", OLD_PASSWORD)
    assert unchanged.role_names == {RoleName.VIEWER.value}


async def test_missing_username_lists_admin_status_without_resetting(
    db: AsyncSession, auth: AuthService, capsys: pytest.CaptureFixture[str]
) -> None:
    locked = await auth.create_initial_administrator("locked", OLD_PASSWORD)
    locked.locked_until = datetime.now(UTC) + timedelta(hours=1)
    old = await auth.create_user(username="old", password=OLD_PASSWORD, roles={ADMIN})
    old.is_active = False
    old.locked_until = datetime.now(UTC) - timedelta(hours=1)
    await auth.create_user(username="viewer", password=OLD_PASSWORD)

    with pytest.raises(SystemExit) as exc:
        await _reset(db, None)

    assert exc.value.code != 0
    output = capsys.readouterr()
    assert not output.out
    assert "Usage: prtg-nats reset-admin-password USER" in output.err
    assert "'locked'  active=yes  locked=yes" in output.err
    assert "'old'  active=no  locked=no" in output.err
    assert "viewer" not in output.err
    assert await db.scalar(select(AuditEvent)) is None


async def test_failed_audit_rolls_back_reset_before_printing_password(
    db: AsyncSession, auth: AuthService, capsys: pytest.CaptureFixture[str]
) -> None:
    admin = await auth.create_initial_administrator("admin", OLD_PASSWORD)
    session = await auth.issue_session(admin)
    await db.execute(text("DROP TABLE audit_event"))

    with pytest.raises(RuntimeError, match="web database"):
        await _reset(db, "admin")

    assert not capsys.readouterr().out
    assert await auth.resolve_session(session.token) is not None
    assert (await auth.authenticate("admin", OLD_PASSWORD)).id == admin.id


def test_refuses_to_create_a_database_that_does_not_exist(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    without_url = settings.model_copy(update={"database_url": ""})
    monkeypatch.setattr(ops, "_settings", lambda: without_url)

    with pytest.raises(SystemExit) as exit_info:
        ops.main(["reset-admin-password", "admin"])

    assert exit_info.value.code == 1
    assert "no web database yet" in capsys.readouterr().err
    assert not (without_url.runtime_dir / "web.db").exists()
