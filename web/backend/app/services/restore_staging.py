"""Inspect exactly the files that will be installed, in a private volume directory."""

from __future__ import annotations

import asyncio
import fcntl
import functools
import gzip
import hashlib
import os
import re
import shutil
import sqlite3
import tarfile
import time
import uuid
import zlib
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy import inspect as inspect_schema

from alembic import command
from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NotFoundError,
    RestoreChecksumError,
    RestoreInvalidError,
    RestoreJetStreamError,
    RestoreTooLargeError,
    RestoreUnsupportedError,
    ValidationFailedError,
)
from app.core.logging import get_logger
from app.core.permissions import RoleName
from app.domain.enums import CertificateKind
from app.infrastructure.certificates import read_certificate
from app.infrastructure.runtime_files import NATS_USERNAME_PATTERN
from app.persistence.models import Base
from app.persistence.schema import SCRIPT_LOCATION
from app.services.runtime_export import (
    DATABASE,
    EXCLUDED,
    FORMAT_VERSION,
    MANIFEST,
    SIDECARS,
    Manifest,
    ca_fingerprint,
    inventory,
)

MAX_AGE = 3600
logger = get_logger(__name__)
UPLOAD_ID = r"^[0-9a-f]{32}$"
ACTIVE_ADMIN = (
    "SELECT 1 FROM web_user u JOIN user_role r ON r.user_id = u.id "
    "WHERE u.is_active = 1 AND r.role COLLATE BINARY = :role "
    "AND u.username_folded != '' AND u.password_hash != '' LIMIT 1"
)


class Preview(Manifest):
    archive: str
    sha256: str
    ca_differs: bool | None


class StagedRestore(BaseModel):
    upload_id: str
    preview: Preview


def _private_directory(path: Path) -> None:
    # mkdir(parents=True) applies the mode only to the last component. A tar
    # can omit every directory entry, including private/ and private/ssh/.
    if not path.exists():
        _private_directory(path.parent)
        path.mkdir(mode=0o700)
    elif not path.is_dir():
        raise RestoreInvalidError(details="expected a runtime directory")


def _require_file(path: Path) -> None:
    if not path.is_file() or not 0 < path.stat().st_size <= 16 * 1024 * 1024:
        raise RestoreInvalidError(
            details=f"missing or invalid {path.parent.name}/{path.name}"
        )


def _validate_pair(
    cert: Path, key: Path, kind: CertificateKind, *, optional: bool = False
) -> None:
    # Startup can issue a missing web leaf or probe CA on older installations,
    # but must not silently replace half of a pair.
    if optional and not cert.exists() and not key.exists():
        return
    _require_file(cert)
    _require_file(key)
    if not read_certificate(cert, kind, key_path=key).key_matches:
        raise RestoreInvalidError(details=f"invalid certificate pair: {cert.name}")
    # A PEM reader ignores extra text after a certificate. Only make the
    # certificate itself readable, never an appended key or a second CA.
    pem = cert.read_bytes()
    certificate = x509.load_pem_x509_certificate(pem).public_bytes(Encoding.PEM)
    if pem.strip().replace(b"\r\n", b"\n") != certificate.strip():
        raise RestoreInvalidError(details=f"unexpected data in {cert.name}")
    cert.chmod(0o644)


def _validate_accounts(staged: Settings) -> None:
    # Only the last account is protected from deletion, not a particular name.
    credentials = {path.stem for path in staged.credential_dir.glob("*.env")}
    auth = {path.stem for path in staged.auth_user_dir.glob("*.auth")}
    if not credentials or credentials != auth:
        raise RestoreInvalidError(details="incomplete NATS account files")
    for name in credentials:
        if not NATS_USERNAME_PATTERN.fullmatch(name):
            raise RestoreInvalidError(details="invalid NATS account name")
        _require_file(staged.credential_dir / f"{name}.env")
        _require_file(staged.auth_user_dir / f"{name}.auth")


Schema = dict[str, frozenset[str]]


def _model_schema() -> Schema:
    return {
        name: frozenset(column.name for column in table.columns)
        for name, table in Base.metadata.tables.items()
    }


@functools.cache
def _migrated_schema(revision: str) -> Schema:
    """The tables and columns the migrations had built by this revision.

    Replaying them is the only list that stays right for every revision in
    between: a hand-kept one has to learn each new migration, and a snapshot
    from a revision it forgot is either refused or let through half-built.
    Columns a later revision dropped are part of the answer too, but a
    snapshot that still has extra columns is fine, so only presence counts.
    """
    config = Config()
    config.set_main_option("script_location", str(SCRIPT_LOCATION))
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
            schema = inspect_schema(connection)
            return {
                name: frozenset(column["name"] for column in schema.get_columns(name))
                for name in schema.get_table_names()
                if name != "alembic_version"
            }
    finally:
        engine.dispose()


def _validate_snapshot(database: Path, expected: Schema) -> None:
    # Inspect the WAL too, without opening the installation for writes or
    # letting an empty/foreign database fall through to first-run migrations.
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        # Only the two append-only guards belong to the application. Check the
        # bodies too: a familiar trigger name does not make its SQL trusted.
        allowed = {
            f"CREATE TRIGGER audit_event_no_{action.lower()} BEFORE {action} "
            "ON audit_event BEGIN SELECT RAISE(ABORT, "
            "'audit_event is append-only'); END"
            for action in ("UPDATE", "DELETE")
        }
        for (sql,) in db.execute(
            "SELECT sql FROM sqlite_master WHERE type IN ('trigger', 'view')"
        ):
            if not sql or " ".join(sql.split()) not in allowed:
                raise RestoreInvalidError(details="unexpected database trigger or view")
        if db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
            raise RestoreInvalidError(details="web.db failed the integrity check")
        for name, required in expected.items():
            columns = {
                row[0]
                for row in db.execute(
                    "SELECT c.name FROM sqlite_master m, pragma_table_info(m.name) c "
                    "WHERE m.type='table' AND m.rootpage > 0 AND m.name=?",
                    (name,),
                )
            }
            if not columns.issuperset(required):
                raise RestoreInvalidError(
                    details=f"missing or incomplete table: {name}"
                )
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RestoreInvalidError(details="web.db has broken references")
        if not db.execute(
            ACTIVE_ADMIN, {"role": RoleName.ADMINISTRATOR.value}
        ).fetchone():
            raise RestoreInvalidError(details="web.db has no active administrator")


@contextmanager
def exclusive(directory: Path) -> Iterator[None]:
    """The API and the offline CLI share this volume, even in different containers."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ConflictError(
                params={"resource": "restore"}, details="runtime is busy"
            ) from exc
        yield
    finally:
        os.close(fd)


class _BoundedGzip(gzip.GzipFile):
    """Also bound tar metadata: PAX and GNU headers are read before iteration."""

    limit: int

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or size > 1 << 20 or self.tell() > self.limit:
            raise RestoreTooLargeError()
        return super().read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == os.SEEK_CUR and not offset:  # GzipFile.tell()
            return super().seek(offset, whence)
        if whence or offset < 0 or offset > self.limit:
            raise RestoreTooLargeError()
        return super().seek(offset)


class RestoreStaging:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.runtime_dir / "restore-staging"
        self.pending = self.root / "pending"

    def cleanup(self) -> None:
        # A pending transaction owns its rollback copy until settlement.
        if self.root.is_symlink():
            raise RestoreInvalidError(details="invalid staging directory")
        if self.root.exists():
            for entry in self.root.iterdir():
                if entry.is_dir() and entry != self.pending:
                    shutil.rmtree(entry)

    def remove_expired(self) -> None:
        if not self.root.exists():
            return
        with exclusive(self.root):
            for entry in self.root.iterdir():
                if not re.fullmatch(UPLOAD_ID, entry.name):
                    continue
                record = entry / "preview.json"
                if record.is_file() and time.time() - record.stat().st_mtime >= MAX_AGE:
                    shutil.rmtree(entry)

    async def expire_previews(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(self.remove_expired)
            except ConflictError:
                # Another upload or a restore owns the directory.
                continue
            except OSError:
                logger.exception("could not remove expired restore previews")

    @contextmanager
    def workspace(self) -> Iterator[Path]:
        if self.pending.exists():
            raise ConflictError(params={"resource": "restore"})
        self.cleanup()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        work = self.root / uuid.uuid4().hex
        work.mkdir(mode=0o700)
        try:
            yield work
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise

    def inspect(
        self,
        path: Path,
        work: Path,
        name: str | None = None,
        expected: str | None = None,
        *,
        require_database: bool = False,
    ) -> StagedRestore:
        name = path.name if name is None else name
        if (
            not name
            or len(name) > 255
            or name.startswith(".")
            or not name.isprintable()
            or "/" in name
            or "\\" in name
        ):
            raise ValidationFailedError(fields=["file"], details="invalid archive name")
        try:
            sidecar = Path(f"{path}.sha256")
            if sidecar.exists():
                if (
                    sidecar.is_symlink()
                    or not sidecar.is_file()
                    or sidecar.stat().st_size > 4096
                ):
                    raise RestoreChecksumError()
                fields = sidecar.read_bytes().split()
                if not fields or not re.fullmatch(rb"[a-fA-F0-9]{64}", fields[0]):
                    raise RestoreChecksumError()
                expected = fields[0].decode("ascii")
            with path.open("rb") as source:
                checksum = hashlib.file_digest(source, "sha256").hexdigest()
                mismatch = expected is not None and checksum != expected.lower()
                source.seek(0)
                with _BoundedGzip(fileobj=source, mode="rb") as stream:
                    stream.limit = (
                        self.settings.restore_max_uncompressed_bytes
                        + self.settings.restore_max_members * 4096
                        + 10240
                    )
                    try:
                        manifest = self._extract(stream, work, mismatch=mismatch)
                    except RestoreJetStreamError:
                        if mismatch:
                            # Before checksums described downloads, only JetStream
                            # used the uncompressed Docker tar stream. Never accept
                            # that alternate digest for a runtime export.
                            stream.seek(0)
                            digest = hashlib.sha256()
                            while chunk := stream.read(65536):
                                digest.update(chunk)
                            if not expected or digest.hexdigest() != expected.lower():
                                raise RestoreChecksumError() from None
                        raise
            staged = self.settings.model_copy(
                update={"runtime_dir_override": work / "runtime"}
            )
            self._validate(staged, manifest)
            if require_database and manifest.web_user_count is None:
                raise RestoreInvalidError(
                    details="exports without web.db require offline recovery"
                )
        except (
            tarfile.TarError,
            OSError,
            EOFError,
            zlib.error,
            ValueError,
            sqlite3.Error,
            RecursionError,
            OverflowError,
        ) as exc:
            raise RestoreInvalidError(details="cannot read the runtime export") from exc
        current = ca_fingerprint(self.settings)
        preview = Preview(
            **manifest.model_dump(),
            archive=name,
            sha256=checksum,
            ca_differs=current != manifest.ca_sha256 if current else None,
        )
        (work / "preview.json").write_text(preview.model_dump_json(), encoding="utf-8")
        return StagedRestore(upload_id=work.name, preview=preview)

    def lookup(self, upload_id: str) -> Preview:
        record = self.root / upload_id / "preview.json"
        if not re.fullmatch(UPLOAD_ID, upload_id) or not record.is_file():
            raise NotFoundError.of("restore", upload_id)
        if time.time() - record.stat().st_mtime > MAX_AGE:
            shutil.rmtree(record.parent)
            raise NotFoundError.of("restore", upload_id)
        return Preview.model_validate_json(record.read_bytes())

    def _extract(
        self, stream: gzip.GzipFile, work: Path, *, mismatch: bool
    ) -> Manifest:
        # Stream from gzip rather than tarfile's r|gz: the latter can inflate an
        # entire chunk before a caller sees a header and does not check the CRC.
        seen: set[str] = set()
        total = 0
        manifest = Manifest(format_version=None)
        with tarfile.open(fileobj=stream, mode="r:") as bundle:
            for member in bundle:
                if not seen:
                    # The Docker volume archive starts at '.' or jetstream/;
                    # its name on the operator's disk is not a type guarantee.
                    if member.name == "." or member.name.removeprefix("./").split(
                        "/", 1
                    )[0] in {"jetstream", "source", "$G"}:
                        raise RestoreJetStreamError(
                            details="a JetStream volume backup is not a runtime export"
                        )
                    if mismatch:
                        raise RestoreChecksumError()
                total += member.size
                if (
                    len(seen) >= self.settings.restore_max_members
                    or total > self.settings.restore_max_uncompressed_bytes
                ):
                    raise RestoreTooLargeError()
                parts = member.name.split("/")
                if (
                    member.name in seen
                    or not (
                        member.isdir()
                        or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    )
                    or member.issparse()
                    or member.size < 0
                    or (member.isdir() and member.size != 0)
                    or "\\" in member.name
                    or any(part in ("", ".", "..") for part in parts)
                    or len(parts) > 64
                ):
                    raise RestoreInvalidError(details="unsafe or duplicate tar member")
                seen.add(member.name)
                if member.name == MANIFEST:
                    if member.isdir() or member.size > 64 * 1024:
                        raise RestoreInvalidError(details="invalid manifest")
                    data = bundle.extractfile(member)
                    if data is None:
                        raise RestoreInvalidError()
                    manifest = Manifest.model_validate_json(data.read())
                    if manifest.format_version != FORMAT_VERSION:
                        raise RestoreUnsupportedError()
                    continue
                if (
                    parts[0] != "runtime"
                    or len(parts) < 2
                    or parts[1].casefold() in EXCLUDED
                ):
                    raise RestoreInvalidError(details="unexpected tar member")
                # Rebuild Caddy's document root and copy of the probe CA from
                # the checked certificates and this image's health script.
                if (
                    parts[1].casefold() == "public"
                    or member.name.casefold() == "runtime/web-certs/probe-ca.pem"
                ):
                    continue
                target = work.joinpath(*parts)
                if member.isdir():
                    _private_directory(target)
                    continue
                _private_directory(target.parent)
                data = bundle.extractfile(member)
                if data is None:
                    raise RestoreInvalidError()
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "wb") as output:
                    shutil.copyfileobj(data, output)
        # Read through gzip's trailer. Bound padding as well as file contents.
        while chunk := stream.read(65536):
            if (
                stream.tell()
                > self.settings.restore_max_uncompressed_bytes
                + len(seen) * 4096
                + 10240
            ):
                raise RestoreTooLargeError()
            if chunk.strip(b"\0"):
                raise RestoreInvalidError(details="unexpected data after the archive")
        return manifest

    def _validate(self, staged: Settings, manifest: Manifest) -> None:
        root = staged.runtime_dir
        _validate_pair(
            staged.cert_dir / "ca.pem",
            staged.private_dir / "ca-key.pem",
            CertificateKind.CA,
        )
        _validate_pair(
            staged.cert_dir / "server.pem",
            staged.cert_dir / "server-key.pem",
            CertificateKind.SERVER,
        )
        _validate_pair(
            staged.web_cert_dir / "web.pem",
            staged.web_cert_dir / "web-key.pem",
            CertificateKind.SERVER,
            optional=True,
        )
        _validate_pair(
            staged.probe_ca_dir / "ca.pem",
            staged.probe_ca_dir / "ca-key.pem",
            CertificateKind.CA,
            optional=True,
        )
        _require_file(root / "conf/nats-server.conf")
        _require_file(staged.ssh_key_path)
        _require_file(Path(f"{staged.ssh_key_path}.pub"))
        _validate_accounts(staged)
        # Match provisioning: NATS reads its key and config as their owner;
        # only the subpath mounts and public certificates need wider access.
        for name in ("conf", "certs", "public", "web-certs"):
            (root / name).mkdir(exist_ok=True)
            (root / name).chmod(0o755)
        _private_directory(root / "overlay")
        database = root / DATABASE
        if not database.is_file() and (
            database.exists()
            or manifest.format_version is not None
            or any((root / name).exists() for name in SIDECARS)
        ):
            raise RestoreInvalidError(details="missing or invalid web.db")
        # A WAL may contain committed pages in an old export. Its shared-memory
        # index is disposable and must be rebuilt from the WAL on this host.
        (root / "web.db-shm").unlink(missing_ok=True)
        declared = manifest.schema_revision
        inventory(staged, database, manifest)
        scripts = ScriptDirectory(str(SCRIPT_LOCATION))
        known = {revision.revision for revision in scripts.walk_revisions()}
        if any(
            revision and revision not in known
            for revision in (declared, manifest.schema_revision)
        ):
            raise RestoreUnsupportedError()
        if database.is_file():
            # Unversioned create_all databases can only be adopted at head.
            revision = manifest.schema_revision
            _validate_snapshot(
                database,
                _model_schema()
                if revision in (None, scripts.get_current_head())
                else _migrated_schema(revision),
            )
        if not manifest.ca_sha256:
            raise RestoreInvalidError(details="cannot read CA fingerprint")
