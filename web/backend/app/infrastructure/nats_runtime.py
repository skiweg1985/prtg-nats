"""NATS accounts and server configuration, natively.

Replaces the retired manage-users.sh and the rendering half of common.sh. The
file formats stay byte-compatible - runtime/credentials/USER.env,
runtime/auth-users/USER.auth and runtime/conf/nats-server.conf - so everything that
reads them today keeps working.

bcrypt comes from the Python library instead of a throwaway nats-box
container, which removes the last reason this path needed Docker.
"""

from __future__ import annotations

import fcntl
import hashlib
import re
import secrets
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import bcrypt

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    NatsRegistryConflictError,
    NotFoundError,
    RuntimeStateError,
)
from app.infrastructure.runtime_files import NATS_USERNAME_PATTERN, RuntimeFileStore

# Same shape the shell validated before trusting a hash.
BCRYPT_PATTERN = re.compile(r"^\$2[abxy]\$[0-9]{2}\$[./A-Za-z0-9]{53}$")
# The NATS server rejects cost factors above 11 by default ("2a too expensive")
# is not the issue - nats server passwd uses 11, and we match it.
BCRYPT_ROUNDS = 11

AUTH_PLACEHOLDER = "@@NATS_AUTH_USERS@@"


def _replace_private(path: Path, content: str) -> None:
    # Never truncate the live file: the undo log keeps its previous inode.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content.encode("utf-8"))
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# Only the subset the shell and the platform emit. In particular, a custom
# permissions block cannot be represented in a two-column .auth file.
_AUTHORIZATION = re.compile(
    r"(?m)^[ \t]*authorization\s*[:=]?\s*"
    r"(?:\{\s*users\s*[:=]\s*\[([^]]*)\]\s*\}|(\{[^{}]*\}))"
)
_USER = re.compile(r'\{\s*user\s*:\s*"([^"]+)"\s*,?\s*password\s*:\s*"([^"]+)"\s*\}')


def _configured_users(config: str) -> dict[str, str]:
    # A bcrypt hash can itself contain //.
    config = re.sub(r"(?m)^[ \t]*(?:#|//).*", "", config)
    section = _AUTHORIZATION.search(config)
    if not section or re.search(
        r"""(?:^|[\s{,])["']?"""
        r"(?:authorization|users?|password|permissions|include|accounts)\b",
        config[: section.start()] + config[section.end() :],
        re.IGNORECASE,
    ):
        raise NatsRegistryConflictError(
            details="unsupported NATS authorization section"
        )

    users: dict[str, str] = {}
    # Older single-account configs may put the pair directly in authorization.
    remaining = (section[1] if section[1] is not None else section[2]).strip()
    while remaining:
        entry = _USER.match(remaining)
        if (
            not entry
            or not NATS_USERNAME_PATTERN.fullmatch(entry[1])
            or not BCRYPT_PATTERN.fullmatch(entry[2])
            or entry[1] in users
        ):
            raise NatsRegistryConflictError(details="ambiguous NATS user list")
        users[entry[1]] = entry[2]
        remaining = remaining[entry.end() :].lstrip().removeprefix(",").lstrip()
    if not users:
        raise NatsRegistryConflictError(details="empty NATS user list")
    return users


@dataclass(frozen=True, slots=True)
class NatsAccount:
    username: str
    is_shared: bool  # the core/legacy account, as opposed to a per-probe one
    has_auth_entry: bool
    credential_path: str


def generate_password() -> str:
    """64 hex characters, like `openssl rand -hex 32` before it."""
    return secrets.token_hex(32)


def hash_password(password: str) -> str:
    hashed = bcrypt.hashpw(
        password.encode("ascii"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS, prefix=b"2a")
    ).decode("ascii")
    if not BCRYPT_PATTERN.match(hashed):
        raise RuntimeStateError(details="generated bcrypt hash has an unexpected shape")
    return hashed


class NatsRuntime:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._runtime = RuntimeFileStore(settings)
        self._config = settings.runtime_dir / "conf" / "nats-server.conf"
        self._pending = settings.runtime_dir / ".nats-account-pending"

    # --- Reading ------------------------------------------------------------

    def list_accounts(self) -> list[NatsAccount]:
        accounts: list[NatsAccount] = []
        for username, path in self._runtime.nats_credential_paths().items():
            accounts.append(
                NatsAccount(
                    username=username,
                    is_shared=path.stem == "prtg-nats",
                    has_auth_entry=(
                        self._settings.auth_user_dir / f"{username}.auth"
                    ).is_file(),
                    credential_path=str(path),
                )
            )
        return accounts

    def account_exists(self, username: str) -> bool:
        return self._runtime.credential_exists(username)

    def _credential_path(self, username: str) -> Path:
        path = self._runtime.nats_credential_paths().get(username)
        if path is None:
            raise NotFoundError.of("nats_account", username)
        return path

    # --- File writers (same formats as the shell) ---------------------------

    def _write_credential_file(self, path: Path, username: str, password: str) -> None:
        content = (
            f"NATS_FQDN={self._fqdn()}\n"
            f"NATS_PORT={self._port()}\n"
            f"NATS_USERNAME={username}\n"
            f"NATS_PASSWORD={password}\n"
            "NATS_CA_PATH=/etc/paessler/mpprobe/certs/nats-docker-ca.pem\n"
        )
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _replace_private(path, content)

    def _write_auth_file(self, path: Path, username: str, password_hash: str) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        _replace_private(path, f"{username}\t{password_hash}\n")

    # --- Server configuration ----------------------------------------------

    def _checked_registry(self, *, migrate: bool = False) -> dict[str, str]:
        try:
            return self._read_registry(migrate=migrate)
        except (UnicodeError, OSError) as exc:
            raise NatsRegistryConflictError(
                details="cannot read NATS account files"
            ) from exc

    def _read_registry(self, *, migrate: bool) -> dict[str, str]:
        entries: dict[str, str] = {}
        for auth_path in self._settings.auth_user_dir.glob("*.auth"):
            line = auth_path.read_text(encoding="utf-8").removesuffix("\n")
            username, _, password_hash = line.partition("\t")
            if (
                username != auth_path.stem
                or not NATS_USERNAME_PATTERN.fullmatch(username)
                or not BCRYPT_PATTERN.fullmatch(password_hash)
            ):
                raise NatsRegistryConflictError(
                    details=f"invalid NATS auth entry in {auth_path.name}"
                )
            entries[username] = password_hash

        credentials: set[str] = set()
        for path in self._settings.credential_dir.glob("*.env"):
            content = path.read_text(encoding="utf-8")
            names = re.findall(r"(?m)^NATS_USERNAME=(.*)$", content)
            passwords = re.findall(r"(?m)^NATS_PASSWORD=(.*)$", content)
            name = names[0] if len(names) == 1 else ""
            if (
                not NATS_USERNAME_PATTERN.fullmatch(name)
                or path.stem not in (name, "prtg-nats")
                or name in credentials
                or len(passwords) != 1
                or not passwords[0]
            ):
                raise NatsRegistryConflictError(
                    details=f"invalid NATS credential in {path.name}"
                )
            credentials.add(name)

        if not self._config.exists():
            if (
                entries
                or credentials
                or (self._settings.runtime_dir / "nats-server.conf").exists()
            ):
                raise NatsRegistryConflictError(details="missing conf/nats-server.conf")
            return {}  # First account during setup.

        configured = _configured_users(self._config.read_text(encoding="utf-8"))
        if credentials != configured.keys() or (entries and entries != configured):
            raise NatsRegistryConflictError(
                details="NATS configuration, credentials and auth entries disagree"
            )
        if not entries:
            if len(configured) != 1:
                raise NatsRegistryConflictError(
                    details="multiple unregistered NATS users"
                )
            if migrate:
                ((name, password_hash),) = configured.items()
                self._write_auth_file(
                    self._settings.auth_user_dir / f"{name}.auth", name, password_hash
                )
        return configured

    @contextmanager
    def _locked_registry(self) -> Iterator[dict[str, str]]:
        # Account creation is synchronous in the API, rotation runs in a worker
        # and the recovery CLI has no job locks. Serialise the whole rewrite.
        lock = self._settings.runtime_dir / ".nats-accounts.lock"
        lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock.touch(mode=0o600, exist_ok=True)
        with lock.open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self._undo_interrupted_change()
            yield self._checked_registry(migrate=True)

    def _undo_interrupted_change(self) -> None:
        if not self._pending.is_dir():
            return
        for saved in self._pending.iterdir():
            if saved.name == self._config.name:
                path = self._config
            elif saved.suffix == ".env" and NATS_USERNAME_PATTERN.fullmatch(saved.stem):
                path = self._settings.credential_dir / saved.name
            elif saved.suffix == ".auth" and NATS_USERNAME_PATTERN.fullmatch(
                saved.stem
            ):
                path = self._settings.auth_user_dir / saved.name
            else:
                raise NatsRegistryConflictError(details="invalid account undo record")
            # Validated account files are never empty. A zero-byte marker
            # means that the interrupted operation created this file.
            if saved.stat().st_size == 0:
                path.unlink(missing_ok=True)
            else:
                saved.replace(path)
            # Renaming a hard link over the same inode is a no-op.
            saved.unlink(missing_ok=True)
        self._pending.rmdir()

    @contextmanager
    def _account_change(self, credential: Path, auth: Path) -> Iterator[None]:
        # Publish the entire undo log before the first change. Hard links on
        # the runtime volume allow rollback even when a write fills the disk.
        with tempfile.TemporaryDirectory(dir=self._settings.runtime_dir) as tmp:
            undo = Path(tmp) / "undo"
            undo.mkdir(mode=0o700)
            for path in (credential, auth, self._config):
                saved = undo / path.name
                if path.exists():
                    saved.hardlink_to(path)
                else:
                    saved.touch(mode=0o600)
            undo.rename(self._pending)
            try:
                yield
                self._pending.rename(undo)
            except BaseException:
                self._undo_interrupted_change()
                raise

    def ensure_auth_registry(self) -> None:
        """Recover the single shell account at startup, without a config reload."""
        if self._config.is_file() or self._pending.is_dir():
            with self._locked_registry():
                pass

    def render_server_config(self) -> str:
        """Offline verification must not write even a recoverable legacy entry."""
        return self._render(self._checked_registry())

    def _render(self, entries: dict[str, str]) -> str:
        template_path = self._settings.template_dir / "nats-server.conf.template"
        if not template_path.is_file():
            raise RuntimeStateError(
                params={"path": str(template_path)},
                details="nats-server.conf.template is missing",
            )
        if not entries:
            raise RuntimeStateError(details="no NATS auth users found")

        blocks = []
        for index, (username, password_hash) in enumerate(sorted(entries.items())):
            comma = "," if index < len(entries) - 1 else ""
            blocks.append(
                "    {\n"
                f'      user: "{username}"\n'
                f'      password: "{password_hash}"\n'
                f"    }}{comma}"
            )

        server_name = f"prtg-nats-{_host_label(self._fqdn())}"
        rendered = []
        for line in template_path.read_text(encoding="utf-8").splitlines():
            if line.strip() == AUTH_PLACEHOLDER:
                rendered.extend(blocks)
            else:
                line = line.replace("@@NATS_PORT@@", str(self._port()))
                rendered.append(line.replace("@@SERVER_NAME@@", server_name))
        config = "\n".join(rendered) + "\n"
        if _configured_users(config) != entries:
            raise NatsRegistryConflictError(details="template lost NATS users")
        return config

    def write_server_config(self) -> None:
        with self._locked_registry() as entries:
            self._write_server_config(self._render(entries))

    def _write_server_config(self, config: str) -> None:
        path = self._config
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o755)
        _replace_private(path, config)

    # --- Account operations -------------------------------------------------

    def create_account(self, username: str) -> str:
        """Create the account files and rewrite the server config.

        Returns the cleartext password once - the caller hands it to whatever
        needs it now; afterwards the credential file is the only copy.
        """
        self._require_valid(username)
        with self._locked_registry() as entries:
            path = self._settings.credential_dir / f"{username}.env"
            if username in entries or path.exists():
                raise ConflictError(
                    params={"resource": "nats_account", "username": username},
                    details="NATS account already exists",
                )
            self._snapshot(f"user-add-{username}")
            return self._set_password(entries, username, path)

    def rotate_account(self, username: str) -> str:
        self._require_valid(username)
        with self._locked_registry() as entries:
            path = self._credential_path(username)
            self._snapshot(f"user-rotate-{username}")
            return self._set_password(entries, username, path)

    def _rotation_path(self, username: str, transaction: str) -> Path:
        self._require_valid(username)
        if not re.fullmatch(r"web-[0-9a-f]{16}", transaction):
            raise ConflictError(details="not a platform configuration transaction")
        return self._settings.runtime_dir / "archive" / f"{transaction}-{username}"

    def rotate_for_probe(self, username: str, transaction: str, password: str) -> None:
        target = self._rotation_path(username, transaction)
        with self._locked_registry() as entries:
            path = self._credential_path(username)
            snapshot = self._snapshot(f"user-rotate-{username}")
            # Publish the recovery record before the first write. A restarted
            # worker can undo this rotation without copying the new password.
            _replace_private(
                snapshot / "candidate", hashlib.sha256(password.encode()).hexdigest()
            )
            snapshot.rename(target)
            self._set_password(entries, username, path, password)

    def has_rotation(self, username: str, transaction: str) -> bool:
        return self._rotation_path(username, transaction).is_dir()

    def restore_rotation(self, username: str, transaction: str) -> bool:
        snapshot = self._rotation_path(username, transaction)
        if not snapshot.is_dir():
            return False
        with self._locked_registry() as entries:
            credential = self._credential_path(username)
            auth = self._settings.auth_user_dir / f"{username}.auth"
            previous = (snapshot / credential.parent.name / credential.name).read_text()
            saved = (snapshot / auth.parent.name / auth.name).read_text()
            if credential.read_text() == previous and auth.read_text() == saved:
                return True  # A previous attempt may still need the reload.
            current = hashlib.sha256(self.read_password(username).encode()).hexdigest()
            if current != (snapshot / "candidate").read_text():
                raise ConflictError(details="NATS account changed during rotation")
            owner, _, old_hash = saved.removesuffix("\n").partition("\t")
            if owner != username or not BCRYPT_PATTERN.fullmatch(old_hash):
                raise NatsRegistryConflictError(
                    details="invalid NATS rotation snapshot"
                )
            entries[username] = old_hash
            with self._account_change(credential, auth):
                _replace_private(credential, previous)
                _replace_private(auth, saved)
                self._write_server_config(self._render(entries))
            return True

    def _set_password(
        self,
        entries: dict[str, str],
        username: str,
        path: Path,
        password: str | None = None,
    ) -> str:
        password = password or generate_password()
        entries[username] = hash_password(password)
        config = self._render(entries)
        auth = self._settings.auth_user_dir / f"{username}.auth"
        with self._account_change(path, auth):
            self._write_credential_file(path, username, password)
            self._write_auth_file(auth, username, entries[username])
            self._write_server_config(config)
        return password

    def is_last_account(self, username: str) -> bool:
        """Whether deleting this account would leave the server without one.

        Public because a caller that deletes an account as the final step of
        a longer sequence has to be able to ask before it starts - by the
        time delete_account refuses, the earlier steps have already happened.
        """
        return not [
            account
            for account in self.list_accounts()
            if account.username != username and account.has_auth_entry
        ]

    def delete_account(self, username: str) -> None:
        self._require_valid(username)
        with self._locked_registry() as entries:
            path = self._credential_path(username)
            if (self._settings.probe_dir / f"{username}.env").is_file():
                raise ConflictError(
                    params={"resource": "nats_account", "username": username},
                    details="a probe is still enrolled for this account",
                )
            if len(entries) == 1:
                raise ConflictError(
                    params={"resource": "nats_account"},
                    details="refusing to remove the last NATS account",
                )
            self._snapshot(f"user-delete-{username}")
            del entries[username]
            config = self._render(entries)
            auth = self._settings.auth_user_dir / f"{username}.auth"
            with self._account_change(path, auth):
                path.unlink()
                auth.unlink()
                self._write_server_config(config)

    def read_password(self, username: str) -> str:
        """The cleartext password, for the deployment path and for an audited
        reveal. Never returned by a list endpoint."""
        self._require_valid(username)
        path = self._credential_path(username)
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("NATS_PASSWORD="):
                return line.partition("=")[2].strip()
        raise RuntimeStateError(
            params={"path": str(path)}, details="credential file has no password line"
        )

    # --- Helpers ------------------------------------------------------------

    def _snapshot(self, reason: str) -> Path:
        """Copy auth-users/, credentials/ and the config aside before changing
        them - the rollback the shell tooling kept, preserved."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = self._settings.runtime_dir / "archive" / f"{stamp}-{reason}"
        target.mkdir(parents=True, exist_ok=True)
        target.chmod(0o700)
        for source in (self._settings.auth_user_dir, self._settings.credential_dir):
            if source.is_dir():
                shutil.copytree(source, target / source.name, dirs_exist_ok=True)
        if self._config.is_file():
            shutil.copy2(self._config, target / "nats-server.conf")
        return target

    @staticmethod
    def _require_valid(username: str) -> None:
        if not NATS_USERNAME_PATTERN.match(username):
            raise NotFoundError.of("nats_account", username)

    def _fqdn(self) -> str:
        site = self._runtime.site_settings()
        if not site.nats_fqdn:
            raise RuntimeStateError(details="NATS_FQDN is not configured in .env")
        return site.nats_fqdn

    def _port(self) -> int:
        return self._runtime.site_settings().nats_port


def _host_label(host: str) -> str:
    """Same derivation as mpp_host_label in the retired shell library."""
    if re.match(r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$", host):
        host = host.replace(".", "-")
    else:
        host = host.split(".")[0]
    host = host.lower()
    host = re.sub(r"[^a-z0-9-]", "-", host).strip("-")
    return host or "probe"
