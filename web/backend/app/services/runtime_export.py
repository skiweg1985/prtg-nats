"""The portable part of a runtime export, shared by the writer and reader."""

from __future__ import annotations

import io
import sqlite3
import tarfile
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import AwareDatetime, BaseModel, Field

from app.core.config import Settings
from app.core.logging import get_logger
from app.infrastructure.certificates import fingerprint_of_pem
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.runtime_files import RuntimeFileStore

MANIFEST = "prtg-nats-export.json"
FORMAT_VERSION = 1
EXCLUDED = {"backups", "archive", "restore-staging"}
DATABASE = "web.db"
SIDECARS = {f"{DATABASE}{suffix}" for suffix in ("-wal", "-shm", "-journal")}
logger = get_logger(__name__)


class Manifest(BaseModel):
    format_version: int | None
    app_version: str | None = Field(default=None, max_length=256)
    git_commit: str | None = Field(default=None, max_length=128)
    created_at: AwareDatetime | None = None
    schema_revision: str | None = None
    probe_count: int | None = None
    account_count: int | None = None
    web_user_count: int | None = None
    ca_sha256: str | None = None


def ca_fingerprint(settings: Settings) -> str | None:
    path = settings.cert_dir / "ca.pem"
    with suppress(OSError, UnicodeError):
        if path.stat().st_size <= 64 * 1024:
            return fingerprint_of_pem(path.read_text(encoding="utf-8"))
    return None


def inventory(settings: Settings, database: Path, manifest: Manifest) -> None:
    """Use the files, even for an archive that claims to know the answer."""
    manifest.probe_count = len(RuntimeFileStore(settings).list_probe_usernames())
    manifest.account_count = len(NatsRuntime(settings).list_accounts())
    manifest.ca_sha256 = ca_fingerprint(settings)
    manifest.web_user_count = None
    manifest.schema_revision = None
    if not database.is_file():
        return
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "alembic_version" in tables:
            revisions = db.execute(
                "SELECT version_num FROM alembic_version LIMIT 2"
            ).fetchall()
            if len(revisions) != 1 or not revisions[0][0]:
                raise ValueError("expected a single Alembic revision")
            manifest.schema_revision = str(revisions[0][0])
        if "web_user" in tables:
            manifest.web_user_count = db.execute(
                "SELECT count(*) FROM web_user"
            ).fetchone()[0]


def write_export(settings: Settings, bundle: tarfile.TarFile) -> None:
    manifest = Manifest(
        format_version=FORMAT_VERSION,
        app_version=settings.git_version or None,
        git_commit=settings.git_commit or None,
        created_at=datetime.now(UTC),
    )
    # Copying web.db and its changing WAL at different times can produce a
    # database that never existed. SQLite's backup API includes committed WAL
    # pages in one standalone file, even while the job runner is writing.
    with TemporaryDirectory(dir=settings.backup_dir) as work:
        source = settings.runtime_dir / DATABASE
        snapshot = Path(work) / DATABASE
        if source.is_file():
            try:
                with (
                    closing(
                        sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
                    ) as db,
                    closing(sqlite3.connect(snapshot)) as target,
                ):
                    db.backup(target)
                snapshot.chmod(0o600)
            except sqlite3.DatabaseError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (
                    sqlite3.SQLITE_CORRUPT,
                    sqlite3.SQLITE_NOTADB,
                ):
                    raise
                # The offline recovery path must still preserve a broken DB.
                logger.warning("cannot snapshot SQLite; saving the original files")
                snapshot.unlink(missing_ok=True)
        try:
            inventory(settings, snapshot, manifest)
        except (sqlite3.DatabaseError, ValueError):
            logger.warning("could not read database metadata for the runtime export")
        for entry in sorted(settings.runtime_dir.iterdir()):
            if entry.name in EXCLUDED:
                continue
            if snapshot.is_file():
                if entry.name in SIDECARS:
                    continue
                if entry.name == DATABASE:
                    entry = snapshot
            bundle.add(entry, arcname=f"runtime/{entry.name}")
        data = manifest.model_dump_json().encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(data)
        info.mode = 0o600
        bundle.addfile(info, io.BytesIO(data))
