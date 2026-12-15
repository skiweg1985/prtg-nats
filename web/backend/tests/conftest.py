"""Shared fixtures.

Everything the tests need is built here from fakes: a temporary project
directory laid out like a real ``runtime/``, an in-file SQLite database, and a
probe-helper transport that answers from a script instead of over SSH.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from argon2 import PasswordHasher
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import security
from app.core.config import Settings, get_settings
from app.infrastructure import nats_runtime
from app.infrastructure.probe_helper import HelperRequest, HelperTarget
from app.infrastructure.probe_helper.protocol import CURRENT_HELPER_VERSION
from app.persistence import session as session_module
from app.persistence.models import Base

REPO_ROOT = Path(__file__).resolve().parents[3]


# Every test that sets up a runtime creates a 4096-bit CA and a 3072-bit server
# key, and every request that signs something parses one again with the full
# RSA consistency check. That was most of the suite's run time and says
# nothing about the code under test, so both come from a small per-size pool
# here. A pool rather than one key, so a rotation still sees a different key.
_RSA_POOL_SIZE = 3
_rsa_pool: dict[int, list[rsa.RSAPrivateKey]] = {}
_rsa_next: dict[int, int] = {}
_parsed_keys: dict[tuple[bytes, bytes | None], Any] = {}


@pytest.fixture(autouse=True, scope="session")
def _cheap_cryptography() -> Iterator[None]:
    generate = rsa.generate_private_key
    load = serialization.load_pem_private_key

    def pooled(public_exponent: int, key_size: int, *args: Any, **kwargs: Any) -> Any:
        pool = _rsa_pool.setdefault(key_size, [])
        index = _rsa_next.get(key_size, 0) % _RSA_POOL_SIZE
        _rsa_next[key_size] = index + 1
        if index == len(pool):
            pool.append(generate(public_exponent, key_size, *args, **kwargs))
        return pool[index]

    def parsed(data: bytes, password: bytes | None = None, **kwargs: Any) -> Any:
        if kwargs:
            return load(data, password, **kwargs)
        key = _parsed_keys.get((bytes(data), password))
        if key is None:
            # Only a key that parsed is kept; a broken one fails every time.
            key = load(data, password)
            _parsed_keys[(bytes(data), password)] = key
        return key

    patch = pytest.MonkeyPatch()
    patch.setattr(rsa, "generate_private_key", pooled)
    # The same reasoning for the password hashes: sign-in and every NATS
    # account hash at production cost, which is deliberately slow. The test
    # that checks the bcrypt cost NATS expects puts the real one back.
    patch.setattr(
        security, "_hasher", PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    )
    patch.setattr(nats_runtime, "BCRYPT_ROUNDS", 4)
    patch.setattr(serialization, "load_pem_private_key", parsed)
    yield
    patch.undo()


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    """A directory shaped like a set-up PRTG-NATS installation."""
    runtime = tmp_path / "runtime"
    for name in (
        "certs",
        "private/ssh",
        "credentials",
        "auth-users",
        "probes",
        "iperf",
        "sensor-profiles",
        "conf",
    ):
        (runtime / name).mkdir(parents=True, exist_ok=True)

    # The real templates and on-target scripts, not stand-ins. A hand-written
    # copy would hide exactly what matters: a placeholder the renderer stopped
    # filling in, or a script the platform serves but no longer ships.
    for folder, names in (
        ("config", ("nats-server.conf.template", "mpprobe-config.yaml.template")),
        (
            "bootstrap",
            ("probe-bootstrap.sh.template", "iperf-bootstrap.sh.template"),
        ),
        (
            "libexec",
            (
                "enroll-probe.sh",
                "prtg-nats-probe-helper",
                "iperf-enroll.sh",
                "prtg-nats-iperf-helper",
            ),
        ),
        ("sensors/iperf-throughput/endpoint", ("setup-iperf3-endpoint.sh",)),
    ):
        target = tmp_path / folder
        target.mkdir(parents=True, exist_ok=True)
        for name in names:
            source = REPO_ROOT / folder / name
            assert source.is_file(), f"asset moved; conftest needs updating: {source}"
            (target / name).write_bytes(source.read_bytes())
    (tmp_path / "install-mpp.sh").write_bytes(
        (REPO_ROOT / "install-mpp.sh").read_bytes()
    )

    (tmp_path / ".env").write_text(
        "NATS_FQDN=nats.example.test\n"
        "NATS_PORT=23561\n"
        "NATS_HOST_IP=192.0.2.10\n"
        "CA_HTTP_PORT=80\n"
        "CA_ORGANIZATION=Example Org\n"
        "PRTG_CORE_IP=192.0.2.20\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def template_dir(project_dir: Path) -> Path:
    """Where project_dir put the real templates from the repository.

    Rendering is tested against what actually ships, not a stand-in. Depend on
    this fixture to say out loud that a test renders something.
    """
    return project_dir / "config"


@pytest.fixture
def settings(project_dir: Path) -> Iterator[Settings]:
    overrides = {
        "PRTG_NATS_WEB_PROJECT_DIR": str(project_dir),
        "PRTG_NATS_WEB_ENVIRONMENT": "test",
        "PRTG_NATS_WEB_DATABASE_URL": f"sqlite+aiosqlite:///{project_dir / 'test.db'}",
        "PRTG_NATS_WEB_SESSION_COOKIE_SECURE": "false",
        "PRTG_NATS_WEB_JOB_WORKER_COUNT": "1",
        # The worker and the sync loop are started explicitly by the tests that
        # want them; a background task under every test makes failures hard to
        # attribute.
        "PRTG_NATS_WEB_INVENTORY_SYNC_INTERVAL_SECONDS": "3600",
        # A path that does not exist, so DockerAdapter.available is False and
        # the suite behaves the same whether or not the machine running it has
        # a Docker daemon. Without this, anything that reaches for Docker
        # quietly talks to the developer's real one - which is how a test can
        # pass on one machine and fail on the next for no reason in the diff.
        # The test that deliberately drives the real API brings its own path.
        "PRTG_NATS_WEB_DOCKER_SOCKET": str(project_dir / "no-docker.sock"),
    }
    previous = {key: os.environ.get(key) for key in overrides}
    os.environ.update(overrides)
    get_settings.cache_clear()
    try:
        yield get_settings()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()


@pytest_asyncio.fixture
async def runtime_web_database(settings: Settings) -> Path:
    """A closed, migrated database in the volume, ready to archive or damage."""
    from app.persistence.schema import ensure_schema
    from app.services.auth import AuthService

    settings.database_url = ""
    engine = session_module.create_engine(settings)
    try:
        await ensure_schema(engine)
        async with async_sessionmaker(engine).begin() as session:
            await AuthService(session, settings).create_initial_administrator(
                "admin", "correct-horse-battery"
            )
    finally:
        await engine.dispose()
    return settings.runtime_dir / "web.db"


@pytest_asyncio.fixture
async def session_factory(
    settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = session_module.init_engine(settings)
    async with engine.begin() as connection:
        # Base is imported from app.persistence.models, not app.persistence.base:
        # only the package imports every model module, and metadata holds just
        # the models that have been imported. Taking it from base builds the
        # schema out of whatever a test file happened to import first.
        await connection.run_sync(Base.metadata.create_all)
    yield session_module.get_session_factory()
    await session_module.dispose_engine()


@pytest_asyncio.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session
        await session.commit()


# What `prtg-nats setup` would have printed on the host. Every API test starts
# with it on record, so creating the first administrator is one call away.
SETUP_CODE = "TEST-CODE-FOR-SETUP"


@pytest.fixture
def app(settings: Settings, session_factory: async_sessionmaker[AsyncSession]) -> Any:
    """The API without the background workers.

    create_app() is not used: its lifespan starts the job runner and the
    inventory sync, and an API test should not depend on either.
    """
    from app.services.setup_code import SetupCodeStore

    SetupCodeStore(settings).store(SETUP_CODE)
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError

    from app.api.probe.router import probe_router
    from app.api.v1.router import api_router
    from app.core.errors import (
        AppError,
        app_error_handler,
        unhandled_error_handler,
        validation_error_handler,
    )

    application = FastAPI()
    application.include_router(api_router)
    application.include_router(probe_router)
    application.add_exception_handler(AppError, app_error_handler)
    application.add_exception_handler(RequestValidationError, validation_error_handler)
    application.add_exception_handler(Exception, unhandled_error_handler)
    return application


@pytest_asyncio.fixture
async def client(app: Any) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    ) as http_client:
        yield http_client


def probe_csr(
    common_name: str = "probe.example.test",
) -> tuple[str, ec.EllipticCurvePrivateKey]:
    """A CSR the way the helper builds one: EC P-256, made with the key it signs.

    The subject is whatever the probe chose; the platform names the
    certificate after the probe identity regardless, so a test can pass a
    misleading one to prove that.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode("ascii"), key


def channel_csr_answer(csr_pem: str) -> str:
    encoded = base64.b64encode(csr_pem.encode("ascii")).decode("ascii")
    return f"OK channel-csr\ncsr={encoded}\n"


class ScriptedTransport:
    """A helper transport driven by a lookup table.

    Keyed by command name. A value that is an Exception is raised, anything else
    is returned as the host's answer. Every request is recorded so a test can
    assert on the exchange, not only on the outcome.

    Serves both channels: a probe is recorded under its NATS account and an
    iperf endpoint under its name, which is what ``label`` is for.
    """

    def __init__(self, responses: dict[str, object] | None = None) -> None:
        self.responses: dict[str, object] = responses or {}
        self.calls: list[tuple[str, HelperRequest]] = []

    async def run(
        self, connection: HelperTarget, request: HelperRequest, timeout: int
    ) -> str:
        self.calls.append((connection.label, request))
        default = f"OK {request.command.value}\n"
        if request.command.value == "probe-info":
            # The shipped version, not a written-down one: a helper bump used
            # to fail every test that never mentions a version.
            default += f"helper_version={CURRENT_HELPER_VERSION}\n"
        elif request.command.value == "write-config":
            default = f"OK staged-config {request.arguments[0]}\n"
        elif request.command.value == "activate":
            default = f"OK activated {request.arguments[0]}\n"
        elif request.command.value == "commit":
            default = f"OK committed {request.arguments[0]}\n"
        elif request.command.value == "rollback":
            default = f"OK rolled-back {request.arguments[0]}\n"
        elif request.command.value == "channel-csr":
            # A fresh key per request, as on the probe: an empty answer here
            # would fail every enrolment test that never mentions the channel.
            default = channel_csr_answer(probe_csr()[0])
        answer = self.responses.get(request.command.value, default)
        if isinstance(answer, list):
            if not answer:
                raise AssertionError(
                    f"no scripted response left for {request.command.value}"
                )
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)

    def commands(self) -> list[str]:
        return [request.command.value for _, request in self.calls]

    def nats_session(self) -> dict[str, object]:
        """The login the last staged YAML would produce in NATS /connz."""
        for _, request in reversed(self.calls):
            if request.command.value == "write-config":
                assert request.payload
                fields = dict(
                    line.strip().split(": ", 1)
                    for line in request.payload.splitlines()
                    if line.strip().startswith(("user: ", "client_name: "))
                )
                return {
                    "authorized_user": fields["user"],
                    "name": fields["client_name"],
                    "subscriptions": 7,
                }
        raise AssertionError("no configuration was staged")


@pytest.fixture
def transport() -> ScriptedTransport:
    return ScriptedTransport()


def enable_test_overlay(settings: Settings) -> None:
    from app.infrastructure.overlay import OverlayRuntime, OverlaySettings

    overlay = OverlayRuntime(settings)
    overlay.write_settings(
        OverlaySettings(
            enabled=True,
            endpoint_host="vpn.example.test",
            subnet="10.83.0.0/16",
            default_mode="auto",
        )
    )
    overlay.ensure_hub_key()


def write_probe_inventory(
    project_dir: Path,
    username: str,
    *,
    host: str = "probe.example.test",
    probe_id: str = "11111111-2222-3333-4444-555555555555",
    access_key: str = "ACCESSKEY123",
    probe_name: str = "Example Probe",
    password: str = "0123456789abcdef0123456789abcdef",  # noqa: S107
    sensors: tuple[str, ...] = (),
    endpoints: tuple[str, ...] = (),
) -> None:
    probes = project_dir / "runtime" / "probes"
    (probes / f"{username}.env").write_text(
        f"NATS_USERNAME={username}\n"
        f"SSH_HOST={host}\n"
        "SSH_PORT=22\n"
        "PENDING_TRANSACTION=\n"
        f"PROBE_ID={probe_id}\n"
        f"ACCESS_KEY={access_key}\n"
        f"PROBE_NAME={probe_name}\n",
        encoding="utf-8",
    )
    if sensors:
        (probes / f"{username}.sensors").write_text(
            "\n".join(sensors) + "\n", encoding="utf-8"
        )
    # The sidecar the rollout writes, and the only place the answer to "which
    # endpoints does this probe hold" exists.
    if endpoints:
        (probes / f"{username}.iperf").write_text(
            "\n".join(endpoints) + "\n", encoding="utf-8"
        )
    credentials = project_dir / "runtime" / "credentials"
    (credentials / f"{username}.env").write_text(
        "NATS_FQDN=nats.example.test\n"
        "NATS_PORT=23561\n"
        f"NATS_USERNAME={username}\n"
        f"NATS_PASSWORD={password}\n",
        encoding="utf-8",
    )


def write_sensor(
    project_dir: Path,
    name: str,
    *,
    version: str = "1",
    description: str = "Example sensor",
    script: str = "#!/usr/bin/env python3\nprint('{}')\n",
    iperf_kind: str = "",
    managed_tool: str = "",
    managed_tool_version: str = "",
    managed_tool_fallback_min_version: str = "",
) -> None:
    """A sensor in the catalogue.

    ``iperf_kind`` mirrors SENSOR_IPERF in a real manifest: it is what marks a
    sensor as measuring against a managed endpoint, and therefore what decides
    which sensors an endpoint's credentials are written to and taken from.
    """
    directory = project_dir / "sensors" / name / "script"
    if managed_tool and not managed_tool_version:
        managed_tool_version = "3.21"
    if managed_tool and not managed_tool_fallback_min_version:
        managed_tool_fallback_min_version = "3.18"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.py").write_text(script, encoding="utf-8")
    (project_dir / "sensors" / name / "manifest.env").write_text(
        f"SENSOR_NAME={name}\n"
        f"SENSOR_VERSION={version}\n"
        f"SENSOR_DESCRIPTION={description}\n"
        f"SENSOR_SCRIPT=script/{name}.py\n"
        "SENSOR_PRIVILEGED=\n"
        "SENSOR_REQUIREMENTS=\n"
        "SENSOR_NEEDS_INTERFACE=false\n"
        f"SENSOR_IPERF={iperf_kind}\n"
        f"SENSOR_TOOL={managed_tool}\n"
        f"SENSOR_TOOL_VERSION={managed_tool_version}\n"
        "SENSOR_TOOL_FALLBACK_MIN_VERSION="
        f"{managed_tool_fallback_min_version}\n",
        encoding="utf-8",
    )


def write_tool_artifact(
    project_dir: Path,
    name: str,
    platform: str,
    payload: bytes,
    *,
    version: str = "3.21",
) -> Path:
    """One tiny release-owned artifact for catalogue and rollout tests."""
    root = project_dir / "tools" / name / "artifacts"
    path = root / platform / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "format": 1,
                "tools": {
                    name: {
                        "version": version,
                        "artifacts": {
                            platform: {
                                "path": f"{platform}/{name}",
                                "sha256": digest,
                                "size": len(payload),
                            }
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path
