"""Outside CAs from the upload to the probe's host, through the real routes."""

from __future__ import annotations

import base64
import re
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import ProbeRejectedError, ProbeUnreachableError
from app.domain.enums import JobStatus
from app.infrastructure.helper_signing import HelperSigner
from app.infrastructure.probe_helper import HelperRequest, HelperTarget
from app.infrastructure.probe_helper.protocol import CURRENT_HELPER_VERSION
from app.persistence.models.audit import AuditEvent
from app.persistence.models.jobs import Job, JobEvent
from tests.api.test_probe_fleet_actions import (
    BERLIN,
    HAMBURG,
    build_runner,
    drain,
    probe_ids,
    sign_in,
    write_two_probes,
)
from tests.certificates import as_pem, make_certificate, sha256_of
from tests.conftest import ScriptedTransport


class TrustingProbes(ScriptedTransport):
    """Probes that keep what they are sent, the way the helper does.

    The signature is checked with the public key a probe gets at enrolment:
    a payload signed over anything but the exact bytes sent fails here.
    """

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._settings = settings
        self.trusted: dict[str, tuple[str, ...]] = {}
        self.helper_versions: dict[str, int] = {}
        self.unreachable: set[str] = set()
        self.refusing: set[str] = set()
        self.elsewhere: set[str] = set()

    async def run(
        self, connection: HelperTarget, request: HelperRequest, timeout: int
    ) -> str:
        probe = connection.label
        self.calls.append((probe, request))
        if probe in self.unreachable:
            raise ProbeUnreachableError.of(probe)
        version = self.helper_versions.get(probe, CURRENT_HELPER_VERSION)
        match request.command.value:
            case "probe-info":
                answer = (
                    "OK probe-info\nservice=active\nca_sha256=aa\n"
                    f"helper_version={version}\n"
                )
                if version >= 33:
                    present = ",".join(self.trusted.get(probe, ())) or "none"
                    answer += f"trusted_cas={present}\n"
                return answer
            case "helper-update":
                self.helper_versions[probe] = CURRENT_HELPER_VERSION
                return f"OK helper-updated version={CURRENT_HELPER_VERSION} sha256=aa\n"
            case "trusted-ca-apply":
                return self._apply(probe, request)
        return f"OK {request.command.value}\n"

    def _apply(self, probe: str, request: HelperRequest) -> str:
        assert request.payload is not None
        payload = request.payload.encode("ascii")
        public = serialization.load_pem_public_key(
            HelperSigner(self._settings).public_key_pem().encode()
        )
        assert isinstance(public, ec.EllipticCurvePublicKey)
        public.verify(
            base64.b64decode(request.arguments[0]), payload, ec.ECDSA(hashes.SHA256())
        )
        if probe in self.refusing:
            raise ProbeRejectedError(
                params={"probe": probe, "command": "trusted-ca-apply"},
                details="ERROR: The certificate store could not be updated",
            )
        wanted = (
            tuple(
                sha256_of(entry) for entry in x509.load_pem_x509_certificates(payload)
            )
            if b"BEGIN" in payload
            else ()
        )
        assert f"count={len(wanted)}\n".encode() in payload
        before = self.trusted.get(probe, ())
        self.trusted[probe] = wanted
        left = ",".join(sorted((set(before) - set(wanted)) & self.elsewhere)) or "none"
        state = "unchanged" if before == wanted else "applied"
        return (
            f"OK trusted-cas-applied state={state} count={len(wanted)}\n"
            f"still_trusted={left}\n"
        )


async def upload(client: AsyncClient, content: bytes) -> Response:
    return await client.post(
        "/api/v1/trusted-cas",
        json={"content_base64": base64.b64encode(content).decode("ascii")},
    )


async def change(
    client: AsyncClient,
    probes: list[str],
    *,
    assign: tuple[str, ...] = (),
    unassign: tuple[str, ...] = (),
) -> Response:
    return await client.post(
        "/api/v1/probes/actions/trusted-cas",
        json={
            "probe_ids": probes,
            "assign": list(assign),
            "unassign": list(unassign),
        },
    )


async def states(client: AsyncClient, probe_id: str) -> dict[str, str]:
    detail = await client.get(f"/api/v1/probes/{probe_id}")
    assert detail.status_code == 200, detail.text
    return {row["sha256"]: row["state"] for row in detail.json()["trusted_cas"]}


@pytest.fixture
def probes(settings: Settings, project_dir: Path) -> TrustingProbes:
    write_two_probes(project_dir)
    return TrustingProbes(settings)


async def test_from_upload_to_removal(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    probes: TrustingProbes,
) -> None:
    await sign_in(client)
    ids = await probe_ids(client)
    root, issuing = (make_certificate(name)[0] for name in ("Root", "Issuing CA"))
    both = (sha256_of(root), sha256_of(issuing))

    created = await upload(client, as_pem(root) + as_pem(issuing))
    assert created.status_code == 201, created.text
    assert created.json() == {"added": list(both), "known": []}
    again = await upload(client, as_pem(root))
    assert again.json() == {"added": [], "known": [both[0]]}

    accepted = await change(client, [ids[BERLIN], ids[HAMBURG]], assign=both)
    assert accepted.status_code == 202, accepted.text
    await drain(build_runner(settings, probes))
    assert {probe: set(held) for probe, held in probes.trusted.items()} == {
        BERLIN: set(both),
        HAMBURG: set(both),
    }
    assert set((await states(client, ids[BERLIN])).values()) == {"installed"}

    listed = (await client.get("/api/v1/trusted-cas")).json()
    assert [row["subject"] for row in listed] == ["CN=Issuing CA", "CN=Root"]
    assert listed[0]["probes"] == [BERLIN, HAMBURG]
    assert listed[0]["status"] == "valid"

    refused = await client.delete(f"/api/v1/trusted-cas/{both[0]}")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "trusted_ca.in_use"

    # Both hosts drop the root, but trust it through a file of their own.
    probes.elsewhere = {both[0]}
    accepted = await change(client, [ids[BERLIN], ids[HAMBURG]], unassign=(both[0],))
    await drain(build_runner(settings, probes))
    assert probes.trusted == {BERLIN: (both[1],), HAMBURG: (both[1],)}
    assert (await client.delete(f"/api/v1/trusted-cas/{both[0]}")).status_code == 204
    assert (await client.delete(f"/api/v1/trusted-cas/{both[0]}")).status_code == 404

    async with session_factory() as db:
        job = await db.get(Job, accepted.json()["job_id"])
        assert job is not None and job.status is JobStatus.SUCCESSFUL
        keys = [
            row.code
            for row in await db.scalars(
                select(JobEvent).where(JobEvent.job_id == job.id)
            )
        ]
        assert keys.count("jobs.probe.trusted_ca_still_trusted") == 2
        events = list(
            await db.scalars(select(AuditEvent).order_by(AuditEvent.ts, AuditEvent.id))
        )
    # The full fingerprint has to survive the redaction of the audit trail.
    added = [event for event in events if event.action == "trusted_ca.add"]
    assert {event.after_state["sha256"] for event in added if event.after_state} == {
        *both
    }
    rolled_out = [event for event in events if event.action == "probe.trusted_cas"]
    assert len(rolled_out) == 4
    assert rolled_out[0].after_state == {
        "assigned": [
            {"sha256": both[0], "subject": "CN=Root"},
            {"sha256": both[1], "subject": "CN=Issuing CA"},
        ],
        "unassigned": [],
    }


async def test_an_offline_probe_keeps_its_assignment_for_the_next_run(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    probes: TrustingProbes,
) -> None:
    await sign_in(client)
    ids = await probe_ids(client)
    root = make_certificate()[0]
    await upload(client, as_pem(root))
    # Both answered once, so the page knows them as probes without this CA.
    await client.post(
        "/api/v1/probes/actions/refresh", json={"probe_ids": list(ids.values())}
    )
    await drain(build_runner(settings, probes))

    probes.unreachable = {BERLIN}
    accepted = await change(client, list(ids.values()), assign=(sha256_of(root),))
    await drain(build_runner(settings, probes))
    assert probes.trusted == {HAMBURG: (sha256_of(root),)}
    async with session_factory() as db:
        job = await db.get(Job, accepted.json()["job_id"])
        assert job is not None
        assert job.status is JobStatus.PARTIALLY_SUCCESSFUL
        assert [entry["code"] for entry in job.result["failed"]] == [
            "probe.unreachable"
        ]

    probes.unreachable = set()
    # Nothing to change any more, only to bring in line.
    accepted = await change(client, [ids[BERLIN]])
    assert accepted.status_code == 202, accepted.text
    await drain(build_runner(settings, probes))
    assert probes.trusted[BERLIN] == (sha256_of(root),)


async def test_a_deviation_is_planned_and_fixed_by_reconcile(
    client: AsyncClient, settings: Settings, probes: TrustingProbes
) -> None:
    await sign_in(client)
    ids = await probe_ids(client)
    root = make_certificate()[0]
    await upload(client, as_pem(root))
    probes.refusing = {BERLIN}
    # A probe from before trusted-ca-apply: the job renews its helper first.
    probes.helper_versions[BERLIN] = 32
    await change(client, [ids[BERLIN]], assign=(sha256_of(root),))
    await drain(build_runner(settings, probes))
    assert probes.helper_versions[BERLIN] == CURRENT_HELPER_VERSION
    assert await states(client, ids[BERLIN]) == {sha256_of(root): "missing"}
    detail = (await client.get(f"/api/v1/probes/{ids[BERLIN]}")).json()
    assert "trusted_cas_differ" in [row["kind"] for row in detail["deviations"]]

    probes.refusing = set()
    accepted = await client.post(
        "/api/v1/probes/actions/reconcile", json={"probe_ids": [ids[BERLIN]]}
    )
    assert accepted.status_code == 202, accepted.text
    await drain(build_runner(settings, probes))
    assert probes.trusted[BERLIN] == (sha256_of(root),)


async def test_an_expired_ca_is_left_out_of_the_rollout(
    client: AsyncClient, settings: Settings, probes: TrustingProbes
) -> None:
    await sign_in(client)
    ids = await probe_ids(client)
    expired = make_certificate("Old Root", expires_in=timedelta(days=-1))[0]
    sha256 = sha256_of(expired)
    settings.trusted_ca_dir.mkdir(parents=True, exist_ok=True)
    (settings.trusted_ca_dir / f"{sha256}.pem").write_bytes(as_pem(expired))

    refused = await change(client, [ids[BERLIN]], assign=(sha256,))
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "trusted_ca.expired"

    # Assigned while it was still valid.
    (settings.probe_dir / f"{BERLIN}.trusted-cas").write_text(f"{sha256}\n")
    await change(client, [ids[BERLIN]])
    await drain(build_runner(settings, probes))
    assert probes.trusted[BERLIN] == ()
    assert await states(client, ids[BERLIN]) == {sha256: "expired"}


async def test_a_refused_upload_stores_and_repeats_nothing(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await sign_in(client)
    root, key = make_certificate()
    refused = await upload(client, as_pem(root) + key.encode())
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "trusted_ca.private_key"
    secret = re.sub(r"\s", "", key)[30:80]
    assert secret not in re.sub(r"\s", "", refused.text)
    assert (await client.get("/api/v1/trusted-cas")).json() == []
    assert not list(settings.runtime_dir.rglob("trusted-cas/*"))
    async with session_factory() as db:
        assert not list(
            await db.scalars(
                select(AuditEvent).where(AuditEvent.action.like("trusted_ca.%"))
            )
        )


async def test_only_known_and_unambiguous_cas_are_accepted(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    probes: TrustingProbes,
) -> None:
    await sign_in(client)
    ids = await probe_ids(client)
    unknown = "a" * 64
    target = [ids[BERLIN]]
    assert (await change(client, target, assign=(unknown,))).status_code == 404
    assert (await change(client, target, unassign=("../x",))).status_code == 422
    root = make_certificate()[0]
    await upload(client, as_pem(root))
    sha256 = sha256_of(root)
    both = await change(client, target, assign=(sha256,), unassign=(sha256,))
    assert both.status_code == 422
    async with session_factory() as db:
        assert list(await db.scalars(select(Job))) == []


async def test_a_ca_can_be_marked_for_new_probes(
    client: AsyncClient,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await sign_in(client)
    certificate, _ = make_certificate("Example Root")
    sha256 = sha256_of(certificate)
    await upload(client, as_pem(certificate))

    async def marked() -> bool:
        [entry] = (await client.get("/api/v1/trusted-cas")).json()
        return bool(entry["for_new_probes"])

    assert await marked() is False
    for enabled in (True, True, False, True):
        response = await client.patch(
            f"/api/v1/trusted-cas/{sha256}", json={"for_new_probes": enabled}
        )
        assert response.status_code == 204, response.text
        assert await marked() is enabled

    # One entry per change, not per request.
    async with session_factory() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.action == "trusted_ca.update")
            )
        ).all()
    assert len(events) == 3

    # Uploading the same CA again later starts without the mark.
    assert (await client.delete(f"/api/v1/trusted-cas/{sha256}")).status_code == 204
    await upload(client, as_pem(certificate))
    assert await marked() is False

    unknown = await client.patch(
        f"/api/v1/trusted-cas/{'0' * 64}", json={"for_new_probes": True}
    )
    assert unknown.status_code == 404


async def test_an_expired_ca_cannot_become_the_default(
    client: AsyncClient, settings: Settings
) -> None:
    await sign_in(client)
    certificate, _ = make_certificate("Old Root", expires_in=timedelta(days=-1))
    sha256 = sha256_of(certificate)
    settings.trusted_ca_dir.mkdir(parents=True, exist_ok=True)
    (settings.trusted_ca_dir / f"{sha256}.pem").write_bytes(as_pem(certificate))

    response = await client.patch(
        f"/api/v1/trusted-cas/{sha256}", json={"for_new_probes": True}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "trusted_ca.expired"
