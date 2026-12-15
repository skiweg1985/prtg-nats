"""Exercise the complete handover, including a real SQLite swap and migration."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.api.deps.common import get_docker_adapter
from app.api.v1.routes import restore as restore_routes
from app.core.config import Settings
from app.core.permissions import RoleName
from app.domain.enums import AuditResult, JobStatus
from app.infrastructure.docker import ContainerState, DockerAdapter, StackContainer
from app.persistence.models.audit import AuditEvent
from app.persistence.models.identity import Session, WebUser
from app.persistence.models.jobs import Job, ResourceLock
from app.persistence.session import dispose_engine, init_engine, session_scope
from app.services.provisioning import ProvisioningService
from app.services.restore_staging import RestoreStaging
from app.services.runtime_export import DATABASE, EXCLUDED, SIDECARS
from app.services.runtime_restore import RuntimeRestore
from app.services.setup_code import SetupCodeStore
from tests.api.test_permissions import _sign_in_as
from tests.conftest import REPO_ROOT, SETUP_CODE

BASE = "/api/v1/system/restore"
SETUP = "/api/v1/auth/setup/restore"
HEADERS = {"X-Setup-Code": SETUP_CODE}
XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture(autouse=True)
def runtime_database(settings: Settings) -> None:
    # The normal test database deliberately lives outside the runtime.
    settings.database_url = ""


@pytest.fixture
def docker(app: FastAPI) -> AsyncMock:
    adapter = AsyncMock(spec=DockerAdapter)
    adapter.available = True
    adapter.inspect.return_value = ContainerState("proxy", exists=True, running=True)
    adapter.wait_healthy.return_value = ContainerState(
        "nats", exists=True, running=True, health="healthy"
    )
    app.dependency_overrides[get_docker_adapter] = lambda: adapter
    return adapter


@pytest.mark.parametrize("role", [RoleName.OPERATOR, RoleName.VIEWER])
async def test_only_admins_can_restore(
    client: AsyncClient, session_factory, role: RoleName
) -> None:
    await _sign_in_as(client, session_factory, role)
    for route, payload in (
        ("/uploads", None),
        ("/preview", {"backup": "x.tar.gz"}),
        ("", {"upload_id": "a" * 32, "confirmation": "x.tar.gz"}),
    ):
        response = await client.post(BASE + route, json=payload)
        assert response.status_code == 403
        assert response.json()["error"]["params"]["permission"] == "system.restore"


async def test_first_run_gate(
    client: AsyncClient, settings: Settings, session_factory
) -> None:
    settings.login_max_attempts = 2
    body = {"upload_id": "a" * 32, "confirmation": "x.tar.gz"}
    for route in (SETUP, SETUP + "/uploads"):
        response = await client.post(
            route, headers={"X-Setup-Code": "wrong"}, json=body
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "auth.setup_code_invalid"
    assert (await client.post(SETUP, headers=HEADERS, json=body)).status_code == 429
    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    SetupCodeStore(settings).store(SETUP_CODE)
    for route in (SETUP, SETUP + "/uploads"):
        response = await client.post(route, headers=HEADERS, json=body)
        assert response.status_code == 409


async def test_upload_size_and_claim_release(
    client: AsyncClient, settings: Settings
) -> None:
    settings.restore_max_upload_bytes = 256
    response = await client.post(
        SETUP + "/uploads", headers=HEADERS, files={"file": ("x.tar.gz", b"a" * 256)}
    )
    assert response.status_code == 413

    async def stream():
        yield b'--abc\r\nContent-Disposition: form-data; name="file"; filename="x.tar.gz"\r\n\r\n'
        yield b"a" * 200
        pytest.fail("read past the upload limit")

    response = await client.post(
        SETUP + "/uploads",
        headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=abc"},
        content=stream(),
    )
    assert response.status_code == 413
    assert not list((settings.runtime_dir / "restore-staging").iterdir())
    response = await client.post(SETUP, headers=HEADERS, json={})
    assert response.status_code == 422
    assert SetupCodeStore(settings).matches(SETUP_CODE)


@pytest.mark.parametrize("boundary_length", [71, 2048])
async def test_upload_rejects_long_boundaries_before_parsing(
    client: AsyncClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    boundary_length: int,
) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("parsed an oversized multipart header")

    monkeypatch.setattr(restore_routes, "MultipartParser", unexpected)
    if boundary_length == 2048:
        monkeypatch.setattr(restore_routes, "parse_options_header", unexpected)
    response = await client.post(
        SETUP + "/uploads",
        headers={
            **HEADERS,
            "Content-Type": "multipart/form-data; boundary=" + "a" * boundary_length,
        },
        content=b"unused",
    )
    assert response.status_code == 422
    assert SetupCodeStore(settings).matches(SETUP_CODE)


@pytest.mark.parametrize(
    "prefix",
    [
        b"x" * 2048,
        b"X-Value: " + b"x" * 2048,
        b"X-First: " + b"y" * 2048 + b"\r\nX-Next: ",
    ],
    ids=["name", "value", "combined"],
)
async def test_upload_bounds_header_fragments_before_reading_the_file(
    client: AsyncClient, settings: Settings, prefix: bytes
) -> None:
    async def stream():
        yield b"--abc\r\n" + prefix
        yield b"x" * 2049
        pytest.fail("read past the multipart header limit")

    response = await client.post(
        SETUP + "/uploads",
        headers={**HEADERS, "Content-Type": "multipart/form-data; boundary=abc"},
        content=stream(),
    )
    assert response.status_code == 422
    assert not list((settings.runtime_dir / "restore-staging").iterdir())
    assert SetupCodeStore(settings).matches(SETUP_CODE)


async def test_restore_assigns_modes_even_without_directory_entries(
    client: AsyncClient, settings: Settings, session_factory, docker: AsyncMock
) -> None:
    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    provisioning = ProvisioningService(settings, docker)
    provisioning.initialise_runtime()
    provisioning.ensure_probe_ca()
    (settings.probe_dir / "example.env").write_text("NATS_USERNAME=example\n")
    (settings.public_dir / "unexpected").write_text("not a public asset")
    export = provisioning.export_runtime()
    path = settings.project_dir / "unsafe-modes.tar.gz"
    with tarfile.open(export.archive) as source, tarfile.open(path, "w:gz") as target:
        for member in source:
            if member.isfile():
                member.mode = 0o7777
                target.addfile(member, source.extractfile(member))

    staging = RestoreStaging(settings)
    with staging.workspace() as work:
        staging.inspect(path, work)
        root = work / "runtime"
        for name in (
            "private/ca-key.pem",
            "private/ssh/prtg-nats-mpp-admin",
            "private/probe-ca/ca-key.pem",
            "certs/server-key.pem",
            "web-certs/web-key.pem",
            "conf/nats-server.conf",
            "auth-users/prtg-nats.auth",
            "credentials/prtg-nats.env",
            "probes/example.env",
            "web.db",
        ):
            assert (root / name).stat().st_mode & 0o7777 == 0o600, name
        for name in ("certs/ca.pem", "certs/server.pem", "web-certs/web.pem"):
            assert (root / name).stat().st_mode & 0o7777 == 0o644, name
        for name in (
            "private/ssh",
            "private",
            "probes",
            "auth-users",
            "credentials",
            "overlay",
        ):
            assert (root / name).stat().st_mode & 0o7777 == 0o700, name
        for name in ("public", "conf", "certs", "web-certs"):
            assert (root / name).stat().st_mode & 0o7777 == 0o755, name
        assert not list((root / "public").iterdir())
        assert not (root / "web-certs/probe-ca.pem").exists()


@pytest.mark.parametrize("legacy", [False, True])
async def test_web_restore_needs_an_admin_even_with_a_setup_code(
    client: AsyncClient,
    settings: Settings,
    session_factory,
    docker: AsyncMock,
    legacy: bool,
) -> None:
    service = ProvisioningService(settings, docker)
    service.initialise_runtime()
    if legacy:
        path = settings.backup_dir / "old.tar.gz"
        with tarfile.open(path, "w:gz") as bundle:
            for entry in settings.runtime_dir.iterdir():
                if entry.name not in EXCLUDED | SIDECARS | {DATABASE}:
                    bundle.add(entry, arcname=f"runtime/{entry.name}")
    else:
        # A safety backup from first setup has a schema but no administrator.
        path = Path(service.export_runtime().archive)

    files = {"file": (path.name, path.read_bytes())}
    refused = await client.post(SETUP + "/uploads", headers=HEADERS, files=files)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "restore.invalid_archive"
    assert SetupCodeStore(settings).matches(SETUP_CODE)

    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    for response in (
        await client.post(BASE + "/uploads", headers=XHR, files=files),
        await client.post(BASE + "/preview", json={"backup": path.name}),
    ):
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "restore.invalid_archive"
    assert not list(RestoreStaging(settings).root.iterdir())
    assert (await client.get("/api/v1/auth/state")).json()["authenticated"]
    docker.restart_web_api.assert_not_awaited()


async def test_plain_form_cannot_replace_an_admin_preview(
    client: AsyncClient, settings: Settings, session_factory, docker: AsyncMock
) -> None:
    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    service = ProvisioningService(settings, docker)
    service.initialise_runtime()
    export = Path(service.export_runtime().archive)
    files = {"file": (export.name, export.read_bytes())}
    staged = await client.post(BASE + "/uploads", headers=XHR, files=files)
    assert staged.status_code == 200
    refused = await client.post(BASE + "/uploads", files=files)
    assert refused.status_code == 422
    assert (
        RestoreStaging(settings).lookup(staged.json()["upload_id"]).archive
        == export.name
    )


@pytest.mark.parametrize(
    "setup,failure",
    [
        (False, None),
        (True, None),
        (True, "nats"),
        (True, "restart"),
        (True, "uncommitted"),
        (False, "interrupted"),
        (False, "rollback-interrupted"),
        (False, "missing-db"),
        (True, "disabled-admin"),
    ],
)
async def test_restore_across_restart(
    client: AsyncClient,
    settings: Settings,
    session_factory,
    docker: AsyncMock,
    setup: bool,
    failure: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fail = failure is not None
    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    provisioning = ProvisioningService(settings, docker)
    provisioning.initialise_runtime()
    root = settings.runtime_dir
    cgi = settings.http_asset_dir / "cgi-bin/nats-health"
    cgi.parent.mkdir(parents=True)
    cgi.write_bytes((REPO_ROOT / "http/cgi-bin/nats-health").read_bytes())
    (settings.public_dir / "cgi-bin").mkdir()
    (settings.public_dir / "cgi-bin/nats-health").write_text("untrusted")
    (settings.public_dir / "other").touch()
    (settings.public_dir / "nats-ca.pem").write_text("stale CA")
    (root / "marker").write_text("archived")
    export = provisioning.export_runtime()
    archive = Path(export.archive)
    content = archive.read_bytes()
    (root / "marker").write_text("live")
    (root / "new").touch()
    (root / "archive" / "keep").touch()
    (settings.public_dir / "nats-ca.pem").unlink()
    code = SetupCodeStore(settings)
    api = SETUP if setup else BASE
    if setup:
        async with session_scope() as db:
            await db.execute(delete(WebUser))
        code.store(SETUP_CODE)
        (settings.cert_dir / "ca.pem").write_text(
            (settings.cert_dir / "server.pem").read_text()
        )
        mismatch = await client.post(
            api + "/uploads",
            headers={**HEADERS, "X-Archive-SHA256": "0" * 64},
            files={"file": (archive.name, content)},
        )
        assert mismatch.status_code == 422
        assert mismatch.json()["error"]["code"] == "restore.checksum_mismatch"
        response = await client.post(
            api + "/uploads",
            headers={**HEADERS, "X-Archive-SHA256": export.sha256},
            files={"file": (archive.name, content)},
        )
        assert code.matches(SETUP_CODE)
    else:
        response = await client.post(api + "/preview", json={"backup": archive.name})
    assert response.status_code == 200, response.text
    staged = response.json()
    preview = staged["preview"]
    assert preview["format_version"] == 1 and preview["web_user_count"] == 1
    assert preview["ca_differs"] is setup
    assert preview["sha256"] == hashlib.sha256(content).hexdigest()
    body = {"upload_id": staged["upload_id"], "confirmation": archive.name}
    response = await client.post(
        api, headers=HEADERS, json={**body, "confirmation": "wrong"}
    )
    assert response.status_code == 422
    if failure == "restart":
        docker.restart_web_api.side_effect = RuntimeError("restart refused")
    response = await client.post(api, headers=HEADERS, json=body)
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "detached"
    job_id = response.json()["job_id"]
    await asyncio.sleep(0)
    docker.restart_web_api.assert_awaited_once()
    if failure == "restart":
        await asyncio.gather(*restore_routes._restarts)
        assert code.matches(SETUP_CODE)
        assert not RestoreStaging(settings).pending.exists()
        async with session_scope() as db:
            assert (await db.get(Job, job_id)).status == JobStatus.FAILED
            assert await db.scalar(select(ResourceLock)) is None
        docker.stop.assert_not_awaited()
        return
    assert not code.matches(SETUP_CODE)
    if not setup:
        assert (await client.post(api, json=body)).status_code == 409
        assert (await client.post("/api/v1/system/export")).status_code == 409
    assert (root / "marker").read_text() == "live"
    await dispose_engine()
    if failure == "uncommitted":
        # A published request without a committed detached job is not consent.
        with closing(sqlite3.connect(root / DATABASE)) as db:
            db.execute("UPDATE job SET status='failed' WHERE id=?", (job_id,))
            db.commit()
        restore = RuntimeRestore(settings, docker)
        assert not await restore.settle()
        assert not restore.pending.exists()
        assert code.matches(SETUP_CODE)
        assert (root / "marker").read_text() == "live"
        docker.stop.assert_not_awaited()
        init_engine(settings)
        return
    if failure in ("interrupted", "rollback-interrupted"):
        interrupted = RuntimeRestore(settings, docker)
        monkeypatch.setattr(
            interrupted, "_activate", AsyncMock(side_effect=asyncio.CancelledError())
        )
        with pytest.raises(asyncio.CancelledError):
            await interrupted.settle()
        assert (root / "marker").read_text() == "archived"
        assert (interrupted.previous / "marker").read_text() == "live"
        assert len(provisioning.list_backups()) == 2
        if failure == "rollback-interrupted":
            failed = interrupted.pending / "failed"
            failed.mkdir()
            (root / "certs").rename(failed / "certs")
    if failure == "nats":
        docker.wait_healthy.side_effect = [
            RuntimeError("NATS refused the configuration"),
            docker.wait_healthy.return_value,
        ]
    restore = RuntimeRestore(settings, docker)
    snapshot = restore.pending / "runtime/web.db"
    if failure == "missing-db":
        snapshot.unlink()
    if failure == "disabled-admin":
        with closing(sqlite3.connect(snapshot)) as db:
            db.execute("UPDATE web_user SET is_active=0")
            db.commit()
    assert await restore.settle() is not fail
    assert not await restore.settle()
    assert not list(restore.staging.root.iterdir())
    init_engine(settings)
    assert (root / "marker").read_text() == ("live" if fail else "archived")
    assert (root / "new").exists() is fail
    assert (root / "archive" / "keep").exists()
    assert archive.read_bytes() == content
    assert len(provisioning.list_backups()) == 2
    assert code.matches(SETUP_CODE) is (setup and fail)
    docker.stop.assert_any_await(StackContainer.NATS)
    docker.start.assert_any_await(StackContainer.NATS)
    docker.start.assert_any_await(StackContainer.WEB_PROXY)
    async with session_scope() as db:
        assert await db.scalar(select(ResourceLock)) is None
        job = await db.get(Job, job_id)
        assert job.status is (JobStatus.FAILED if fail else JobStatus.SUCCESSFUL)
        assert (settings.backup_dir / job.result["safety_backup"]).is_file()
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "system.restore")
        )
        assert event.job_id == job_id
        assert event.result is (AuditResult.FAILURE if fail else AuditResult.SUCCESS)
        assert event.after_state["sha256"] == export.sha256
        assert event.after_state["ca_sha256"] == preview["ca_sha256"]
        if not fail:
            assert await db.scalar(select(Session)) is None
            assert (settings.public_dir / "nats-ca.pem").read_bytes() == (
                settings.cert_dir / "ca.pem"
            ).read_bytes()
            assert not (settings.public_dir / "other").exists()
            health = settings.public_dir / "cgi-bin/nats-health"
            assert health.read_bytes() == cgi.read_bytes()
            assert health.stat().st_mode & 0o777 == 0o555
            assert (settings.public_dir / "nats-ca.pem").stat().st_mode & 0o777 == 0o644
            assert (root / "web-certs/probe-ca.pem").stat().st_mode & 0o777 == 0o644
    state = (await client.get("/api/v1/auth/state")).json()
    assert state["setup_required"] is (setup and fail)
    assert state["authenticated"] is (not setup and fail)


@pytest.mark.parametrize("kind", ["system.export", "system.update"])
async def test_busy_installation(
    client: AsyncClient,
    session_factory,
    kind: str,
    settings: Settings,
    docker: AsyncMock,
) -> None:
    await _sign_in_as(client, session_factory, RoleName.ADMINISTRATOR)
    service = ProvisioningService(settings, docker)
    service.initialise_runtime()
    archive = Path(service.export_runtime().archive)
    staged = await client.post(BASE + "/preview", json={"backup": archive.name})
    async with session_scope() as db:
        db.add(Job(type=kind, status=JobStatus.RUNNING))
    response = await client.post(
        BASE,
        json={"upload_id": staged.json()["upload_id"], "confirmation": archive.name},
    )
    assert response.status_code == 409
