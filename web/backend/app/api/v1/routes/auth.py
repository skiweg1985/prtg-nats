"""Sign-in, sign-out and the first-run wizard."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.deps.common import (
    AuditDep,
    AuthDep,
    DbSession,
    OptionalPrincipalDep,
    SessionPrincipalDep,
    SettingsDep,
    client_ip,
)
from app.api.schemas.auth import (
    AuthStateOut,
    ChangePasswordIn,
    LoginIn,
    PrincipalOut,
    SetupIn,
)
from app.core.errors import (
    AuthenticationRequiredError,
    SetupCodeInvalidError,
    SetupRequiredError,
)
from app.domain.enums import AuditResult
from app.persistence.models.identity import WebUser
from app.services.auth import AuthService, Principal
from app.services.setup_code import SetupCodeStore

router = APIRouter(prefix="/auth", tags=["auth"])


def _principal_out(principal: Principal) -> PrincipalOut:
    return PrincipalOut(
        user_id=principal.user_id,
        username=principal.username,
        display_name=principal.display_name,
        roles=sorted(principal.roles),
        permissions=sorted(permission.value for permission in principal.permissions),
        locale=principal.locale,
        is_development=principal.is_development,
        must_change_password=principal.must_change_password,
    )


def _set_session_cookie(
    response: Response, settings: SettingsDep, token: str, max_age: int
) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=max_age,
        httponly=True,
        secure=settings.session_cookie_secure,
        # Lax rather than Strict: the platform is opened from bookmarks and
        # links in tickets, and Strict would drop the session on every one.
        samesite="lax",
        path="/",
    )


@router.get("/state", response_model=AuthStateOut)
async def auth_state(
    auth: AuthDep, settings: SettingsDep, principal: OptionalPrincipalDep
) -> AuthStateOut:
    """The first call the browser makes. Decides login, setup or dashboard."""
    return AuthStateOut(
        authenticated=principal is not None,
        setup_required=not await auth.has_any_user(),
        dev_auth=settings.dev_auth_enabled,
        restore_max_upload_bytes=settings.restore_max_upload_bytes,
        principal=None if principal is None else _principal_out(principal),
    )


@router.post("/setup", response_model=AuthStateOut, status_code=status.HTTP_201_CREATED)
async def initial_setup(
    payload: SetupIn,
    request: Request,
    response: Response,
    auth: AuthDep,
    db: DbSession,
    settings: SettingsDep,
    audit: AuditDep,
) -> AuthStateOut:
    # Before anything else: without the code from the host's console, a fresh
    # installation would belong to whoever reached this page first. Claimed
    # rather than only checked, so a second request with the same code cannot
    # race this one to a second administrator.
    setup_code = SetupCodeStore(settings)
    if not setup_code.claim(payload.setup_code):
        raise SetupCodeInvalidError()
    try:
        user = await auth.create_initial_administrator(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
        )
        audit.record(
            action="user.create",
            object_type="web_user",
            object_id=user.id,
            object_label=user.username,
            after={"username": user.username, "roles": sorted(user.role_names)},
            comment="initial administrator",
            actor_id=user.id,
            actor_name=user.username,
        )
        issued = await auth.issue_session(
            user,
            source_ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
        # Committed here, not at the end of the request, so the code is spent
        # only once the account certainly exists.
        await db.commit()
    except BaseException:
        # A refused password or a failed commit leaves no account; the code
        # stays usable instead of sending the operator back to the console.
        setup_code.release()
        raise
    setup_code.consume()
    _set_session_cookie(
        response, settings, issued.token, settings.session_lifetime_hours * 3600
    )
    principal = AuthService.principal_for(user)
    return AuthStateOut(
        authenticated=True,
        setup_required=False,
        dev_auth=settings.dev_auth_enabled,
        restore_max_upload_bytes=settings.restore_max_upload_bytes,
        principal=_principal_out(principal),
    )


@router.post("/login", response_model=AuthStateOut)
async def login(
    payload: LoginIn,
    request: Request,
    response: Response,
    auth: AuthDep,
    db: DbSession,
    settings: SettingsDep,
    audit: AuditDep,
) -> AuthStateOut:
    if not await auth.has_any_user():
        raise SetupRequiredError()

    source_ip = client_ip(request)
    try:
        user = await auth.authenticate(
            payload.username, payload.password, source_ip=source_ip
        )
    except Exception as exc:
        # A failed sign-in is recorded too: it is the only trace an attempted
        # intrusion leaves. The password never reaches this code path.
        audit.record(
            action="auth.login",
            object_type="web_user",
            object_label=payload.username,
            result=AuditResult.FAILURE,
            error_code=getattr(exc, "code", "auth.invalid_credentials"),
            actor_name=payload.username,
        )
        # Committed here rather than left to the request teardown, which rolls
        # back on an exception. Without this the attempt counter and the audit
        # record die with the failure they exist to remember - and a lock-out
        # that resets on every wrong password protects nothing.
        await db.commit()
        raise

    issued = await auth.issue_session(
        user, source_ip=source_ip, user_agent=request.headers.get("user-agent")
    )
    _set_session_cookie(
        response, settings, issued.token, settings.session_lifetime_hours * 3600
    )
    audit.record(
        action="auth.login",
        object_type="web_user",
        object_id=user.id,
        object_label=user.username,
        actor_id=user.id,
        actor_name=user.username,
    )
    # The browser can use the cookie before dependency teardown commits.
    # Make the session and its audit event visible before returning it.
    await db.commit()
    principal = AuthService.principal_for(user)
    return AuthStateOut(
        authenticated=True,
        setup_required=False,
        dev_auth=settings.dev_auth_enabled,
        restore_max_upload_bytes=settings.restore_max_upload_bytes,
        principal=_principal_out(principal),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    auth: AuthDep,
    settings: SettingsDep,
    principal: SessionPrincipalDep,
    audit: AuditDep,
) -> None:
    if principal.session_id:
        await auth.revoke_session(principal.session_id)
    audit.record(
        action="auth.logout",
        object_type="web_user",
        object_id=principal.user_id,
        object_label=principal.username,
    )
    response.delete_cookie(settings.session_cookie_name, path="/")


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordIn,
    request: Request,
    response: Response,
    auth: AuthDep,
    settings: SettingsDep,
    principal: SessionPrincipalDep,
    db: DbSession,
    audit: AuditDep,
) -> None:
    if principal.is_development:
        raise AuthenticationRequiredError(
            details="the development identity has no password"
        )
    user = await db.get(WebUser, principal.user_id)
    if user is None:
        raise AuthenticationRequiredError()
    # The current password goes through the same counter and back-off as a
    # sign-in. Otherwise a session cookie alone would buy unlimited guesses at
    # the account's password.
    try:
        await auth.authenticate(
            user.username, payload.current_password, source_ip=client_ip(request)
        )
    except Exception as exc:
        audit.record(
            action="user.change_password",
            object_type="web_user",
            object_id=user.id,
            object_label=user.username,
            result=AuditResult.FAILURE,
            error_code=getattr(exc, "code", "auth.invalid_credentials"),
        )
        # Committed for the same reason as a failed sign-in: the counter has
        # to survive the error it exists to remember.
        await db.commit()
        raise
    await auth.change_password(user, payload.current_password, payload.new_password)
    # Changing the password ends every session of the account, this one
    # included. A fresh one keeps the person who just proved they know the new
    # password signed in, rather than sending them back to the login form.
    issued = await auth.issue_session(
        user,
        source_ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(
        response, settings, issued.token, settings.session_lifetime_hours * 3600
    )
    audit.record(
        action="user.change_password",
        object_type="web_user",
        object_id=user.id,
        object_label=user.username,
    )
    # As at login, the next request must already see the replacement session.
    await db.commit()
