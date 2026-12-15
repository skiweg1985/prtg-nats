"""The offline command has no API or job runner to finish its work."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import ops
from app.core.config import Settings
from app.infrastructure import docker
from app.infrastructure.docker import ContainerState, DockerAdapter, StackContainer
from app.services.provisioning import ProvisioningService


def test_offline_restore(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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
    archive = service.export_runtime()
    (settings.project_dir / ".env").unlink()
    marker = settings.runtime_dir / "after-export"
    marker.touch()
    monkeypatch.setattr("builtins.input", lambda _: "wrong")
    with pytest.raises(SystemExit):
        ops.main(["restore", archive.archive])
    output = capsys.readouterr().out
    assert Path(archive.archive).name in output
    assert str(settings.runtime_dir.resolve()) in output
    assert marker.exists()
    adapter.stop.assert_not_awaited()
    # An unreadable database can be why the operator needs the console.
    database = settings.runtime_dir / "web.db"
    database.write_bytes(b"not a SQLite database")
    ops.main(["restore", archive.archive, "--yes"])
    assert not marker.exists()
    adapter.restart_web_api.assert_not_awaited()
    adapter.stop.assert_awaited_once_with(StackContainer.NATS)
    adapter.start.assert_awaited_once_with(StackContainer.NATS)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(
            "SELECT actor_name FROM audit_event WHERE action='system.restore'"
        ).fetchone() == ("console",)
    assert len(service.list_backups()) == 2

    (settings.cert_dir / "ca.pem").unlink()
    with pytest.raises(SystemExit):
        ops.main(["restore", archive.archive, "--yes"])
    assert "--force" in capsys.readouterr().err
    adapter.stop.assert_awaited_once()
    ops.main(["restore", archive.archive, "--force", "--yes"])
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
