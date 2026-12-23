"""The invitation channel.

Three routes here are reachable without a session, because a host being
enrolled has no identity yet. That makes the token the entire authorisation,
so what these tests hold is narrow and blunt: the token is single-use, it
expires, it never appears in the database in the clear, an invalid one cannot
be told apart from an expired one, and the script it hands out cannot be
talked into serving an arbitrary file.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from cryptography.x509.verification import PolicyBuilder, Store
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ProbeRejectedError
from app.core.permissions import RoleName
from app.infrastructure import nats
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.nats import NatsMonitoringClient
from app.infrastructure.nats_runtime import NatsRuntime
from app.infrastructure.probe_helper import HelperRequest, ProbeHelperClient
from app.infrastructure.probe_helper.protocol import CURRENT_HELPER_VERSION
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.infrastructure.trusted_cas import TrustedCaStore, parse_upload
from app.persistence.models.inventory import EnrollmentToken
from app.services.events import get_broadcaster
from app.workers.job_runner import JobRunner
from tests.certificates import as_pem, make_certificate
from tests.conftest import (
    SETUP_CODE,
    ScriptedTransport,
    channel_csr_answer,
    enable_test_overlay,
    probe_csr,
    write_probe_inventory,
)

PASSWORD = "correct-horse-battery"


@pytest.fixture(autouse=True)
def _nats_accepts_the_probe(
    monkeypatch: pytest.MonkeyPatch, transport: ScriptedTransport
) -> None:
    def connz(_client: AsyncClient, path: str) -> dict:
        if "write-config" not in transport.commands():
            return {"connections": []}
        return {"connections": [transport.nats_session()]}

    monkeypatch.setattr(
        NatsMonitoringClient,
        "_get",
        AsyncMock(side_effect=connz),
    )


def _build_runner(settings: Settings, transport: ScriptedTransport) -> JobRunner:
    return JobRunner(
        settings=settings,
        broadcaster=get_broadcaster(),
        runtime=RuntimeFileStore(settings),
        helper=ProbeHelperClient(transport),
        catalog=SensorCatalog(settings.sensor_source_dir),
        docker=DockerAdapter(settings.docker_socket),
    )


async def _drain(runner: JobRunner, *, rounds: int = 12) -> None:
    """Run the queued enrolment to completion without the polling loop."""
    for _ in range(rounds):
        if not await runner._claim_and_run():
            return


async def _sign_in(
    client: AsyncClient, role: RoleName = RoleName.ADMINISTRATOR
) -> None:
    first = await client.post(
        "/api/v1/auth/setup",
        json={"setup_code": SETUP_CODE, "username": "admin", "password": PASSWORD},
    )
    assert first.status_code == 201, first.text
    if role is RoleName.ADMINISTRATOR:
        return
    created = await client.post(
        "/api/v1/users",
        json={
            "username": role.value,
            "password": PASSWORD,
            "roles": [role.value],
            "must_change_password": False,
        },
    )
    assert created.status_code == 201, created.text
    await client.post("/api/v1/auth/logout")
    signed_in = await client.post(
        "/api/v1/auth/login", json={"username": role.value, "password": PASSWORD}
    )
    assert signed_in.status_code == 200, signed_in.text


async def _initialise(project_dir: Path) -> None:
    """A runtime with a CA and a management key, which an invitation needs."""
    from app.core.config import get_settings
    from app.infrastructure.docker import DockerAdapter
    from app.services.provisioning import ProvisioningService

    settings = get_settings()
    ProvisioningService(settings, DockerAdapter(settings)).initialise_runtime()


async def _invite(client: AsyncClient, **overrides: object) -> dict:
    body = {"nats_username": "mpp-berlin", "probe_name": "Berlin"} | overrides
    response = await client.post("/api/v1/probes/enrollment/tokens", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def test_an_invitation_returns_a_command_and_the_ca_fingerprint(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)

    issued = await _invite(client)

    assert issued["token"]
    certificates = (await client.get("/api/v1/certificates")).json()
    ca = next(cert for cert in certificates if cert["kind"] == "ca")
    assert issued["ca_fingerprint"] == ca["sha256"]
    pem = (project_dir / "runtime" / "certs" / "ca.pem").read_bytes()
    assert issued["ca_sha256"] == hashlib.sha256(pem).hexdigest()
    command = issued["command"]
    # The command verifies the downloaded file before trusting it for TLS.
    assert "http://nats.example.test/nats-ca.pem" in command
    assert issued["ca_sha256"] in command
    assert "sha256sum -c -" in command
    assert f"/enroll/{issued['token']}/bootstrap.sh" in command
    assert "--cacert" in command
    # As words, not as substrings: the token is part of this command and
    # secrets.token_urlsafe puts a literal "-k" in roughly one of a
    # hundred, which failed this assertion for a reason nobody could see.
    assert "-k" not in command.split() and "--insecure" not in command.split()


async def test_the_one_liner_path_is_one_the_proxy_actually_forwards(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The two halves of the public URL live in different files.

    The command says https://host:9443/enroll/... ; the API serves
    /api/v1/enroll/... ; Caddy bridges the two. Nothing in either file knows
    about the other, so this compares them - the first real enrolment failed
    with a 404 for exactly this reason.
    """
    import re as _re

    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    caddyfile = (Path(__file__).resolve().parents[3] / "Caddyfile").read_text(
        encoding="utf-8"
    )

    # The proxy forwards /enroll/* ...
    assert _re.search(r"handle\s+/enroll/\*", caddyfile), (
        "the proxy no longer forwards the path the one-liner uses"
    )
    # ... and rewrites it onto the API prefix the routes are actually mounted at.
    assert _re.search(r"rewrite\s+\*\s+/api/v1\{uri\}", caddyfile), (
        "the proxy forwards /enroll/* without rewriting it onto /api/v1"
    )
    assert "/enroll/" in issued["command"]
    assert "/api/v1/" not in issued["command"]


@pytest.mark.parametrize(
    "probe_name",
    ["Testprobe 191", "probe/one", "-leading-hyphen", "a" * 129, ""],
)
async def test_an_unusable_probe_name_is_refused_before_anything_happens(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    probe_name: str,
) -> None:
    """The renderer refuses these names too - but far too late.

    By then the invitation is redeemed, the NATS account created and the
    inventory written, and the operator is looking at a half-finished
    enrolment because of a space in a name. Found while enrolling a real
    probe as "Testprobe 191".
    """
    await _sign_in(client)
    await _initialise(project_dir)

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin", "probe_name": probe_name},
    )
    assert response.status_code == 422, response.text
    assert "probe_name" in str(response.json()["error"].get("fields"))

    # And nothing was created on the way to refusing.
    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []
    assert (await client.get("/api/v1/credentials")).json() == [
        account
        for account in (await client.get("/api/v1/credentials")).json()
        if account["username"] != "mpp-berlin"
    ]


async def test_a_host_that_is_already_enrolled_is_refused(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """One host, one inventory entry.

    The management access lives on the host, not in the entry. A second entry
    for the same address shares it, and retiring either one revokes it for
    both - the survivor then reads as unreachable while still connected to
    NATS. Reproduced on a real installation before this check existed.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    write_probe_inventory(project_dir, "mpp-berlin", host="192.0.2.10")

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin-two", "expected_host": "192.0.2.10"},
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "probe.host_already_enrolled"
    # Names the entry in the way, so the operator can decide what to do with
    # it rather than go looking.
    assert error["params"]["probe"] == "mpp-berlin"
    assert error["params"]["host"] == "192.0.2.10"

    # Nothing was created on the way to refusing.
    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []


async def test_re_enrolling_the_same_probe_is_still_allowed(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The normal case: a probe that was rebuilt, under the account it had."""
    await _sign_in(client)
    await _initialise(project_dir)
    write_probe_inventory(project_dir, "mpp-berlin", host="192.0.2.10")

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-berlin", "expected_host": "192.0.2.10"},
    )
    assert response.status_code == 201, response.text


async def test_a_second_open_invitation_for_the_same_account_is_refused(
    client: AsyncClient,
    project_dir: Path,
) -> None:
    """Two open invitations redeemed on two hosts would overwrite each other
    under one name - and the operator holding the older command would never
    learn why."""
    await _sign_in(client)
    await _initialise(project_dir)

    first = await _invite(client)

    second = await client.post(
        "/api/v1/probes/enrollment/tokens", json={"nats_username": "mpp-berlin"}
    )
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "common.conflict"

    # Revoking the open one clears the way.
    revoked = await client.delete(f"/api/v1/probes/enrollment/tokens/{first['id']}")
    assert revoked.status_code == 204, revoked.text
    third = await client.post(
        "/api/v1/probes/enrollment/tokens", json={"nats_username": "mpp-berlin"}
    )
    assert third.status_code == 201, third.text


async def test_a_different_host_is_not_confused_with_an_enrolled_one(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    write_probe_inventory(project_dir, "mpp-berlin", host="192.0.2.10")

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-hamburg", "expected_host": "192.0.2.11"},
    )
    assert response.status_code == 201, response.text


async def test_the_check_survives_a_missing_expected_host(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Without an address there is nothing to compare - the handler checks
    again with the one the host reports from."""
    await _sign_in(client)
    await _initialise(project_dir)
    write_probe_inventory(project_dir, "mpp-berlin", host="192.0.2.10")

    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-hamburg"},
    )
    assert response.status_code == 201, response.text


async def test_the_token_is_never_stored_in_the_clear(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """A database dump must not hand out the right to enrol a host."""
    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)
    token = issued["token"]

    async with session_factory() as session:
        tables = await session.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'table'")
        )
        hits: list[str] = []
        for (table,) in tables.all():
            rows = await session.execute(text(f'SELECT * FROM "{table}"'))  # noqa: S608
            for row in rows.mappings().all():
                for column, value in row.items():
                    if isinstance(value, str) and token in value:
                        hits.append(f"{table}.{column}")

    assert not hits, f"the cleartext token reached the database: {hits}"


async def test_fetching_the_script_does_not_spend_the_invitation(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """A half-finished run has to be retryable without a new token."""
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    for _ in range(2):
        response = await client.get(f"/api/v1/enroll/{token}/bootstrap.sh")
        assert response.status_code == 200, response.text
        assert response.text.startswith("#!/bin/sh")


async def test_the_script_carries_the_ca_and_the_management_key(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Both are public, and inlining them removes two ways to fail halfway."""
    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    script = (await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")).text

    assert "-----BEGIN CERTIFICATE-----" in script
    assert "ssh-ed25519 " in script
    assert issued["ca_sha256"] in script
    # Nothing left unrendered - a stray placeholder would reach a root shell.
    assert "@@" not in script
    # The source restriction has to be concrete, or the management key would be
    # accepted from anywhere.
    assert 'SSH_SOURCE_CIDR="192.0.2.10/32"' in script


async def test_the_script_hands_the_installer_a_nats_endpoint(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The bootstrap runs from a pipe, so it cannot answer a prompt.

    install-mpp.sh has no default for the NATS host and asks for it at a
    terminal; without one it refuses before touching a package manager. The
    bootstrap used to omit it, which nobody noticed because every probe that
    ever reached that branch already carried the package. On the first host
    that did not, the installation died with "--nats-host is required without
    an interactive terminal" and the enrolment failed four steps later over a
    missing systemd unit.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    script = (await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")).text

    assert 'NATS_HOST="nats.example.test"' in script
    assert 'NATS_PORT="23561"' in script
    # And they reach the installer rather than only sitting in a variable.
    assert '--nats-host "${NATS_HOST}"' in script
    assert '--nats-port "${NATS_PORT}"' in script


async def test_the_installer_gets_the_fingerprint_not_the_file_hash(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """One certificate, two digests, and they are not interchangeable.

    `sha256sum -c` in the one-liner and in the bootstrap compares the hash of
    the PEM file. install-mpp.sh means the fingerprint of the certificate
    itself - its DER encoding - which is also what the probe helper reports.
    Handing the first where the second belongs mismatches on every certificate
    there is, and the enrolment fails with "CA SHA-256 mismatch" after the
    bootstrap has already verified the very same file successfully.
    """
    import re as _re

    from app.infrastructure.certificates import fingerprint_of_pem

    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    script = (await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")).text

    # The two digests of the CA this invitation carries, computed from the
    # script's own copy rather than from a fixture - what is embedded is what
    # the probe checks.
    embedded = _re.search(
        r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", script, _re.DOTALL
    )
    assert embedded, "the script carries no CA to check"
    fingerprint = fingerprint_of_pem(embedded.group(0))
    assert fingerprint

    assert f'CA_FINGERPRINT="{fingerprint}"' in script
    assert f'CA_SHA256="{issued["ca_sha256"]}"' in script
    assert issued["ca_fingerprint"] == fingerprint
    assert issued["ca_sha256"] != fingerprint
    assert '--ca-sha256 "${CA_FINGERPRINT}"' in script


async def test_the_callback_spends_the_invitation_exactly_once(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    report = {
        "hostname": "probe.example.test",
        "ssh_port": 22,
        "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
        "access_installed": True,
        "package_installed": True,
    }
    first = await client.post(f"/api/v1/enroll/{token}/callback", json=report)
    assert first.status_code == 200, first.text
    assert first.json()["accepted"] is True

    second = await client.post(f"/api/v1/enroll/{token}/callback", json=report)
    assert second.status_code == 404
    assert second.json()["error"]["code"] == "enrollment.token_invalid"

    # And the script is gone with it.
    assert (await client.get(f"/api/v1/enroll/{token}/bootstrap.sh")).status_code == 404


async def test_what_the_host_reported_is_kept(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """The host keys above all - they are what gets pinned."""
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "ssh_port": 2222,
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": False,
            "package_error": "E: Unable to locate package prtgmpprobe",
        },
    )

    async with session_factory() as session:
        record = (await session.execute(select(EnrollmentToken))).scalar_one()
        assert record.redeemed_at is not None
        assert record.reported["ssh_port"] == 2222
        assert record.reported["host_keys"] == [
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"
        ]
        assert record.reported["package_installed"] is False
        # Kept with the rest of the report: what the host could not do is as
        # much a part of it as what it did.
        assert "Unable to locate package" in record.reported["package_error"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda r: setattr(r, "revoked_at", datetime.now(UTC)), id="revoked"
        ),
        pytest.param(
            lambda r: setattr(
                r, "expires_at", datetime.now(UTC) - timedelta(minutes=1)
            ),
            id="expired",
        ),
    ],
)
async def test_an_unusable_invitation_is_indistinguishable_from_an_unknown_one(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    mutate,
) -> None:
    """The caller is unauthenticated; a distinct 'expired' confirms it existed."""
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    async with session_factory() as session:
        record = (await session.execute(select(EnrollmentToken))).scalar_one()
        mutate(record)
        await session.commit()

    unusable = await client.get(f"/api/v1/enroll/{token}/bootstrap.sh")
    unknown = await client.get("/api/v1/enroll/not-a-real-token/bootstrap.sh")

    assert unusable.status_code == unknown.status_code == 404
    assert (
        unusable.json()["error"]["code"]
        == unknown.json()["error"]["code"]
        == "enrollment.token_invalid"
    )


async def test_the_bootstrap_can_fetch_what_it_runs(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """enroll-probe.sh is served, not reimplemented.

    The from=, restrict and forced-command rules that make the management
    access safe stay defined in that one file - so the platform has to be able
    to hand out exactly it.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    served = await client.get(f"/api/v1/enroll/{token}/asset/enroll-probe.sh")
    assert served.status_code == 200, served.text
    assert served.text == (project_dir / "libexec" / "enroll-probe.sh").read_text()
    assert 'command="sudo -n /usr/local/sbin/prtg-nats-probe-helper"' in served.text

    for name in ("prtg-nats-probe-helper", "install-mpp.sh"):
        response = await client.get(f"/api/v1/enroll/{token}/asset/{name}")
        assert response.status_code == 200, f"{name}: {response.text}"


@pytest.mark.parametrize(
    "name",
    ["../../../etc/passwd", "/etc/passwd", "nats-server.conf.template", "config"],
)
async def test_the_asset_route_serves_a_fixed_set_and_nothing_else(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    name: str,
) -> None:
    """A valid token is not a reason to let the caller name a file."""
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]

    response = await client.get(f"/api/v1/enroll/{token}/asset/{name}")
    assert response.status_code in (404, 405), response.text


@pytest.mark.parametrize(
    ("role", "expected"),
    [(RoleName.VIEWER, 403), (RoleName.OPERATOR, 403), (RoleName.ADMINISTRATOR, 201)],
)
async def test_only_an_administrator_may_invite_a_probe(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    role: RoleName,
    expected: int,
) -> None:
    """probe.create is not an operator permission - enrolling is administration."""
    await _sign_in(client, role)
    await _initialise(project_dir)

    response = await client.post(
        "/api/v1/probes/enrollment/tokens", json={"nats_username": "mpp-berlin"}
    )
    assert response.status_code == expected, response.text


async def test_a_revoked_invitation_disappears_from_the_list(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    listed = await client.get("/api/v1/probes/enrollment/tokens")
    assert [item["id"] for item in listed.json()] == [issued["id"]]
    # The token itself is not in the listing - it existed once, in the response
    # that created it.
    assert "token" not in listed.json()[0]

    revoked = await client.delete(f"/api/v1/probes/enrollment/tokens/{issued['id']}")
    assert revoked.status_code == 204

    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []
    # Still readable by id, which is how the wizard finds out it is over.
    read = await client.get(f"/api/v1/probes/enrollment/tokens/{issued['id']}")
    assert read.status_code == 200, read.text
    assert read.json()["revoked_at"] is not None


async def test_a_redeemed_invitation_still_names_the_job_it_started(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """What the wizard waits for, and where it used to lose it.

    The callback redeems the invitation and writes the job id in the same
    request, so the record leaves the open list at the very moment it gains
    the job. A caller following only that list waits forever while the
    enrolment it started runs to completion behind it - observed as a browser
    stuck on "waiting for the probe" with the probe long since enrolled.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    issued = await _invite(client)

    callback = await client.post(
        f"/api/v1/enroll/{issued['token']}/callback",
        json={
            "hostname": "probe.example.test",
            "ssh_port": 22,
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    assert callback.status_code == 200, callback.text
    job_id = callback.json()["job_id"]
    assert job_id

    # Out of the open list, because it is spent ...
    assert (await client.get("/api/v1/probes/enrollment/tokens")).json() == []

    # ... and still readable by id, carrying the job there is to watch.
    read = await client.get(f"/api/v1/probes/enrollment/tokens/{issued['id']}")
    assert read.status_code == 200, read.text
    assert read.json()["job_id"] == job_id
    assert read.json()["redeemed_at"] is not None
    # Spent or not, the token itself is never handed out a second time.
    assert "token" not in read.json()


async def test_an_invitation_that_never_existed_reads_as_missing(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)

    response = await client.get("/api/v1/probes/enrollment/tokens/01NOTAREALID")
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "enrollment.token_invalid"


# --- What the host could not do -------------------------------------------


async def test_a_probe_without_the_package_is_turned_away_with_the_reason(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The case a retirement with "uninstall MPP" leaves behind.

    Enrolment installs no package - only the bootstrap does - so a host that
    reports in without one cannot be configured. It used to run on regardless
    and die in the activate step, where the probe refused a request over a
    missing systemd unit: true, unrelated to the actual cause, and by then
    with an account and an inventory entry already left behind.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]
    # What the probe answers once the package is gone.
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=none\nservice=inactive\n"
    )

    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": False,
            "package_error": "E: Unable to locate package prtgmpprobe",
        },
    )
    assert callback.status_code == 200, callback.text
    job_id = callback.json()["job_id"]

    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "probe.package_missing"
    # The installer's own words, carried from the console the operator has
    # long since walked away from.
    assert "Unable to locate package" in (job["error_details"] or "")
    # Nothing was configured, so nothing was staged on the probe either.
    assert "write-config" not in transport.commands()
    # And the inventory stayed empty: starting over means a fresh invitation,
    # not cleaning up after this run first.
    assert (await client.get("/api/v1/probes")).json() == []


async def test_a_probe_that_carries_the_package_enrols_as_before(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The guard above turns away the empty probe and nobody else."""
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\n"
    )

    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    job_id = callback.json()["job_id"]

    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    assert "write-config" in transport.commands()


async def test_the_first_enrolment_creates_the_probe_directory(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """A runtime from before any probe has no probes directory to lock in."""
    await _sign_in(client)
    await _initialise(project_dir)
    settings.probe_dir.rmdir()
    token = (await _invite(client, probe_name="Requested"))["token"]
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\nname=Running\n"
    )

    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    job_id = callback.json()["job_id"]
    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    assert settings.probe_dir.stat().st_mode & 0o777 == 0o700
    assert RuntimeFileStore(settings).read_probe("mpp-berlin").probe_name == (
        "Requested"
    )
    # Logged once the commit wrote the name, never the one asked for alone.
    log = (await client.get(f"/api/v1/jobs/{job_id}/log")).json()
    written = [e for e in log if e["code"] == "jobs.probe.inventory_written"]
    assert [e["params"]["probe_name"] for e in written] == ["Requested"]
    codes = [e["code"] for e in log]
    assert codes.index("jobs.probe.configured") < codes.index(
        "jobs.probe.inventory_written"
    )
    assert job["result"]["probe_name"] == "Requested"


@pytest.mark.parametrize("existing", [False, True])
async def test_enrolment_does_not_accept_an_old_session_or_publish_a_new_identity(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    monkeypatch: pytest.MonkeyPatch,
    existing: bool,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)
    username = "mpp-berlin"
    runtime = RuntimeFileStore(settings)
    accounts = NatsRuntime(settings)
    original = accounts.create_account(username)
    if existing:
        write_probe_inventory(
            project_dir, username, probe_name="Original", password=original
        )
    token = (await _invite(client))["token"]
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\nhelper_version=26\n"
    )
    old = {"authorized_user": username, "name": "prtgmpprobe", "subscriptions": 5}
    monkeypatch.setattr(nats, "CONNECTION_TIMEOUT", 0.2)
    monkeypatch.setattr(
        NatsMonitoringClient, "_get", AsyncMock(return_value={"connections": [old]})
    )
    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    await _drain(_build_runner(settings, transport))
    job = (await client.get(f"/api/v1/jobs/{callback.json()['job_id']}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "probe.nats_unconfirmed"
    assert "commit" not in transport.commands()
    assert "rollback" in transport.commands()
    assert accounts.read_password(username) == original
    inventory = runtime.read_probe(username)
    assert inventory.pending_transaction is None
    assert inventory.probe_name == ("Original" if existing else None)
    assert inventory.probe_id == (
        "11111111-2222-3333-4444-555555555555" if existing else None
    )
    assert runtime.read_access_key(username) == ("ACCESSKEY123" if existing else None)


async def test_a_probe_keeps_the_access_key_it_already_carries(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """A key already issued is one PRTG may have in its list.

    Handing out a new one means the operator has to add it to the core before
    the probe is let back in. The shell tooling has always kept it; this is
    the path that used to replace it, because the runtime holds no key until
    the inventory is written - on a first enrolment, and on every enrolment
    after a runtime was rebuilt.
    """
    await _sign_in(client)
    await _initialise(project_dir)
    token = (await _invite(client))["token"]
    transport.responses["probe-info"] = (
        "OK probe-info\n"
        "package=3.10.0-1\n"
        "service=active\n"
        "id=11111111-2222-3333-4444-555555555555\n"
        "access_key=berlin-99999999-8888-7777-6666-555555555555\n"
    )

    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    job_id = callback.json()["job_id"]

    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")

    runtime = RuntimeFileStore(settings)
    assert (
        runtime.read_access_key("mpp-berlin")
        == "berlin-99999999-8888-7777-6666-555555555555"
    )


# --- Enrolling over the tunnel ----------------------------------------------
#
# For a probe whose only route to this platform is the overlay itself: an
# outpost with no site-to-site VPN. The platform's web address is its NATS
# address, so there is no order in which the ordinary script could fetch
# anything first - the tunnel has to exist before the first request (ADR 0010).


def _probe_answers(transport: ScriptedTransport) -> None:
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\n"
    )


async def test_a_tunnel_invitation_puts_its_peer_in_the_hub_first(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime

    await _sign_in(client)
    await _initialise(project_dir)
    settings = get_settings()
    enable_test_overlay(settings)

    issued = await _invite(client, overlay_bootstrap=True)

    overlay = OverlayRuntime(settings)
    reserved = overlay.read_pending_peer(issued["id"])
    assert reserved is not None
    # The peer is in the hub before the probe has said a word - which is the
    # only order that works when the probe cannot reach us any other way.
    assert reserved.public_key in overlay.render_hub_config()


async def test_the_script_never_carries_a_private_key(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Not even for a tunnel enrolment, where it once did.

    The key travels in the command that builds the tunnel, which the operator
    runs before the one-liner. A script served over the enrolment channel is
    not a credential - and a fetch does not redeem the invitation, so anyone
    holding the token could pull it.
    """
    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime

    await _sign_in(client)
    await _initialise(project_dir)
    settings = get_settings()
    enable_test_overlay(settings)
    issued = await _invite(client, overlay_bootstrap=True)
    reserved = OverlayRuntime(settings).read_pending_peer(issued["id"])
    assert reserved is not None

    first = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")
    assert first.status_code == 200, first.text
    assert 'OVERLAY_FIRST="true"' in first.text
    assert reserved.private_key not in first.text
    assert "PRIVATE_KEY" not in first.text

    # A half-finished run has to be retryable, so a second fetch renders the
    # same script rather than minting anything new.
    second = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")
    assert second.status_code == 200
    assert second.text == first.text


async def test_an_ordinary_invitation_builds_no_tunnel(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    from app.core.config import get_settings

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())

    issued = await _invite(client)
    script = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")

    assert script.status_code == 200
    assert 'OVERLAY_FIRST="false"' in script.text


async def test_a_tunnel_enrolment_is_always_mode_on(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    from app.core.config import get_settings

    await _sign_in(client)
    await _initialise(project_dir)
    # The site default is "auto", and for this probe it would be wrong twice
    # over.
    enable_test_overlay(get_settings())

    issued = await _invite(client, overlay_bootstrap=True)
    script = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")

    # "auto" moves NATS onto the tunnel only after three failed checks a minute
    # apart. The callback at the end of the bootstrap would leave before that,
    # over a route that is not there yet - and this probe has no direct path
    # for "auto" to measure in the first place.
    assert 'OVERLAY_MODE="on"' in script.text


async def test_revoking_a_tunnel_invitation_takes_its_key_away(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime

    await _sign_in(client)
    await _initialise(project_dir)
    settings = get_settings()
    enable_test_overlay(settings)
    issued = await _invite(client, overlay_bootstrap=True)
    overlay = OverlayRuntime(settings)
    reserved = overlay.read_pending_peer(issued["id"])
    assert reserved is not None

    revoked = await client.delete(f"/api/v1/probes/enrollment/tokens/{issued['id']}")
    assert revoked.status_code == 204, revoked.text

    # Withdrawing the invitation has to withdraw the way in it handed out.
    # Otherwise the invitation is revoked while the tunnel still works.
    assert overlay.read_pending_peer(issued["id"]) is None
    assert reserved.public_key not in overlay.render_hub_config()


async def test_a_tunnel_invitation_needs_an_overlay(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    await _sign_in(client)
    await _initialise(project_dir)

    # Refused while somebody is looking at it. The alternative is a script that
    # cannot work, handed to a probe nobody can reach to find out why.
    response = await client.post(
        "/api/v1/probes/enrollment/tokens",
        json={"nats_username": "mpp-aussenstelle", "overlay_bootstrap": True},
    )
    assert response.status_code >= 400


async def test_the_reservation_becomes_an_ordinary_peer_when_the_probe_reports_in(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The handover, which is the only part of this that cannot be retried.

    Until the callback the peer belongs to an invitation; afterwards it belongs
    to a probe. Both at once would be two peer blocks for one address, which wg
    refuses as a whole - and it would do so over the very tunnel the callback
    just arrived on.
    """
    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())
    issued = await _invite(client, overlay_bootstrap=True)
    overlay = OverlayRuntime(get_settings())
    reserved = overlay.read_pending_peer(issued["id"])
    assert reserved is not None
    _probe_answers(transport)

    callback = await client.post(
        f"/api/v1/enroll/{issued['token']}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
            # The probe kept the key it was handed, which is what
            # ensure_overlay_key() on the far side guarantees.
            "overlay_public_key": reserved.public_key,
        },
    )
    assert callback.status_code == 200, callback.text
    job_id = callback.json()["job_id"]

    await _drain(_build_runner(settings, transport))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "successful", job.get("error_details")
    assert overlay.read_pending_peer(issued["id"]) is None
    rendered = overlay.render_hub_config()
    assert rendered.count("[Peer]") == 1
    assert reserved.public_key in rendered
    assert "invitation, not yet redeemed" not in rendered


async def test_a_probe_reporting_a_key_it_was_not_given_is_refused(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime, generate_keypair

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())
    issued = await _invite(client, overlay_bootstrap=True)
    _, someone_elses = generate_keypair()
    _probe_answers(transport)

    callback = await client.post(
        f"/api/v1/enroll/{issued['token']}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
            "overlay_public_key": someone_elses,
        },
    )
    assert callback.status_code == 200, callback.text
    job_id = callback.json()["job_id"]

    await _drain(_build_runner(settings, transport))

    # Writing it down would leave the hub holding a peer the probe does not
    # answer as - a tunnel that looks configured and carries nothing. The
    # message has to name that, not some later symptom.
    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert "different overlay key" in (job["error_details"] or ""), job
    assert someone_elses not in OverlayRuntime(get_settings()).render_hub_config()


async def test_a_tunnel_invitation_comes_as_steps_not_as_a_wall(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
    tmp_path: Path,
) -> None:
    """Three short commands, not the whole script pasted at once.

    The script is 19,000 characters. Through a browser console that echoes
    every one of them it took minutes and arrived as a wall of text with its
    one warning lost at the top. It also could not be fetched instead: that
    download is the first request, and the tunnel carrying it is what the
    script would have built.
    """
    import shutil
    import subprocess

    from app.core.config import get_settings
    from app.infrastructure.overlay import OverlayRuntime

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())

    issued = await _invite(client, overlay_bootstrap=True)
    steps = issued["setup_steps"]

    assert [step["key"] for step in steps] == ["install_wireguard", "build_tunnel"]
    # The warning belongs on the one command that carries the key, not over
    # everything.
    assert [step["carries_secret"] for step in steps] == [False, True]

    reserved = OverlayRuntime(get_settings()).read_pending_peer(issued["id"])
    assert reserved is not None
    assert reserved.private_key in steps[1]["command"]
    assert reserved.private_key not in issued["command"]

    # The core rides along: a prtgmpprobe 4.x on a site with no way in has no
    # other path to it either.
    assert ",192.0.2.20/32" in steps[1]["command"]
    assert "ip route replace 192.0.2.20/32 dev prtgnats0" in steps[1]["command"]

    # Short enough to paste. The old block was two orders of magnitude larger.
    assert all(len(step["command"]) < 1200 for step in steps)

    # And step three is the ordinary one-liner, unchanged except for the
    # address it points at.
    assert "sha256sum -c -" in issued["command"]
    assert "bootstrap.sh | sudo sh" in issued["command"]

    # Each runs as root on someone else's machine, so each has to parse.
    shell = shutil.which("sh")
    assert shell is not None
    for step in [*steps, {"command": issued["command"]}]:
        script = tmp_path / "step.sh"
        script.write_text(step["command"], encoding="utf-8")
        checked = subprocess.run([shell, "-n", str(script)], check=False)  # noqa: S603
        assert checked.returncode == 0, step["command"][:80]


async def test_an_ordinary_invitation_needs_no_preparation(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """A probe that can reach the platform gets what it always got."""
    from app.core.config import get_settings

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())

    issued = await _invite(client)

    assert issued["setup_steps"] == []
    assert "nats.example.test" in issued["command"]


async def test_a_tunnel_probe_is_addressed_by_ip_not_by_name(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    project_dir: Path,
) -> None:
    """Its site has no name server that knows this platform.

    The tunnel carries NATS_HOST_IP, and the certificate names it, so the
    address works where the name never could - with the tunnel up or not.
    """
    from app.core.config import get_settings

    await _sign_in(client)
    await _initialise(project_dir)
    enable_test_overlay(get_settings())

    issued = await _invite(client, overlay_bootstrap=True)
    script = await client.get(f"/api/v1/enroll/{issued['token']}/bootstrap.sh")

    assert script.status_code == 200
    assert 'BASE_URL="https://192.0.2.10' in script.text
    assert 'NATS_HOST="192.0.2.10"' in script.text
    # And the ordinary path is untouched: it still uses the name it always did.
    ordinary = await _invite(client, nats_username="mpp-hamburg")
    plain = await client.get(f"/api/v1/enroll/{ordinary['token']}/bootstrap.sh")
    assert 'BASE_URL="https://nats.example.test' in plain.text
    assert 'NATS_HOST="nats.example.test"' in plain.text


# --- The return channel -----------------------------------------------------
#
# A probe reports back over a channel of its own, authenticated with a client
# certificate from a CA that is not the NATS one (ADR 0013). Enrolment is
# where a probe gets that certificate: the key is made on the probe, only the
# CSR travels, and what comes back names the probe identity.


def _channel_install(transport: ScriptedTransport) -> HelperRequest:
    installs = [
        request
        for _, request in transport.calls
        if request.command.value == "channel-install"
    ]
    assert len(installs) == 1, transport.commands()
    return installs[0]


async def _enrol(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
    *,
    known_before: bool = False,
) -> dict:
    await _sign_in(client)
    await _initialise(project_dir)
    if known_before:
        write_probe_inventory(project_dir, "mpp-berlin")
    token = (await _invite(client))["token"]
    transport.responses.setdefault(
        "probe-info", "OK probe-info\npackage=3.10.0-1\nservice=active\n"
    )
    callback = await client.post(
        f"/api/v1/enroll/{token}/callback",
        json={
            "hostname": "probe.example.test",
            "host_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample"],
            "access_installed": True,
            "package_installed": True,
        },
    )
    assert callback.status_code == 200, callback.text
    await _drain(_build_runner(settings, transport))
    job = (await client.get(f"/api/v1/jobs/{callback.json()['job_id']}")).json()
    assert isinstance(job, dict)
    return job


async def test_enrolment_leaves_a_client_certificate_naming_the_probe(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The key stays on the probe; the certificate names its identity."""
    # A subject the probe chose itself, and the wrong one on purpose: the
    # identity comes from the inventory, never from what the probe claims.
    csr_pem, key = probe_csr("someone-else.example.test")
    transport.responses["channel-csr"] = channel_csr_answer(csr_pem)

    job = await _enrol(client, settings, project_dir, transport)

    assert job["status"] == "successful", job.get("error_details")
    assert [step["name"] for step in job["steps"]] == [
        "pin_host_key",
        "ensure_account",
        "verify_access",
        "write_inventory",
        "install_ca",
        "install_return_channel",
        "configure",
    ]
    commands = transport.commands()
    assert commands.index("install-ca") < commands.index("channel-csr")
    assert commands.index("channel-csr") < commands.index("channel-install")

    install = _channel_install(transport)
    assert install.payload is not None
    certificate = x509.load_pem_x509_certificates(install.payload.encode())[0]
    # The CSR carried the public half only; the certificate is for that key.
    assert certificate.public_key() == key.public_key()
    assert certificate.subject == x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "mpp-berlin")]
    )
    lifetime = certificate.not_valid_after_utc - certificate.not_valid_before_utc
    assert lifetime == timedelta(days=90)
    # Where to report to, the interface address the wlan-auth helper builds
    # links to a run from, and the buffer size (20 MB by default).
    assert install.arguments == (
        "https://nats.example.test:8443",
        "https://nats.example.test",
        "20971520",
    )

    # Strict RFC 5280 path validation against the copy in web-certs/ the
    # proxy trusts - which is not the NATS CA.
    probe_ca = x509.load_pem_x509_certificate(
        (settings.web_cert_dir / "probe-ca.pem").read_bytes()
    )
    nats_ca = x509.load_pem_x509_certificate(
        (settings.cert_dir / "ca.pem").read_bytes()
    )
    assert probe_ca.subject != nats_ca.subject
    verifier = (
        PolicyBuilder()
        .store(Store([probe_ca]))
        .time(datetime.now(UTC))
        .build_client_verifier()
    )
    verified = verifier.verify(certificate, [])
    assert verified.chain[-1] == probe_ca
    # The private key of that CA lives under private/, never beside the copy.
    ca_key = settings.private_dir / "probe-ca" / "ca-key.pem"
    assert ca_key.stat().st_mode & 0o077 == 0
    assert sorted(path.name for path in settings.web_cert_dir.glob("probe-ca*")) == [
        "probe-ca.pem"
    ]


async def test_the_probe_is_handed_its_ca_alongside_the_certificate(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    job = await _enrol(client, settings, project_dir, transport)
    assert job["status"] == "successful", job.get("error_details")

    install = _channel_install(transport)
    assert install.payload is not None
    leaf, ca = x509.load_pem_x509_certificates(install.payload.encode())
    assert (
        ca.public_bytes(serialization.Encoding.PEM)
        == (settings.web_cert_dir / "probe-ca.pem").read_bytes()
    )
    leaf.verify_directly_issued_by(ca)


async def test_a_csr_that_does_not_verify_fails_the_enrolment(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """Proof of possession: a CSR signed by another key is not signed for."""
    csr_pem, _ = probe_csr()
    csr = x509.load_pem_x509_csr(csr_pem.encode())
    der = bytearray(csr.public_bytes(serialization.Encoding.DER))
    der[-1] ^= 0x01  # the last byte belongs to the signature
    forged = x509.load_der_x509_csr(bytes(der)).public_bytes(serialization.Encoding.PEM)
    transport.responses["channel-csr"] = channel_csr_answer(forged.decode())

    job = await _enrol(client, settings, project_dir, transport)

    assert job["status"] == "failed"
    assert "channel-install" not in transport.commands()


# --- Trusted CAs a new probe gets ------------------------------------------


def _store_cas(settings: Settings) -> tuple[str, str]:
    """One CA meant for new probes and one that is not."""
    store = TrustedCaStore(settings)
    default, other = (
        store.add(parse_upload(as_pem(make_certificate(name)[0])))[0].sha256
        for name in ("Example Root", "Example Lab")
    )
    store.set_for_new_probes(default, True)
    return default, other


async def test_a_new_probe_gets_the_cas_meant_for_new_probes(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    default, _ = _store_cas(settings)
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\n"
        f"helper_version={CURRENT_HELPER_VERSION}\n"
    )
    transport.responses["trusted-ca-apply"] = (
        "OK trusted-cas-applied state=applied count=1\nstill_trusted=none\n"
    )

    job = await _enrol(client, settings, project_dir, transport)

    assert job["status"] == "successful", job.get("error_details")
    assert RuntimeFileStore(settings).assigned_trusted_cas("mpp-berlin") == (default,)
    commands = transport.commands()
    assert commands.index("install-ca") < commands.index("trusted-ca-apply")
    assert commands.index("trusted-ca-apply") < commands.index("write-config")
    applied = next(
        request
        for _, request in transport.calls
        if request.command.value == "trusted-ca-apply"
    )
    assert applied.payload is not None
    assert "count=1\n" in applied.payload


async def test_a_ca_that_cannot_be_installed_does_not_stop_the_enrolment(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    default, _ = _store_cas(settings)
    transport.responses["probe-info"] = (
        "OK probe-info\npackage=3.10.0-1\nservice=active\n"
        f"helper_version={CURRENT_HELPER_VERSION}\n"
    )
    transport.responses["trusted-ca-apply"] = ProbeRejectedError(
        params={"probe": "mpp-berlin", "command": "trusted-ca-apply"},
        details="ERROR: The certificate store could not be updated",
    )

    job = await _enrol(client, settings, project_dir, transport)

    assert job["status"] == "successful", job.get("error_details")
    # Still assigned, so the probe page shows that it is missing.
    assert RuntimeFileStore(settings).assigned_trusted_cas("mpp-berlin") == (default,)


async def test_a_probe_enrolled_again_keeps_its_own_assignment(
    client: AsyncClient,
    settings: Settings,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    _store_cas(settings)

    job = await _enrol(client, settings, project_dir, transport, known_before=True)

    assert job["status"] == "successful", job.get("error_details")
    assert RuntimeFileStore(settings).assigned_trusted_cas("mpp-berlin") == ()
    assert "trusted-ca-apply" not in transport.commands()
