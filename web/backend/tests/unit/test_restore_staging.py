"""A refused export must not write through a link or outside its workspace."""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory

from alembic import command
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    RestoreChecksumError,
    RestoreInvalidError,
    RestoreJetStreamError,
    RestoreTooLargeError,
    RestoreUnsupportedError,
)
from app.infrastructure.docker import DockerAdapter
from app.persistence.schema import SCRIPT_LOCATION, _alembic_config
from app.services.provisioning import ProvisioningService
from app.services.restore_staging import (
    RestoreStaging,
    _migrated_schema,
    _model_schema,
    exclusive,
)
from app.services.runtime_export import EXCLUDED, MANIFEST

SCRIPTS = ScriptDirectory(str(SCRIPT_LOCATION))
HEAD = SCRIPTS.get_current_head()
# Oldest first, without head: every revision an older export can carry.
OLDER = [
    script.revision for script in SCRIPTS.walk_revisions() if script.revision != HEAD
][::-1]


def _file(bundle: tarfile.TarFile, name: str, data: bytes = b"example") -> None:
    member = tarfile.TarInfo(name)
    member.size = len(data)
    bundle.addfile(member, io.BytesIO(data))


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("runtime/../escape", tarfile.REGTYPE),
        ("runtime/./escape", tarfile.REGTYPE),
        ("/runtime/escape", tarfile.REGTYPE),
        ("runtime//escape", tarfile.REGTYPE),
        ("outside", tarfile.REGTYPE),
        ("runtime/link", tarfile.SYMTYPE),
        ("runtime/link", tarfile.LNKTYPE),
        ("runtime/device", tarfile.CHRTYPE),
        ("runtime/device", tarfile.BLKTYPE),
        ("runtime/pipe", tarfile.FIFOTYPE),
        ("runtime/existing", tarfile.REGTYPE),
        ("runtime/backups/archive", tarfile.REGTYPE),
        ("runtime/archive/state", tarfile.REGTYPE),
        ("runtime/restore-staging/pending", tarfile.REGTYPE),
    ],
)
def test_untrusted_members(settings: Settings, name: str, kind: bytes) -> None:
    path = settings.project_dir / "unsafe.tar.gz"
    with tarfile.open(path, "w:gz") as bundle:
        _file(bundle, "runtime/existing")
        member = tarfile.TarInfo(name)
        member.type = kind
        member.linkname = "runtime/existing"
        bundle.addfile(member)
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError) as error, staging.workspace() as work:
        staging.inspect(path, work)
    assert error.value.details in {
        "unsafe or duplicate tar member",
        "unexpected tar member",
    }
    assert not list(staging.root.iterdir())


def test_gzip_and_limits(settings: Settings) -> None:
    path = settings.project_dir / "export.tar.gz"
    staging = RestoreStaging(settings)
    with tarfile.open(path, "w") as bundle:
        _file(bundle, "runtime/file")
    with pytest.raises(RestoreInvalidError), staging.workspace() as work:
        staging.inspect(path, work)
    with tarfile.open(path, "w:gz") as bundle:
        _file(bundle, "runtime/file", b"x" * 1024)
        _file(bundle, "runtime/other", b"x" * 1024)
    with pytest.raises(RestoreInvalidError) as error, staging.workspace() as work:
        staging.inspect(path, work)
    assert "certs/ca.pem" in error.value.details
    settings.restore_max_members = 1
    with pytest.raises(RestoreTooLargeError), staging.workspace() as work:
        staging.inspect(path, work)
    settings.restore_max_members = 10
    settings.restore_max_uncompressed_bytes = 1536
    with pytest.raises(RestoreTooLargeError), staging.workspace() as work:
        staging.inspect(path, work)


def test_newer_format(settings: Settings) -> None:
    path = settings.project_dir / "new.tar.gz"
    staging = RestoreStaging(settings)
    with tarfile.open(path, "w:gz") as bundle:
        _file(bundle, MANIFEST, b'{"format_version":2}')
    with pytest.raises(RestoreUnsupportedError), staging.workspace() as work:
        staging.inspect(path, work)


@pytest.mark.parametrize(
    "name",
    [
        "credentials/prtg-nats.env",
        "auth-users/prtg-nats.auth",
        "private/ssh/prtg-nats-mpp-admin",
        "web-certs/web-key.pem",
        "private/probe-ca/ca-key.pem",
    ],
)
def test_incomplete_runtime_pairs(settings: Settings, name: str) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    service.ensure_probe_ca()
    (settings.runtime_dir / name).unlink()
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError) as error, staging.workspace() as work:
        staging.inspect(Path(service.export_runtime().archive), work)
    assert (
        "missing or invalid" in error.value.details
        or "incomplete NATS" in error.value.details
    )


def test_extra_pem_block_cannot_be_published_as_the_ca(settings: Settings) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    with (settings.cert_dir / "ca.pem").open("ab") as ca:
        ca.write((settings.private_dir / "ca-key.pem").read_bytes())
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError) as error, staging.workspace() as work:
        staging.inspect(Path(service.export_runtime().archive), work)
    assert "unexpected data in ca.pem" in error.value.details


def _legacy_archive(settings: Settings) -> Path:
    path = settings.project_dir / "old.tar.gz"
    with tarfile.open(path, "w:gz") as bundle:
        for entry in settings.runtime_dir.iterdir():
            if entry.name not in EXCLUDED:
                bundle.add(entry, arcname=f"runtime/{entry.name}")
    return path


def test_legacy_archive_and_unknown_migration(settings: Settings) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    staging = RestoreStaging(settings)
    path = _legacy_archive(settings)
    checksum = Path(f"{path}.sha256")
    checksum.write_text(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
    )
    with staging.workspace() as work:
        preview = staging.inspect(path, work).preview
        assert (
            preview.format_version is preview.app_version is preview.created_at is None
        )
        assert preview.git_commit is preview.web_user_count is None
        assert preview.ca_sha256 and not preview.ca_differs
        assert preview.account_count == 1 and preview.probe_count == 0
        assert staging.root.stat().st_mode & 0o777 == 0o700
    checksum.write_text(
        f"{hashlib.sha256(gzip.decompress(path.read_bytes())).hexdigest()}  {path.name}\n"
    )
    with pytest.raises(RestoreChecksumError), staging.workspace() as work:
        staging.inspect(path, work)
    checksum.unlink()
    with closing(sqlite3.connect(settings.runtime_dir / "web.db")) as db:
        db.execute("CREATE TABLE alembic_version(version_num TEXT)")
        db.execute("INSERT INTO alembic_version VALUES ('unknown-revision')")
        db.commit()
    _legacy_archive(settings)
    with pytest.raises(RestoreUnsupportedError), staging.workspace() as work:
        staging.inspect(path, work)
    with pytest.raises(RestoreUnsupportedError), staging.workspace() as work:
        staging.inspect(Path(service.export_runtime().archive), work)


@pytest.mark.parametrize("revision", OLDER)
def test_legacy_snapshot_includes_committed_roles_in_wal(
    settings: Settings, runtime_web_database: Path, revision: str
) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    command.downgrade(_alembic_config(), revision)
    with closing(sqlite3.connect(runtime_web_database)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE user_role SET role='viewer'")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("UPDATE user_role SET role='administrator'")
        db.commit()
        path = _legacy_archive(settings)
    staging = RestoreStaging(settings)
    with staging.workspace() as work:
        preview = staging.inspect(path, work, require_database=True).preview
        assert preview.schema_revision == revision
        assert preview.web_user_count == 1


def test_replayed_schema_follows_the_revision_chain() -> None:
    assert len(OLDER) == len({*OLDER, HEAD}) - 1 and HEAD
    assert _migrated_schema(HEAD) == _model_schema()
    # prtg_registered_at arrived in d4a2c9e71f3b, prtg_status in ce96a4b83f12,
    # and e8b3f1a26c47 dropped retired_at again.
    before, registration, hidden = (
        _migrated_schema(revision)
        for revision in ("b17d95c5b98e", "d4a2c9e71f3b", "f3a8c61d2b47")
    )
    assert "prtg_registered_at" not in before["probe_record"]
    assert "retired_at" in registration["probe_record"]
    assert "retired_at" not in hidden["probe_record"]
    assert {"prtg_registered_at"} <= hidden["probe_record"]
    assert "prtg_status" not in hidden["probe_record"]
    assert "hidden_sensor_stream" in hidden
    assert "hidden_sensor_stream" not in _migrated_schema("b9d4e2f7a813")


@pytest.mark.parametrize(
    ("revision", "damage"),
    [
        ("f3a8c61d2b47", "ALTER TABLE probe_record DROP COLUMN prtg_registered_at"),
        ("f3a8c61d2b47", "DROP TABLE hidden_sensor_stream"),
        ("b9d4e2f7a813", "DROP TABLE probe_return_channel"),
        ("c1f0a7d4e2b8", "ALTER TABLE probe_observed_state DROP COLUMN refresh_due"),
        ("707972bba671", "DROP TABLE enrollment_token"),
        ("fc92d48b6910", "DROP TABLE job_step"),
    ],
)
def test_older_snapshot_must_have_the_schema_of_its_revision(
    settings: Settings, runtime_web_database: Path, revision: str, damage: str
) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    command.downgrade(_alembic_config(), revision)
    with closing(sqlite3.connect(runtime_web_database)) as db:
        db.execute(damage)
        db.commit()
    path = _legacy_archive(settings)
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError), staging.workspace() as work:
        staging.inspect(path, work)
    assert not list(staging.root.iterdir())


@pytest.mark.parametrize(
    "kind", ["missing", "orphan_wal", "empty", "foreign", "garbage"]
)
def test_refuse_missing_empty_or_foreign_snapshots(
    settings: Settings, kind: str
) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    database = settings.runtime_dir / "web.db"
    if kind == "empty":
        database.touch()
    elif kind == "foreign":
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE changes(id INTEGER)")
    elif kind == "garbage":
        database.write_bytes(b"not a SQLite database")
    elif kind == "orphan_wal":
        (settings.runtime_dir / "web.db-wal").touch()
    path = (
        Path(service.export_runtime().archive)
        if kind == "missing"
        else _legacy_archive(settings)
    )
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError), staging.workspace() as work:
        staging.inspect(path, work)
    assert not list(staging.root.iterdir())


@pytest.mark.parametrize(
    "damage",
    [
        "DROP TABLE job_step",
        "DROP TABLE hidden_sensor_stream",
        "ALTER TABLE web_user DROP COLUMN password_hash",
        "ALTER TABLE probe_record DROP COLUMN prtg_status",
        "DELETE FROM web_user",
        "UPDATE user_role SET role='operator'",
        "UPDATE web_user SET is_active=0",
        "CREATE VIEW extra AS SELECT * FROM web_user",
        "CREATE TRIGGER extra AFTER INSERT ON job BEGIN DELETE FROM web_user; END",
    ],
)
def test_snapshot_must_have_a_working_schema_and_an_active_admin(
    settings: Settings, runtime_web_database: Path, damage: str
) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    with closing(sqlite3.connect(runtime_web_database)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute(damage)
        db.commit()
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError), staging.workspace() as work:
        staging.inspect(Path(service.export_runtime().archive), work)


def test_preview_checks_pages_outside_the_inventory(
    settings: Settings, runtime_web_database: Path
) -> None:
    service = ProvisioningService(settings, DockerAdapter(settings.docker_socket))
    service.initialise_runtime()
    with closing(sqlite3.connect(runtime_web_database)) as db:
        page = db.execute(
            "SELECT rootpage FROM sqlite_master WHERE name='setting'"
        ).fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
    with runtime_web_database.open("r+b") as f:
        f.seek((page - 1) * size)
        f.write(b"\0")
    with closing(sqlite3.connect(runtime_web_database)) as db:
        assert db.execute("SELECT count(*) FROM web_user").fetchone() == (1,)
    staging = RestoreStaging(settings)
    with pytest.raises(RestoreInvalidError) as error, staging.workspace() as work:
        staging.inspect(_legacy_archive(settings), work)
    assert "integrity check" in error.value.details


def test_expiry_removes_only_abandoned_previews(settings: Settings) -> None:
    staging = RestoreStaging(settings)
    with staging.workspace() as work:
        preview = work / "preview.json"
        preview.touch()
    staging.remove_expired()
    assert work.is_dir()
    os.utime(preview, (1, 1))
    with exclusive(staging.root), pytest.raises(ConflictError):
        staging.remove_expired()
    assert work.is_dir()
    staging.pending.mkdir()
    staging.remove_expired()
    assert not work.exists()
    assert staging.pending.is_dir()


def test_jetstream_backup_never_restores_as_runtime(settings: Settings) -> None:
    staging = RestoreStaging(settings)
    # Detect the Docker volume layout even when the file has been renamed.
    path = settings.project_dir / "prtg-nats-runtime-example.tar.gz"
    with tarfile.open(path, "w:gz") as bundle:
        _file(bundle, "./jetstream/$G/streams/messages")
    sidecar = Path(f"{path}.sha256")
    for data in (path.read_bytes(), gzip.decompress(path.read_bytes())):
        sidecar.write_text(f"{hashlib.sha256(data).hexdigest()}  {path.name}\n")
        with pytest.raises(RestoreJetStreamError), staging.workspace() as work:
            staging.inspect(path, work)
    sidecar.write_text(f"{'0' * 64}  {path.name}\n")
    with pytest.raises(RestoreChecksumError), staging.workspace() as work:
        staging.inspect(path, work)


def test_api_and_console_cannot_own_the_same_volume(settings: Settings) -> None:
    with (
        exclusive(settings.runtime_dir),
        pytest.raises(ConflictError),
        exclusive(settings.runtime_dir),
    ):
        pytest.fail("another process could replace a live database")
