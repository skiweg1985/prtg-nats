"""Read and update the files left by the former shell setup."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import bcrypt
import pytest
from cryptography.hazmat.primitives import serialization
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import NatsRegistryConflictError, RuntimeStateError
from app.infrastructure.nats_runtime import NatsRuntime, hash_password
from app.infrastructure.runtime_files import RuntimeFileStore
from app.services.enrollment import EnrollmentService


@pytest.fixture
def legacy(settings: Settings) -> str:
    settings.auth_user_dir.rmdir()
    password = "example-core-password"
    hashed = hash_password(password)
    (settings.credential_dir / "prtg-nats.env").write_text(
        "NATS_FQDN=nats.example.test\nNATS_PORT=23561\n"
        f"NATS_USERNAME=prtg-nats\nNATS_PASSWORD={password}\n"
    )
    (settings.runtime_dir / "conf/nats-server.conf").write_text(
        'server_name: "prtg-nats-nats"\n'
        "authorization {\n  users: [\n    {\n"
        '      user: "prtg-nats"\n'
        f'      password: "{hashed}"\n'
        "    }\n  ]\n}\n"
    )
    for path in (
        settings.cert_dir / "ca.pem",
        settings.cert_dir / "server.pem",
        settings.cert_dir / "server-key.pem",
        settings.private_dir / "ca-key.pem",
    ):
        path.touch()
    return hashed


async def test_api_startup_recovers_shell_login_and_management_key(
    settings: Settings, legacy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.main import create_app

    for worker in ("InventorySync", "JobRunner", "UpdateCheck", "SensorLogCleanup"):
        monkeypatch.setattr(f"app.main.{worker}.start", AsyncMock())
    config = settings.runtime_dir / "conf/nats-server.conf"
    original = config.read_bytes()
    app = create_app()
    async with app.router.lifespan_context(app):
        entry = settings.auth_user_dir / "prtg-nats.auth"
        assert entry.read_text() == f"prtg-nats\t{legacy}\n"
        assert config.read_bytes() == original
        assert settings.ssh_key_path.is_file()
        assert settings.ssh_key_path.with_suffix(".pub").is_file()


@pytest.mark.parametrize("startup", [False, True])
def test_adding_a_probe_preserves_the_core_login(
    settings: Settings, legacy: str, startup: bool
) -> None:
    health = RuntimeFileStore(settings).health()
    assert health.state == "partial"
    assert health.missing == ("auth-users/prtg-nats.auth",)
    core = settings.credential_dir / "prtg-nats.env"
    original = core.read_bytes()
    config = settings.runtime_dir / "conf/nats-server.conf"
    before = config.read_bytes()
    nats = NatsRuntime(settings)
    assert legacy in nats.render_server_config()
    assert not settings.auth_user_dir.exists()
    if startup:
        nats.ensure_auth_registry()
        nats.ensure_auth_registry()
        assert config.read_bytes() == before
        assert RuntimeFileStore(settings).health().state == "complete"

    nats.create_account("probe-1")
    entry = settings.auth_user_dir / "prtg-nats.auth"
    assert entry.read_text() == f"prtg-nats\t{legacy}\n"
    assert entry.stat().st_mode & 0o777 == 0o600
    assert entry.parent.stat().st_mode & 0o777 == 0o700
    assert 'user: "probe-1"' in config.read_text()
    assert config.read_text().count(legacy) == 1
    assert RuntimeFileStore(settings).health().state == "complete"
    nats.rotate_account("probe-1")
    nats.delete_account("probe-1")
    assert core.read_bytes() == original
    assert bcrypt.checkpw(nats.read_password("prtg-nats").encode(), legacy.encode())
    assert legacy in config.read_text() == nats.render_server_config()


def test_single_authorization_pair_survives_the_first_rotation_snapshot(
    settings: Settings, legacy: str
) -> None:
    config = settings.runtime_dir / "conf/nats-server.conf"
    config.write_text(
        f'authorization {{\n  user: "prtg-nats"\n  password: "{legacy}"\n}}\n'
    )
    nats = NatsRuntime(settings)
    nats.rotate_account("prtg-nats")
    snapshots = list((settings.runtime_dir / "archive").rglob("prtg-nats.auth"))
    assert len(snapshots) == 1
    assert snapshots[0].read_text() == f"prtg-nats\t{legacy}\n"
    assert legacy not in config.read_text()


@pytest.mark.parametrize("operation", ["add", "rotate", "delete"])
def test_failed_config_write_leaves_accounts_usable(
    settings: Settings, legacy: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    nats = NatsRuntime(settings)
    password = nats.create_account("probe-1")
    before = nats.render_server_config()

    def fail(config: str) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(nats, "_write_server_config", fail)
        with pytest.raises(OSError, match="disk full"):
            if operation == "add":
                nats.create_account("probe-2")
            elif operation == "rotate":
                nats.rotate_account("probe-1")
            else:
                nats.delete_account("probe-1")
    assert nats.read_password("probe-1") == password
    assert nats.render_server_config() == before
    assert not nats.account_exists("probe-2")
    assert nats.rotate_account("probe-1") != password


def test_restart_after_kill_between_credential_and_auth_writes(
    settings: Settings, legacy: str
) -> None:
    nats = NatsRuntime(settings)
    nats.ensure_auth_registry()
    original = nats.read_password("prtg-nats")
    # A raised exception would run the context manager's rollback.
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from app.core.config import get_settings
from app.infrastructure.nats_runtime import NatsRuntime
nats = NatsRuntime(get_settings())
nats._write_auth_file = lambda *args: os._exit(42)
nats.rotate_account('prtg-nats')
""",
        ],
        check=False,
    )
    assert process.returncode == 42
    assert nats.read_password("prtg-nats") != original
    NatsRuntime(settings).ensure_auth_registry()
    assert nats.read_password("prtg-nats") == original
    assert legacy in nats.render_server_config()


def test_previously_lost_core_account_is_not_silently_recreated(
    settings: Settings, legacy: str
) -> None:
    nats = NatsRuntime(settings)
    nats.create_account("probe-1")
    config = settings.runtime_dir / "conf/nats-server.conf"
    (settings.auth_user_dir / "prtg-nats.auth").unlink()
    probe_hash = (settings.auth_user_dir / "probe-1.auth").read_text().split()[1]
    config.write_text(f'authorization {{ user: "probe-1" password: "{probe_hash}" }}')
    before = config.read_bytes()
    with pytest.raises(NatsRegistryConflictError):
        nats.ensure_auth_registry()
    with pytest.raises(NatsRegistryConflictError):
        nats.create_account("probe-2")
    assert config.read_bytes() == before
    assert not nats.account_exists("probe-2")
    assert RuntimeFileStore(settings).health().state == "partial"


def test_custom_shell_username_uses_the_original_credential_file(
    settings: Settings, legacy: str
) -> None:
    config = settings.runtime_dir / "conf/nats-server.conf"
    core = settings.credential_dir / "prtg-nats.env"
    for path in (core, config):
        path.write_text(path.read_text().replace("prtg-nats", "custom-core"))
    nats = NatsRuntime(settings)
    nats.write_server_config()
    assert legacy in (settings.auth_user_dir / "custom-core.auth").read_text()
    assert RuntimeFileStore(settings).health().state == "complete"
    assert nats.list_accounts()[0].is_shared
    assert nats.account_exists("custom-core")
    assert nats.rotate_account("custom-core") in core.read_text()
    assert not (settings.credential_dir / "custom-core.env").exists()


@pytest.mark.parametrize("operation", ["add", "rotate", "delete", "rewrite"])
@pytest.mark.parametrize("damage", ["multiple", "partial", "different_hash", "broken"])
def test_ambiguous_registry_refuses_every_write(
    settings: Settings, legacy: str, operation: str, damage: str
) -> None:
    nats = NatsRuntime(settings)
    nats.create_account("probe-1")
    entry = settings.auth_user_dir / "prtg-nats.auth"
    if damage in {"multiple", "partial"}:
        entry.unlink()
        if damage == "multiple":
            (settings.auth_user_dir / "probe-1.auth").unlink()
    elif damage == "different_hash":
        entry.write_text(f"prtg-nats\t{hash_password('other')}\n")
    else:
        config = settings.runtime_dir / "conf/nats-server.conf"
        config.write_text(config.read_text().replace(legacy, "not-a-hash"))

    def files() -> dict[Path, bytes]:
        return {
            path: path.read_bytes()
            for path in settings.runtime_dir.rglob("*")
            if path.is_file()
        }

    before = files()
    with pytest.raises(NatsRegistryConflictError):
        if operation == "add":
            nats.create_account("another")
        elif operation == "rotate":
            nats.rotate_account("probe-1")
        elif operation == "delete":
            nats.delete_account("probe-1")
        else:
            nats.write_server_config()
    assert files() == before


@pytest.mark.parametrize(
    "extra",
    ['permissions: { publish: "example" }', 'user: "second"', 'password: "bad"'],
)
def test_no_partial_match_inside_a_legacy_user(
    settings: Settings, legacy: str, extra: str
) -> None:
    path = settings.runtime_dir / "conf/nats-server.conf"
    path.write_text(path.read_text().replace("    }", f"      {extra}\n    }}"))
    before = path.read_bytes()
    with pytest.raises(NatsRegistryConflictError):
        NatsRuntime(settings).create_account("probe-1")
    assert path.read_bytes() == before
    assert not settings.auth_user_dir.exists()


async def test_first_invitation_fills_only_a_missing_management_pair(
    settings: Settings, db: AsyncSession
) -> None:
    key = settings.ssh_key_path
    key.parent.rmdir()
    enrollment = EnrollmentService(db, settings)
    public = enrollment.management_public_key()
    private = key.read_bytes()
    parsed = serialization.load_ssh_private_key(private, password=None)
    expected = parsed.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    assert public == f"{expected.decode()} prtg-nats-mpp-admin@nats.example.test"
    assert public.startswith("ssh-ed25519 ")
    assert key.parent.stat().st_mode & 0o777 == 0o700
    assert key.stat().st_mode & 0o777 == 0o600
    assert key.with_suffix(".pub").stat().st_mode & 0o777 == 0o644
    settings.ssh_known_hosts_path.write_text("# existing host keys\n")
    assert enrollment.management_public_key() == public
    assert settings.ssh_known_hosts_path.read_text() == "# existing host keys\n"
    assert settings.ssh_known_hosts_path.stat().st_mode & 0o777 == 0o600
    key.with_suffix(".pub").unlink()
    with pytest.raises(RuntimeStateError):
        enrollment.management_public_key()
    assert key.read_bytes() == private


def test_probe_reconfiguration_preserves_shell_inventory(settings: Settings) -> None:
    probe = settings.probe_dir / "probe-1.env"
    probe.write_text(
        "NATS_USERNAME=probe-1\nSSH_HOST=probe.example.test\nSSH_PORT=2222\n"
        "PENDING_TRANSACTION=previous\nPROBE_ID=11111111-2222-3333-4444-555555555555\n"
        "ACCESS_KEY=example-access-key\nPROBE_NAME=Example Probe\n"
        "OVERLAY_ADDRESS=192.0.2.5\nOVERLAY_PUBLIC_KEY=example-public-key=\n"
        "OVERLAY_MODE=auto\nOVERLAY_LAST_STATE=up\n"
        "OVERLAY_LAST_STATE_AT=2026-01-02T03:04:05Z\n"
        "NATS_HOST_OVERRIDE=198.51.100.8\nPRTG_OBJECT_ID=1234\n"
    )
    probe.with_suffix(".sensors").write_text("iperf-throughput\nwlan-auth\n")
    probe.with_suffix(".iperf").write_text("north\nsouth\n")
    probe.with_suffix(".profiles").write_text("wlan-auth/guest\nwlan-auth/staff\n")
    before = {path: path.read_bytes() for path in settings.probe_dir.iterdir()}
    runtime = RuntimeFileStore(settings)
    inventory = runtime.read_probe("probe-1")
    assert inventory.assigned_sensors == ("iperf-throughput", "wlan-auth")
    assert inventory.known_iperf_endpoints == ("north", "south")
    assert inventory.on_overlay and inventory.overlay_last_state_at
    assert inventory.nats_host_override == "198.51.100.8"
    assert inventory.prtg_object_id == "1234"
    runtime.write_probe_inventory(
        nats_username=inventory.nats_username,
        ssh_host=inventory.ssh_host,
        ssh_port=inventory.ssh_port,
        pending_transaction=inventory.pending_transaction or "",
        probe_id=inventory.probe_id or "",
        access_key=runtime.read_access_key("probe-1") or "",
        probe_name=inventory.probe_name or "",
    )
    runtime.remember_sensor("probe-1", "wlan-auth")
    runtime.remember_iperf("probe-1", "north")
    runtime.assign_profile("probe-1", "wlan-auth", "guest")
    assert runtime.read_probe("probe-1") == inventory
    assert runtime.assigned_profiles("probe-1", "wlan-auth") == ("guest", "staff")
    assert {path: path.read_bytes() for path in settings.probe_dir.iterdir()} == before
