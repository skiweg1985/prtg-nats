"""The offline command has no API or job runner to finish its work."""

from __future__ import annotations

import hashlib
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import ops
from app.core.config import Settings
from app.infrastructure import docker
from app.infrastructure.docker import ContainerState, DockerAdapter, StackContainer
from app.services.provisioning import ProvisioningService
from app.services.setup_code import SetupCodeStore
from tests.unit.test_ops_setup_code import CODE


def test_offline_restore(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings.database_url = ""
    adapter = AsyncMock(spec=DockerAdapter)
    adapter.available = True
    adapter.web_api_running.return_value = False
    adapter.inspect.return_value = ContainerState("proxy", exists=False)
    adapter.wait_healthy.return_value = ContainerState(
        "nats", exists=True, running=True, health="healthy"
    )
    monkeypatch.setattr(docker, "DockerAdapter", lambda _: adapter)
    service = ProvisioningService(settings, adapter)
    service.initialise_runtime()
    codes = SetupCodeStore(settings)
    old_code = codes.issue()
    # The only surviving copy may predate the manifest and still have the
    # original checksum beside it, with neither a web database nor a .env.
    archive = settings.project_dir / "old-export.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for entry in settings.runtime_dir.iterdir():
            if entry.name not in ("backups", "archive"):
                bundle.add(entry, arcname=f"runtime/{entry.name}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    Path(f"{archive}.sha256").write_text(f"{digest}  {archive.name}\n")
    (settings.project_dir / ".env").unlink()
    marker = settings.runtime_dir / "after-export"
    marker.touch()
    monkeypatch.setattr("builtins.input", lambda _: "wrong")
    with pytest.raises(SystemExit):
        ops.main(["restore", str(archive)])
    output = capsys.readouterr().out
    assert archive.name in output
    assert str(settings.runtime_dir.resolve()) in output
    assert marker.exists()
    adapter.stop.assert_not_awaited()
    # An unreadable database can be why the operator needs the console.
    database = settings.runtime_dir / "web.db"
    database.write_bytes(b"not a SQLite database")
    ops.main(["restore", str(archive), "--yes"])
    assert not marker.exists()
    assert database.stat().st_mode & 0o777 == 0o600
    assert "prtg-nats setup-code" in caplog.text
    assert not codes.matches(old_code)
    assert not codes.path.exists()
    ops.main(["setup-code", "--if-needed"])
    fresh_code = CODE.search(capsys.readouterr().out)
    assert fresh_code and codes.matches(fresh_code.group(1))
    adapter.restart_web_api.assert_not_awaited()
    adapter.stop.assert_awaited_once_with(StackContainer.NATS)
    adapter.start.assert_awaited_once_with(StackContainer.NATS)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(
            "SELECT actor_name FROM audit_event WHERE action='system.restore'"
        ).fetchone() == ("console",)
    assert len(service.list_backups()) == 1

    (settings.cert_dir / "ca.pem").unlink()
    with pytest.raises(SystemExit):
        ops.main(["restore", str(archive), "--yes"])
    assert "--force" in capsys.readouterr().err
    adapter.stop.assert_awaited_once()
    ops.main(["restore", str(archive), "--force", "--yes"])
    assert (settings.cert_dir / "ca.pem").is_file()


def test_missing_volume_never_creates_a_checkout_runtime(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    settings.runtime_dir_override = settings.project_dir / "other-checkout" / "runtime"
    with pytest.raises(SystemExit):
        ops.main(["restore", "export.tar.gz", "--yes"])
    output = capsys.readouterr()
    assert str(settings.runtime_dir) in output.out
    assert "--force" in output.err
    assert not settings.runtime_dir.exists()
