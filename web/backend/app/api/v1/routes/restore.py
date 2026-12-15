"""A runtime export is a complete installation, including its administrators."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request
from pydantic import Field
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy import delete, func, select
from starlette.concurrency import run_in_threadpool

from app.api.deps.common import (
    AuthDep,
    DbSession,
    DockerDep,
    JobServiceDep,
    SettingsDep,
    client_ip,
    require_permission,
)
from app.api.schemas.common import ApiModel, JobAccepted
from app.core.errors import (
    AccountLockedError,
    ConflictError,
    RestoreTooLargeError,
    SetupCodeInvalidError,
    ValidationFailedError,
)
from app.core.permissions import Permission
from app.persistence.models.identity import LoginAttempt
from app.services.auth import Principal
from app.services.restore_staging import UPLOAD_ID, StagedRestore, exclusive
from app.services.runtime_restore import RuntimeRestore
from app.services.setup_code import SetupCodeStore

router = APIRouter(tags=["restore"])
Administrator = Annotated[
    Principal, Depends(require_permission(Permission.SYSTEM_RESTORE))
]
MAX_CONTENT_TYPE_BYTES = 1024
MAX_BOUNDARY_BYTES = 70  # RFC 2046 section 5.1.1
MAX_PART_HEADER_BYTES = 4096


class StoredExport(ApiModel):
    backup: str = Field(min_length=1, max_length=255)


class RestoreRequest(ApiModel):
    upload_id: str = Field(pattern=UPLOAD_ID)
    confirmation: str = Field(min_length=1, max_length=255)


def get_restore(settings: SettingsDep, docker: DockerDep) -> RuntimeRestore:
    return RuntimeRestore(settings, docker)


RestoreDep = Annotated[RuntimeRestore, Depends(get_restore)]


async def claim_setup(
    request: Request,
    db: DbSession,
    auth: AuthDep,
    settings: SettingsDep,
    x_setup_code: Annotated[str, Header(max_length=64)] = "",
) -> AsyncIterator[SetupCodeStore]:
    # The new CA from `prtg-nats setup` is intentional: it gets the rebuilt
    # server as far as this wizard. The export replaces it and the empty DB.
    if await auth.has_any_user():
        raise ConflictError(params={"resource": "web_user"})
    now = datetime.now(UTC)
    address = client_ip(request)
    key = ":restore-setup:"
    failures = (LoginAttempt.username_folded == key, LoginAttempt.source_ip == address)
    count, last = (
        await db.execute(
            select(func.count(), func.max(LoginAttempt.attempted_at)).where(
                *failures,
                LoginAttempt.attempted_at
                > now - timedelta(seconds=settings.login_lockout_max_seconds),
            )
        )
    ).one()
    if last and count >= settings.login_max_attempts:
        delay = min(
            settings.login_lockout_max_seconds,
            settings.login_lockout_base_seconds
            * 2 ** min(30, count - settings.login_max_attempts),
        )
        remaining = (last + timedelta(seconds=delay) - now).total_seconds()
        if remaining > 0:
            raise AccountLockedError(params={"retry_after_seconds": int(remaining) + 1})
    code = SetupCodeStore(settings)
    # A long upload must not strand the code if the client or server dies.
    # Only the final request competes with creating the first administrator.
    applying = request.scope["endpoint"] is setup_apply
    valid = code.claim(x_setup_code) if applying else code.matches(x_setup_code)
    if not valid:
        db.add(
            LoginAttempt(
                username_folded=key,
                source_ip=address,
                succeeded=False,
                attempted_at=now,
            )
        )
        await db.commit()
        raise SetupCodeInvalidError()
    try:
        if count:
            await db.execute(delete(LoginAttempt).where(*failures))
            await db.commit()
        # A dependency may already have run when FastAPI rejects the JSON
        # body. Release on validation errors as well as on failed actions.
        yield code
    finally:
        if applying and not getattr(request.state, "restore_accepted", False):
            code.release()


SetupClaim = Annotated[SetupCodeStore, Depends(claim_setup)]


async def _receive(request: Request, path: Path, limit: int) -> str:
    """One file, straight to the volume. FastAPI File would spool before auth."""
    raw_type = request.headers.get("content-type", "")
    if len(raw_type) > MAX_CONTENT_TYPE_BYTES:
        raise ValidationFailedError(fields=["file"])
    content_type, options = parse_options_header(raw_type)
    boundary = options.get(b"boundary")
    if (
        content_type != b"multipart/form-data"
        or not boundary
        or len(boundary) > MAX_BOUNDARY_BYTES
    ):
        raise ValidationFailedError(fields=["file"])
    name = ""
    started = False
    complete = False
    header_bytes = 0
    field = bytearray()
    value = bytearray()

    def append(buffer: bytearray, data: bytes, left: int, right: int) -> None:
        # One budget across fragments, names, values and separate headers.
        # Check before slicing: the chunk itself may be as large as the upload.
        nonlocal header_bytes
        header_bytes += right - left
        if header_bytes > MAX_PART_HEADER_BYTES:
            raise ValidationFailedError(fields=["file"])
        buffer.extend(data[left:right])

    def header() -> None:
        nonlocal name
        if field.lower() == b"content-disposition":
            _, params = parse_options_header(bytes(value))
            if name or params.get(b"name") != b"file" or not params.get(b"filename"):
                raise ValidationFailedError(fields=["file"])
            name = params[b"filename"].decode()
        field.clear()
        value.clear()

    def end() -> None:
        nonlocal complete
        complete = True

    def start() -> None:
        nonlocal started
        if started:
            raise ValidationFailedError(fields=["file"])
        started = True

    def write(data: bytes, left: int, right: int) -> None:
        if not name:
            raise ValidationFailedError(fields=["file"])
        target.write(data[left:right])

    try:
        if int(request.headers.get("content-length", 0)) > limit:
            raise RestoreTooLargeError()
        parser = MultipartParser(
            boundary,
            {
                "on_part_begin": start,
                "on_header_field": lambda data, a, b: append(field, data, a, b),
                "on_header_value": lambda data, a, b: append(value, data, a, b),
                "on_header_end": header,
                "on_part_data": write,
                "on_end": end,
            },
        )
        size = 0
        with path.open("xb") as target:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise RestoreTooLargeError()
                await run_in_threadpool(parser.write, chunk)
            parser.finalize()
    except ValueError as exc:
        raise ValidationFailedError(fields=["file"]) from exc
    if not complete or not name:
        raise ValidationFailedError(fields=["file"])
    return name


ExpectedChecksum = Annotated[
    str | None, Header(alias="X-Archive-SHA256", pattern=r"^[0-9A-Fa-f]{64}$")
]


async def _upload(
    request: Request, restore: RuntimeRestore, expected: str | None
) -> StagedRestore:
    staging = restore.staging
    with exclusive(staging.root), staging.workspace() as work:
        path = work / "upload.tar.gz"
        name = await _receive(request, path, restore.settings.restore_max_upload_bytes)
        result = await run_in_threadpool(
            staging.inspect, path, work, name, expected, require_database=True
        )
        path.unlink()
        return result


UPLOAD = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


@router.post("/system/restore/uploads", openapi_extra=UPLOAD)
async def upload(
    request: Request,
    restore: RestoreDep,
    _: Administrator,
    # A plain cross-origin form can send multipart data with same-site cookies,
    # but cannot send this header without a successful CORS preflight.
    x_requested_with: Annotated[Literal["XMLHttpRequest"], Header()],
    expected: ExpectedChecksum = None,
) -> StagedRestore:
    return await _upload(request, restore, expected)


@router.post("/auth/setup/restore/uploads", openapi_extra=UPLOAD)
async def setup_upload(
    request: Request,
    restore: RestoreDep,
    _: SetupClaim,
    expected: ExpectedChecksum = None,
) -> StagedRestore:
    return await _upload(request, restore, expected)


@router.post("/system/restore/preview")
async def preview(
    body: StoredExport, restore: RestoreDep, _: Administrator
) -> StagedRestore:
    path = restore.provisioning.backup_path(body.backup)
    staging = restore.staging
    with exclusive(staging.root), staging.workspace() as work:
        return await run_in_threadpool(
            staging.inspect, path, work, require_database=True
        )


# The Docker restart call completes only once this process has exited. Let
# uvicorn finish the response without making shutdown wait for its own exit.
_restarts: set[asyncio.Task[None]] = set()


async def _restart(restore: RuntimeRestore) -> None:
    task = asyncio.create_task(restore.restart())
    _restarts.add(task)
    task.add_done_callback(_restarts.discard)


async def _apply(
    body: RestoreRequest,
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    jobs: JobServiceDep,
    restore: RestoreDep,
    principal: Principal | None,
) -> JobAccepted:
    job = await restore.request(
        db, jobs, body.upload_id, body.confirmation, principal, client_ip(request)
    )
    request.state.restore_accepted = True
    background.add_task(_restart, restore)
    return JobAccepted(
        job_id=job.id,
        status=job.status.value,
        events_url=f"/api/v1/jobs/{job.id}/events",
    )


@router.post("/system/restore", status_code=202)
async def apply(
    body: RestoreRequest,
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    jobs: JobServiceDep,
    restore: RestoreDep,
    principal: Administrator,
) -> JobAccepted:
    return await _apply(body, request, background, db, jobs, restore, principal)


@router.post("/auth/setup/restore", status_code=202)
async def setup_apply(
    body: RestoreRequest,
    request: Request,
    background: BackgroundTasks,
    db: DbSession,
    jobs: JobServiceDep,
    restore: RestoreDep,
    _: SetupClaim,
) -> JobAccepted:
    return await _apply(body, request, background, db, jobs, restore, None)
