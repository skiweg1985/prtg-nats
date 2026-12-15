"""Setting an iperf endpoint up by reaching out to it, and taking it back off.

The push path exists because the bootstrap one assumes something the topology
usually does not give: that the endpoint can reach this installation. It cannot,
when it stands on a public address and the platform does not. What it can do is
answer an SSH connection - which it has to anyway, or the management channel
would not work at all.

So these tests hold the things that follow from that. The administrator
credentials never reach the job payload. The host keys are accepted before they
travel. And removal takes the probes' credentials away before the endpoint stops
accepting them, because the other order strands the fleet.
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.config import Settings, get_settings
from app.core.errors import ProbeRejectedError
from app.core.permissions import RoleName
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.iperf_helper import IperfHelperClient
from app.infrastructure.known_hosts import HostKey
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.services import job_secrets
from app.services.events import get_broadcaster
from app.services.provisioning import ProvisioningService
from app.workers.job_runner import JobRunner
from tests.conftest import (
    SETUP_CODE,
    ScriptedTransport,
    write_probe_inventory,
    write_sensor,
    write_tool_artifact,
)

PASSWORD = "correct-horse-battery"
PUBLIC_KEY = "-----BEGIN PUBLIC KEY-----\nMIIBIjANBg\n-----END PUBLIC KEY-----\n"

HOST_KEY_LINE = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample"

ENDPOINT_INFO = """OK endpoint-info
helper=1
hostname=iperf.example.test
iperf3=3.16
service=active
port=5201
username=prtg-probe
public_key_sha256=abc123
peer=203.0.113.7
"""


def _setup_answer() -> str:
    encoded = base64.b64encode(PUBLIC_KEY.encode("utf-8")).decode("ascii")
    return (
        f"OK endpoint-setup\nport=5201\nusername=prtg-probe\npublic_key_b64={encoded}\n"
    )


class _Report:
    def __init__(self) -> None:
        self.lines = ["staged", "installed"]


class RecordingInstaller:
    """Stands in for the one outbound SSH connection.

    Records what it was asked to do, so a test can assert on the credentials
    and the command without a host to sign in to.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.failure: Exception | None = None
        # What the host would report when asked for its userspace platform.
        # None leaves the question unasked, as an older installer would.
        self.platform: str | None = None
        self.staged: Any = None

    async def __call__(self, **kwargs: Any) -> _Report:
        self.calls.append(kwargs)
        if self.failure is not None:
            raise self.failure
        tools = kwargs.get("tools")
        if tools is not None and self.platform is not None:
            self.staged = tools(self.platform)
        return _Report()


@pytest.fixture
def installer(monkeypatch: pytest.MonkeyPatch) -> RecordingInstaller:
    recorder = RecordingInstaller()
    monkeypatch.setattr(
        "app.workers.handlers.iperf_provisioning.install_access", recorder
    )
    return recorder


@pytest.fixture
def scanner(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _scan(host: str, port: int = 22, **_: Any) -> tuple[HostKey, ...]:
        key = HostKey.parse(HOST_KEY_LINE)
        assert key is not None
        return (key,)

    monkeypatch.setattr("app.api.v1.routes.iperf.scan_host_keys", _scan)


def _build_runner(
    settings: Settings, transport: ScriptedTransport
) -> tuple[JobRunner, IperfHelperClient]:
    runner = JobRunner(
        settings=settings,
        broadcaster=get_broadcaster(),
        runtime=RuntimeFileStore(settings),
        helper=ProbeHelperClient(transport),
        catalog=SensorCatalog(settings.sensor_source_dir),
        docker=DockerAdapter(settings.docker_socket),
    )
    return runner, IperfHelperClient(transport)


async def _drain(
    runner: JobRunner, endpoints: IperfHelperClient, *, rounds: int = 12
) -> None:
    import app.workers.context as context_module

    original = context_module.build_client
    context_module.build_client = lambda settings: endpoints  # type: ignore[assignment]
    try:
        for _ in range(rounds):
            if not await runner._claim_and_run():
                return
    finally:
        context_module.build_client = original  # type: ignore[assignment]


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


def _initialise() -> None:
    settings = get_settings()
    ProvisioningService(settings, DockerAdapter(settings)).initialise_runtime()


async def _provision(client: AsyncClient, **overrides: Any) -> dict:
    body: dict[str, Any] = {
        "name": "berlin",
        "host": "iperf.example.test",
        "ssh_source_cidr": "203.0.113.7/32",
        "host_keys": [HOST_KEY_LINE],
        "admin": {"username": "ops", "password": "hunter2"},
    } | overrides
    response = await client.post("/api/v1/iperf-endpoints", json=body)
    assert response.status_code == 202, response.text
    return response.json()


def _write_endpoint(
    project_dir: Path, name: str = "berlin", *, managed: bool = True
) -> None:
    (project_dir / "runtime" / "iperf" / f"{name}.env").write_text(
        f"IPERF_NAME={name}\n"
        "IPERF_HOST=iperf.example.test\n"
        "IPERF_PORT=5201\n"
        "IPERF_USERNAME=prtg-probe\n"
        "IPERF_PASSWORD=oldpassword\n"
        f"IPERF_MANAGED={'true' if managed else 'false'}\n"
        "IPERF_SSH_PORT=22\n",
        encoding="utf-8",
    )
    (project_dir / "runtime" / "iperf" / f"{name}.pem").write_text(
        PUBLIC_KEY, encoding="utf-8"
    )


@pytest.fixture
def shell_endpoint(settings: Settings) -> Path:
    path = settings.iperf_dir / "berlin.env"
    path.write_text(
        "IPERF_NAME=berlin\nIPERF_KIND=iperf3\nIPERF_HOST=iperf.example.test\n"
        "IPERF_PORT=5201\nIPERF_USERNAME=prtg-probe\nIPERF_PASSWORD=example-old\n"
        "IPERF_UPDATED=2026-01-02T03:04:05Z\n"
    )
    path.with_suffix(".pem").write_text(PUBLIC_KEY)
    write_probe_inventory(settings.project_dir, "probe-1", endpoints=("berlin",))
    return path


@pytest.mark.parametrize("extra", ["", "IPERF_MANAGED=true\n", "IPERF_SSH_PORT=2222\n"])
async def test_shell_endpoint_needs_an_explicit_management_decision(
    client: AsyncClient, shell_endpoint: Path, extra: str
) -> None:
    await _sign_in(client)
    shell_endpoint.write_text(shell_endpoint.read_text() + extra)
    before = shell_endpoint.read_bytes()
    url = "/api/v1/iperf-endpoints/berlin"
    row = (await client.get(url)).json()
    assert row["managed"] is False and row["takeover_required"] is True
    assert row["holders"][0]["probe"] == "probe-1"
    assert row["ssh_port"] == (2222 if "2222" in extra else 22)
    for response in (
        await client.post(f"{url}/rotate"),
        await client.put(f"{url}/credentials", json={"password": "new-example"}),
    ):
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "iperf.access_unverified"
    assert (await client.get("/api/v1/jobs")).json() == []
    assert shell_endpoint.read_bytes() == before


@pytest.mark.parametrize("mode", ["external", "verify", "reinstall"])
async def test_shell_endpoint_adoption_keeps_the_measurement_and_its_holders(
    client: AsyncClient,
    settings: Settings,
    shell_endpoint: Path,
    installer: RecordingInstaller,
    transport: ScriptedTransport,
    mode: str,
) -> None:
    await _sign_in(client)
    runtime = RuntimeFileStore(settings)
    before = runtime.read_iperf_profile_material("berlin")
    original = shell_endpoint.read_bytes()
    digest = hashlib.sha256(PUBLIC_KEY.encode()).hexdigest()
    transport.responses["endpoint-info"] = ENDPOINT_INFO.replace("abc123", digest)
    if mode == "reinstall":
        accepted = await _provision(client, takeover=True, ssh_port=2222)
    else:
        response = await client.post(
            "/api/v1/iperf-endpoints/berlin/adopt",
            json={"mode": mode, "ssh_port": 2222},
        )
        assert response.status_code == 202, response.text
        accepted = response.json()
    await _drain(*_build_runner(settings, transport))
    job = await client.get(f"/api/v1/jobs/{accepted['job_id']}")
    assert job.json()["status"] == "successful", job.text
    assert before.password not in job.text
    assert len(installer.calls) == (1 if mode == "reinstall" else 0)
    if installer.calls:
        assert installer.calls[0]["tools"] is None
    managed = mode != "external"
    assert transport.commands() == (["endpoint-info"] if managed else [])
    assert shell_endpoint.read_bytes().startswith(original)
    assert shell_endpoint.stat().st_mode & 0o777 == 0o600
    assert runtime.read_iperf_profile_material("berlin") == before
    assert runtime.assigned_iperf("probe-1") == ("berlin",)
    row = (await client.get("/api/v1/iperf-endpoints")).json()[0]
    assert row["managed"] is managed and row["takeover_required"] is False
    assert row["ssh_port"] == 2222 and row["holders"][0]["probe"] == "probe-1"


@pytest.mark.parametrize("answer", [ENDPOINT_INFO, ProbeRejectedError()])
@pytest.mark.parametrize("reinstall", [False, True])
async def test_missing_helper_or_mismatched_key_does_not_grant_management(
    client: AsyncClient,
    settings: Settings,
    shell_endpoint: Path,
    transport: ScriptedTransport,
    answer: object,
    installer: RecordingInstaller,
    reinstall: bool,
) -> None:
    await _sign_in(client)
    before = shell_endpoint.read_bytes()
    transport.responses["endpoint-info"] = answer
    if reinstall:
        accepted = await _provision(client, takeover=True)
    else:
        response = await client.post(
            "/api/v1/iperf-endpoints/berlin/adopt", json={"mode": "verify"}
        )
        accepted = response.json()
    await _drain(*_build_runner(settings, transport))
    job = (await client.get(f"/api/v1/jobs/{accepted['job_id']}")).json()
    assert len(installer.calls) == int(reinstall)
    assert job["error_code"] == "iperf.access_unverified"
    assert transport.commands() == ["endpoint-info"]
    assert shell_endpoint.read_bytes() == before


async def test_queued_rotation_rechecks_management_before_touching_the_host(
    client: AsyncClient, settings: Settings, transport: ScriptedTransport
) -> None:
    await _sign_in(client)
    _write_endpoint(settings.project_dir)
    response = await client.post("/api/v1/iperf-endpoints/berlin/rotate")
    assert response.status_code == 202
    path = settings.iperf_dir / "berlin.env"
    path.write_text(path.read_text().split("IPERF_MANAGED")[0])
    before = path.read_bytes()
    await _drain(*_build_runner(settings, transport))
    assert transport.commands() == []
    assert path.read_bytes() == before


# --- Accepting the host ------------------------------------------------------


async def test_the_scan_reports_keys_with_their_fingerprints(
    client: AsyncClient, project_dir: Path, scanner: None
) -> None:
    """Its own step, before any credential travels to that address."""
    await _sign_in(client)
    _initialise()

    response = await client.post(
        "/api/v1/iperf-endpoints/host-keys",
        json={"host": "iperf.example.test", "ssh_port": 22},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["keys"][0]["algorithm"] == "ssh-ed25519"
    assert body["keys"][0]["fingerprint"].startswith("SHA256:")
    assert body["already_pinned"] is False


async def test_a_viewer_cannot_make_the_server_connect_somewhere(
    client: AsyncClient, project_dir: Path, scanner: None
) -> None:
    """The scan reads nothing here but makes this server talk to an address a
    caller named, which is why it needs the manage permission."""
    await _sign_in(client, RoleName.VIEWER)
    _initialise()

    response = await client.post(
        "/api/v1/iperf-endpoints/host-keys", json={"host": "iperf.example.test"}
    )

    assert response.status_code == 403, response.text


# --- The push ----------------------------------------------------------------


async def test_the_admin_credentials_never_reach_the_job_payload(
    client: AsyncClient, project_dir: Path, installer: RecordingInstaller
) -> None:
    """The payload is a database row. A password in it would outlive the run."""
    await _sign_in(client)
    _initialise()

    accepted = await _provision(client)

    job = await client.get(f"/api/v1/jobs/{accepted['job_id']}")
    assert job.status_code == 200, job.text
    serialised = job.text
    assert "hunter2" not in serialised
    assert "admin" not in job.json()["payload"]
    # What is in there is what a reviewer needs: where it went and what it may
    # be reached from.
    assert job.json()["payload"]["host"] == "iperf.example.test"
    assert job.json()["payload"]["ssh_source_cidr"] == "203.0.113.7/32"


async def test_the_push_pins_first_then_installs_then_sets_up(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
    installer: RecordingInstaller,
) -> None:
    await _sign_in(client)
    _initialise()
    transport.responses.update(
        {"endpoint-info": ENDPOINT_INFO, "endpoint-setup": _setup_answer()}
    )

    await _provision(client)
    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    # The host key is pinned before the sign-in, which is what makes the
    # operator's acceptance count for anything.
    pinned = settings.ssh_known_hosts_path.read_text(encoding="utf-8")
    assert "AAAAC3NzaC1lZDI1NTE5AAAAIExample" in pinned

    assert len(installer.calls) == 1
    call = installer.calls[0]
    assert call["credentials"].username == "ops"
    assert call["credentials"].password == "hunter2"
    # The enrolment script is what installs the restricted access, and the
    # source network is not optional on that command line.
    assert "--source-cidr" in call["command"]
    assert "203.0.113.7/32" in call["command"]
    assert set(call["files"]) == {
        "iperf-enroll.sh",
        "prtg-nats-iperf-helper",
        "setup-iperf3-endpoint.sh",
        "management.pub",
    }

    # And then the same finish as the bootstrap path.
    assert [request.command.value for _, request in transport.calls] == [
        "endpoint-info",
        "endpoint-setup",
    ]
    record = (project_dir / "runtime" / "iperf" / "berlin.env").read_text(
        encoding="utf-8"
    )
    assert "IPERF_MANAGED=true" in record
    assert "IPERF_SSH_PORT=22" in record


async def test_the_push_ships_the_release_iperf3_where_the_release_has_one(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
    installer: RecordingInstaller,
) -> None:
    # Ubuntu 24.04 carries iperf3 3.16, too old for authenticated endpoints.
    # The release already builds 3.21 for the probes; the endpoint gets the
    # same bytes, with the digest the host checks before it runs anything.
    build = b"\x7fELF release iperf3"
    write_tool_artifact(project_dir, "iperf3", "linux-amd64-glibc", build)
    installer.platform = "linux-amd64-glibc"
    await _sign_in(client)
    _initialise()
    transport.responses.update(
        {"endpoint-info": ENDPOINT_INFO, "endpoint-setup": _setup_answer()}
    )

    accepted = await _provision(client)
    runner, endpoints = _build_runner(get_settings(), transport)
    await _drain(runner, endpoints)

    staged = installer.staged
    assert staged.files == {"iperf3": build}
    digest = hashlib.sha256(build).hexdigest()
    assert staged.arguments == [
        "--iperf3",
        "@@STAGE@@/iperf3",
        "--iperf3-sha256",
        digest,
        "--iperf3-version",
        "3.21",
        "--iperf3-platform",
        "linux-amd64-glibc",
    ]
    log = await client.get(f"/api/v1/jobs/{accepted['job_id']}/log")
    shipped = [e for e in log.json() if e["code"] == "jobs.iperf.release_iperf3"]
    assert shipped and shipped[0]["params"]["version"] == "3.21"


async def test_a_host_without_a_release_build_keeps_its_own_iperf3(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
    installer: RecordingInstaller,
) -> None:
    # ARMv6 has no release build. Nothing is staged, and the setup script's
    # own version check decides whether the system package is good enough.
    write_tool_artifact(project_dir, "iperf3", "linux-amd64-glibc", b"elf")
    installer.platform = "linux-armhf-v6-glibc"
    await _sign_in(client)
    _initialise()
    transport.responses.update(
        {"endpoint-info": ENDPOINT_INFO, "endpoint-setup": _setup_answer()}
    )

    accepted = await _provision(client)
    runner, endpoints = _build_runner(get_settings(), transport)
    await _drain(runner, endpoints)

    assert installer.staged.files == {}
    assert installer.staged.arguments == []
    log = await client.get(f"/api/v1/jobs/{accepted['job_id']}/log")
    codes = [entry["code"] for entry in log.json()]
    assert "jobs.iperf.system_iperf3" in codes
    assert "jobs.iperf.release_iperf3" not in codes


async def test_a_release_without_built_artifacts_still_sets_up_endpoints(
    client: AsyncClient,
    transport: ScriptedTransport,
    installer: RecordingInstaller,
) -> None:
    # A source checkout has no manifest. The endpoint's own iperf3 may well be
    # new enough, and the setup script is what checks that.
    installer.platform = "linux-amd64-glibc"
    await _sign_in(client)
    _initialise()
    transport.responses.update(
        {"endpoint-info": ENDPOINT_INFO, "endpoint-setup": _setup_answer()}
    )

    accepted = await _provision(client)
    runner, endpoints = _build_runner(get_settings(), transport)
    await _drain(runner, endpoints)

    assert installer.staged.files == {}
    job = (await client.get(f"/api/v1/jobs/{accepted['job_id']}")).json()
    assert job["status"] == "successful"


async def test_a_failed_sign_in_leaves_no_record(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
    installer: RecordingInstaller,
) -> None:
    await _sign_in(client)
    _initialise()
    installer.failure = RuntimeError("permission denied")

    await _provision(client)
    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    assert not (project_dir / "runtime" / "iperf" / "berlin.env").exists()


async def test_a_sign_in_without_any_credential_is_refused(
    client: AsyncClient, project_dir: Path, installer: RecordingInstaller
) -> None:
    await _sign_in(client)
    _initialise()

    response = await client.post(
        "/api/v1/iperf-endpoints",
        json={
            "name": "berlin",
            "host": "iperf.example.test",
            "ssh_source_cidr": "203.0.113.7/32",
            "host_keys": [HOST_KEY_LINE],
            "admin": {"username": "ops"},
        },
    )

    assert response.status_code == 422, response.text


# --- Registering one somebody else operates ----------------------------------


async def test_a_foreign_endpoint_is_recorded_without_touching_anything(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    _initialise()

    response = await client.post(
        "/api/v1/iperf-endpoints/register",
        json={
            "name": "provider",
            "host": "iperf.provider.example",
            "port": 5201,
            "username": "customer",
            "password": "given-to-us",
            "public_key_pem": PUBLIC_KEY,
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["managed"] is False
    record = (project_dir / "runtime" / "iperf" / "provider.env").read_text(
        encoding="utf-8"
    )
    assert "IPERF_MANAGED=false" in record


async def test_credentials_for_a_foreign_endpoint_are_all_or_nothing(
    client: AsyncClient, project_dir: Path
) -> None:
    """Half the credentials is a sensor that fails on every single run."""
    await _sign_in(client)
    _initialise()

    without_password = await client.post(
        "/api/v1/iperf-endpoints/register",
        json={"name": "a", "host": "h.example", "username": "customer"},
    )
    assert without_password.status_code == 422, without_password.text

    without_key = await client.post(
        "/api/v1/iperf-endpoints/register",
        json={
            "name": "b",
            "host": "h.example",
            "username": "customer",
            "password": "x",
        },
    )
    assert without_key.status_code == 422, without_key.text


@pytest.mark.parametrize(
    "password",
    [
        " leading",
        "trailing ",
        "line\nbreak",
        "nul\u0000byte",
        "tab\tinside",
        "unicode\u2028line",
    ],
)
async def test_foreign_password_update_rejects_values_the_profile_cannot_preserve(
    client: AsyncClient,
    project_dir: Path,
    password: str,
) -> None:
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    record = project_dir / "runtime" / "iperf" / "provider.env"
    before = record.read_bytes()

    response = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": password},
    )

    assert response.status_code == 422, response.text
    assert password not in response.text
    assert record.read_bytes() == before
    jobs = await client.get("/api/v1/jobs")
    assert jobs.status_code == 200, jobs.text
    assert jobs.json() == []


async def test_a_foreign_endpoint_cannot_be_rotated_from_here(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)

    response = await client.post("/api/v1/iperf-endpoints/provider/rotate")

    assert response.status_code == 409, response.text


async def test_foreign_credentials_are_updated_and_redeployed_without_contacting_host(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The password comes from its operator, so only our side is changed.

    The job writes the protected runtime record and every profile that already
    holds it. It never opens the endpoint management channel: a foreign host is
    outside this platform's control, even when its operator gives us a new
    measurement password.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    _write_endpoint(project_dir, "secondary", managed=False)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(
        project_dir,
        "mpp-berlin",
        sensors=("iperf-throughput",),
        endpoints=("provider",),
    )
    write_probe_inventory(
        project_dir,
        "mpp-hamburg",
        sensors=("iperf-throughput",),
        endpoints=("provider", "secondary"),
    )
    original_key = (project_dir / "runtime" / "iperf" / "provider.pem").read_bytes()
    new_password = "replacement-known-only-to-the-provider"

    accepted = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": new_password},
    )

    assert accepted.status_code == 202, accepted.text
    assert new_password not in accepted.text
    job_id = accepted.json()["job_id"]
    queued = await client.get(f"/api/v1/jobs/{job_id}")
    assert queued.status_code == 200, queued.text
    assert new_password not in queued.text
    persisted = queued.json()["payload"]
    assert {key: value for key, value in persisted.items() if key != "_resources"} == {
        "name": "provider",
        "probes": ["mpp-berlin", "mpp-hamburg"],
        "sensors": ["iperf-throughput"],
    }
    resources = persisted["_resources"]
    assert resources[0] == "iperf:provider"
    assert len(resources) == 3
    assert all(resource.startswith("probe:") for resource in resources[1:])
    assert "probe:mpp-berlin" not in resources
    assert "probe:mpp-hamburg" not in resources

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    record = (project_dir / "runtime" / "iperf" / "provider.env").read_text(
        encoding="utf-8"
    )
    assert f"IPERF_PASSWORD={new_password}" in record
    assert "IPERF_USERNAME=prtg-probe" in record
    assert "IPERF_MANAGED=false" in record
    assert (
        project_dir / "runtime" / "iperf" / "provider.env"
    ).stat().st_mode & 0o777 == 0o600
    assert (
        project_dir / "runtime" / "iperf" / "provider.pem"
    ).read_bytes() == original_key

    # Berlin holds one endpoint, so both names receive the new profile.
    berlin = [
        request
        for label, request in transport.calls
        if label == "mpp-berlin" and request.command.value == "sensor-write-profile"
    ]
    assert [request.arguments[1] for request in berlin] == ["provider", "default"]
    assert berlin[0].payload == berlin[1].payload
    assert all(new_password in (request.payload or "") for request in berlin)

    # Hamburg holds two. Its named profile changes and the ambiguous alias is
    # removed, not silently pointed at one of them.
    hamburg = [
        request
        for label, request in transport.calls
        if label == "mpp-hamburg"
        and request.command.value in {"sensor-write-profile", "sensor-remove-profile"}
    ]
    assert [request.command.value for request in hamburg] == [
        "sensor-write-profile",
        "sensor-remove-profile",
    ]
    assert hamburg[0].arguments[1] == "provider"
    assert hamburg[1].arguments[1] == "default"

    # The only destinations are holders. No endpoint-* request is made.
    assert {label for label, _ in transport.calls} == {"mpp-berlin", "mpp-hamburg"}
    assert not any(
        request.command.value.startswith("endpoint-") for _, request in transport.calls
    )

    finished = await client.get(f"/api/v1/jobs/{job_id}")
    log = await client.get(f"/api/v1/jobs/{job_id}/log")
    events = await client.get(f"/api/v1/jobs/{job_id}/events")
    audit = await client.get(
        "/api/v1/audit-events",
        params={"action": "iperf.foreign_credentials_update", "object_id": "provider"},
    )
    assert finished.json()["status"] == "successful"
    assert finished.json()["result"] == {
        "endpoint": "provider",
        "succeeded": ["mpp-berlin", "mpp-hamburg"],
        "failed": [],
    }
    assert len(audit.json()) == 1
    assert new_password not in finished.text
    assert new_password not in log.text
    assert new_password not in events.text
    assert new_password not in audit.text


async def test_foreign_credential_update_reports_each_probe_failure(
    client: AsyncClient,
    project_dir: Path,
) -> None:
    """One stale probe must not hide what happened to the rest of the fleet."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    for probe in ("mpp-berlin", "mpp-hamburg"):
        write_probe_inventory(
            project_dir,
            probe,
            sensors=("iperf-throughput",),
            endpoints=("provider",),
        )
    new_password = "another-provider-password"

    class RefusesHamburg(ScriptedTransport):
        async def run(self, connection, request, timeout):  # type: ignore[no-untyped-def]
            if connection.label == "mpp-hamburg":
                raise ProbeRejectedError(
                    params={"probe": "mpp-hamburg", "command": request.command.value},
                    details=f"profile rejected after reading {new_password}",
                )
            return await super().run(connection, request, timeout)

    accepted = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": new_password},
    )
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, RefusesHamburg())
    await _drain(runner, endpoints)

    job = (await client.get(f"/api/v1/jobs/{accepted.json()['job_id']}")).json()
    assert job["status"] == "partially_successful"
    assert job["result"]["succeeded"] == ["mpp-berlin"]
    assert job["result"]["failed"] == [
        {
            "probe": "mpp-hamburg",
            "details": "profile rejected after reading ••••••••",
        }
    ]
    log = await client.get(f"/api/v1/jobs/{accepted.json()['job_id']}/log")
    events = await client.get(f"/api/v1/jobs/{accepted.json()['job_id']}/events")
    profile_events = [
        event
        for event in log.json()
        if event["code"]
        in {"jobs.iperf.profile_deployed", "jobs.iperf.probe_locked_out"}
    ]
    assert [(event["code"], event["target"]) for event in profile_events] == [
        ("jobs.iperf.profile_deployed", "mpp-berlin"),
        ("jobs.iperf.probe_locked_out", "mpp-hamburg"),
    ]
    assert profile_events[1]["raw"] == "profile rejected after reading ••••••••"
    assert new_password not in str(job)
    assert new_password not in log.text
    assert new_password not in events.text
    retry = await client.post(f"/api/v1/jobs/{accepted.json()['job_id']}/retry")
    assert retry.status_code == 409, retry.text
    assert new_password not in retry.text


async def test_foreign_credential_update_refreshes_a_holder_added_while_queued(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The holder set is authoritative only after the endpoint lock is held."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(
        project_dir,
        "mpp-berlin",
        sensors=("iperf-throughput",),
        endpoints=(),
    )

    deploy = await client.post(
        "/api/v1/iperf-endpoints/provider/deploy",
        json={"probes": ["mpp-berlin"]},
    )
    update = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": "new-after-deploy"},
    )
    assert [deploy.status_code, update.status_code] == [202, 202]

    queued = await client.get(f"/api/v1/jobs/{update.json()['job_id']}")
    assert queued.json()["payload"]["probes"] == []
    assert any(
        resource.startswith("probe:")
        for resource in queued.json()["payload"]["_resources"]
    )

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    profiles = [
        request.payload
        for _, request in transport.calls
        if request.command.value == "sensor-write-profile"
    ]
    assert len(profiles) == 4
    assert "IPERF3_PASSWORD=oldpassword" in (profiles[0] or "")
    assert "IPERF3_PASSWORD=new-after-deploy" in (profiles[-1] or "")
    finished = await client.get(f"/api/v1/jobs/{update.json()['job_id']}")
    assert finished.json()["result"]["succeeded"] == ["mpp-berlin"]


async def test_foreign_credential_update_does_not_restore_a_revoked_profile(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(
        project_dir,
        "mpp-berlin",
        sensors=("iperf-throughput",),
        endpoints=("provider",),
    )

    revoke = await client.post(
        "/api/v1/iperf-endpoints/provider/revoke",
        json={"probes": ["mpp-berlin"]},
    )
    update = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": "new-after-revoke"},
    )
    assert [revoke.status_code, update.status_code] == [202, 202]

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    assert not any(
        request.command.value == "sensor-write-profile"
        for _, request in transport.calls
    )
    finished = await client.get(f"/api/v1/jobs/{update.json()['job_id']}")
    assert finished.json()["result"] == {
        "endpoint": "provider",
        "succeeded": [],
        "failed": [],
    }


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [("managed", 409), ("unauthenticated", 409), ("missing", 404)],
)
async def test_foreign_credential_update_rejects_other_endpoint_kinds(
    client: AsyncClient,
    project_dir: Path,
    endpoint: str,
    expected: int,
) -> None:
    await _sign_in(client)
    _initialise()
    if endpoint == "managed":
        _write_endpoint(project_dir, endpoint, managed=True)
    elif endpoint == "unauthenticated":
        _write_endpoint(project_dir, endpoint, managed=False)
        record = project_dir / "runtime" / "iperf" / f"{endpoint}.env"
        record.write_text(
            record.read_text(encoding="utf-8").replace(
                "IPERF_USERNAME=prtg-probe", "IPERF_USERNAME="
            ),
            encoding="utf-8",
        )
        (project_dir / "runtime" / "iperf" / f"{endpoint}.pem").unlink()

    response = await client.put(
        f"/api/v1/iperf-endpoints/{endpoint}/credentials",
        json={"password": "not-written"},
    )

    assert response.status_code == expected, response.text


async def test_foreign_credential_update_requires_endpoint_management_permission(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client, RoleName.VIEWER)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)

    response = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": "not-authorised"},
    )

    assert response.status_code == 403, response.text


async def test_iperf_profile_jobs_share_the_same_stable_probe_lock(
    client: AsyncClient, project_dir: Path
) -> None:
    """Update, deploy and revoke must serialize on one lock vocabulary."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(
        project_dir,
        "mpp-berlin",
        sensors=("iperf-throughput",),
        endpoints=("provider",),
    )

    update = await client.put(
        "/api/v1/iperf-endpoints/provider/credentials",
        json={"password": "transient-lock-test-value"},
    )
    deploy = await client.post(
        "/api/v1/iperf-endpoints/provider/deploy",
        json={"probes": ["mpp-berlin"]},
    )
    revoke = await client.post(
        "/api/v1/iperf-endpoints/provider/revoke",
        json={"probes": ["mpp-berlin"]},
    )
    assert [update.status_code, deploy.status_code, revoke.status_code] == [
        202,
        202,
        202,
    ]

    async def resources(job_id: str) -> list[str]:
        job = await client.get(f"/api/v1/jobs/{job_id}")
        return job.json()["payload"]["_resources"]

    declared = [
        await resources(response.json()["job_id"])
        for response in (update, deploy, revoke)
    ]
    assert all("iperf:provider" in resources for resources in declared)
    probe_locks = [
        next(resource for resource in resources if resource.startswith("probe:"))
        for resources in declared
    ]
    assert probe_locks[0] == probe_locks[1] == probe_locks[2]
    assert probe_locks[0] != "probe:mpp-berlin"
    job_secrets.discard(update.json()["job_id"])


async def test_sensor_rollouts_lock_endpoints_while_they_seed_credentials(
    client: AsyncClient, project_dir: Path
) -> None:
    """A first sensor rollout can create holders, so it joins the same lock."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir, "provider", managed=False)
    _write_endpoint(project_dir, "other-kind", managed=False)
    other_record = project_dir / "runtime" / "iperf" / "other-kind.env"
    other_record.write_text(
        f"IPERF_KIND=vendor\n{other_record.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", endpoints=())
    probe_id = (await client.get("/api/v1/probes")).json()[0]["id"]

    deployment = await client.post(
        "/api/v1/deployments",
        json={"sensor": "iperf-throughput", "probe_ids": [probe_id]},
    )
    assert deployment.status_code == 202, deployment.text
    job_id = deployment.json()["job_id"]
    original = await client.get(f"/api/v1/jobs/{job_id}")
    assert {"iperf:provider", "iperf:other-kind"}.issubset(
        original.json()["payload"]["_resources"]
    )

    cancelled = await client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    retried = await client.post(f"/api/v1/jobs/{job_id}/retry")
    assert retried.status_code == 202, retried.text
    retry_job = await client.get(f"/api/v1/jobs/{retried.json()['job_id']}")
    assert {"iperf:provider", "iperf:other-kind"}.issubset(
        retry_job.json()["payload"]["_resources"]
    )


# --- Rotation ----------------------------------------------------------------


async def test_rotation_sets_a_new_password_and_carries_it_to_the_probes(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The second half is not a follow-up: without it the probes are locked
    out by the very change that was meant to be routine."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))
    (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").write_text(
        "berlin\n", encoding="utf-8"
    )
    transport.responses.update({"endpoint-setup": _setup_answer()})

    accepted = await client.post("/api/v1/iperf-endpoints/berlin/rotate")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    sent = [request.command.value for _, request in transport.calls]
    assert "endpoint-setup" in sent
    assert "sensor-write-profile" in sent

    # The profile carries the whole endpoint, not only its credentials. That is
    # what lets a PRTG sensor say "--profile berlin" and nothing else - with
    # the address configured separately, the two could name different endpoints
    # and the run would fail to authenticate for no visible reason.
    written = next(
        request
        for _, request in transport.calls
        if request.command.value == "sensor-write-profile"
    )
    assert written.payload is not None
    assert "IPERF3_HOST=iperf.example.test" in written.payload
    assert "IPERF3_PORT=5201" in written.payload
    assert "IPERF3_USERNAME=prtg-probe" in written.payload
    assert "IPERF3_PASSWORD=" in written.payload
    assert "IPERF3_PUBLIC_KEY_B64=" in written.payload

    record = (project_dir / "runtime" / "iperf" / "berlin.env").read_text(
        encoding="utf-8"
    )
    assert "IPERF_PASSWORD=oldpassword" not in record
    # The key pair on the endpoint is untouched by a credential change, so the
    # stored copy has to survive it - without it no probe could encrypt again.
    assert (project_dir / "runtime" / "iperf" / "berlin.pem").read_text(
        encoding="utf-8"
    ) == PUBLIC_KEY


# --- Removal -----------------------------------------------------------------


async def test_removal_takes_the_probes_first_and_the_record_last(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The reverse order would strand the fleet.

    A failure after the endpoint stops accepting credentials, but before the
    probes lose them, leaves sensors measuring against a host that refuses them
    and no way left to tell the probes about it.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))
    (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").write_text(
        "berlin\n", encoding="utf-8"
    )

    accepted = await client.delete("/api/v1/iperf-endpoints/berlin")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    sent = [request.command.value for _, request in transport.calls]
    assert sent.index("sensor-remove-profile") < sent.index("endpoint-remove")
    assert sent.index("endpoint-remove") < sent.index("unenroll")

    assert not (project_dir / "runtime" / "iperf" / "berlin.env").exists()
    assert not (project_dir / "runtime" / "iperf" / "berlin.pem").exists()
    assert not (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").exists()


async def test_an_unreachable_endpoint_can_still_be_forgotten(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """A machine decommissioned last week still has a record here.

    Refusing to clean that up because the host does not answer would be a
    record nobody can ever remove.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    transport.responses.update(
        {
            "endpoint-remove": RuntimeError("host is gone"),
            "unenroll": RuntimeError("gone"),
        }
    )

    accepted = await client.delete("/api/v1/iperf-endpoints/berlin")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    assert not (project_dir / "runtime" / "iperf" / "berlin.env").exists()


async def test_keep_service_leaves_the_endpoint_running(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)

    accepted = await client.delete("/api/v1/iperf-endpoints/berlin?keep_service=true")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    sent = [request.command.value for _, request in transport.calls]
    assert "endpoint-remove" not in sent
    assert not (project_dir / "runtime" / "iperf" / "berlin.env").exists()


async def test_removing_an_endpoint_that_was_never_registered_is_a_404(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    _initialise()

    response = await client.delete("/api/v1/iperf-endpoints/nowhere")

    assert response.status_code == 404, response.text


async def test_rotation_also_refreshes_the_default_alias(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The alias is the profile the sensors actually use, and it was missed.

    With one endpoint, "default" is what makes --profile unnecessary - so it is
    the profile every PRTG sensor object on this probe reads. Refreshing only
    the one named after the endpoint left that alias on the old password and
    locked out exactly the probes the rotation was meant to keep running, with
    nothing to see but a sensor going red some minutes later.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))
    (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").write_text(
        "berlin\n", encoding="utf-8"
    )
    transport.responses.update({"endpoint-setup": _setup_answer()})

    accepted = await client.post("/api/v1/iperf-endpoints/berlin/rotate")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    written = {
        request.arguments[1]: request.payload
        for _, request in transport.calls
        if request.command.value == "sensor-write-profile"
    }
    assert set(written) == {"berlin", "default"}
    # Byte for byte: the alias is the same profile under a second name, and a
    # difference between the two is the bug this test exists for.
    assert written["default"] == written["berlin"]


async def test_removal_takes_the_default_alias_off_the_probes_too(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """Left behind, it names a host that no longer answers.

    Worse than a missing profile: the sensor finds credentials, tries, and
    reports a failed measurement rather than an endpoint that is gone.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))
    (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").write_text(
        "berlin\n", encoding="utf-8"
    )

    accepted = await client.delete("/api/v1/iperf-endpoints/berlin")
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    removed = [
        request.arguments[1]
        for _, request in transport.calls
        if request.command.value == "sensor-remove-profile"
    ]
    assert removed == ["berlin", "default"]


# --- Deploying and revoking per probe ----------------------------------------


async def test_credentials_reach_only_the_probes_that_were_named(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """The operation the interface had no way to perform.

    Widening what a probe holds used to mean rolling the whole sensor out
    again, and narrowing it meant a terminal - which is why the "deployed to"
    column could be read but not changed.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))
    write_probe_inventory(project_dir, "mpp-hamburg", sensors=("iperf-throughput",))

    accepted = await client.post(
        "/api/v1/iperf-endpoints/berlin/deploy", json={"probes": ["mpp-berlin"]}
    )
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    assert {label for label, _ in transport.calls} == {"mpp-berlin"}
    assert (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").read_text(
        encoding="utf-8"
    ) == "berlin\n"
    assert not (project_dir / "runtime" / "probes" / "mpp-hamburg.iperf").exists()

    listed = await client.get("/api/v1/iperf-endpoints")
    assert listed.status_code == 200, listed.text
    assert [holder["probe"] for holder in listed.json()[0]["holders"]] == ["mpp-berlin"]


async def test_revoking_leaves_the_endpoint_and_the_other_probes_alone(
    client: AsyncClient,
    project_dir: Path,
    transport: ScriptedTransport,
) -> None:
    """Only this probe stops measuring - and stays stopped.

    The assignment is what the next sensor rollout reads, so a revoke that
    removed the file but not the claim would be undone by the next deployment.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    for probe in ("mpp-berlin", "mpp-hamburg"):
        write_probe_inventory(project_dir, probe, sensors=("iperf-throughput",))
        (project_dir / "runtime" / "probes" / f"{probe}.iperf").write_text(
            "berlin\n", encoding="utf-8"
        )

    accepted = await client.post(
        "/api/v1/iperf-endpoints/berlin/revoke", json={"probes": ["mpp-hamburg"]}
    )
    assert accepted.status_code == 202, accepted.text

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    # The alias goes with it: hamburg holds nothing afterwards, so "default"
    # would name an endpoint this probe may no longer measure against.
    removed = [
        request.arguments[1]
        for _, request in transport.calls
        if request.command.value == "sensor-remove-profile"
    ]
    assert removed == ["berlin", "default"]

    assert not (project_dir / "runtime" / "probes" / "mpp-hamburg.iperf").exists()
    assert (project_dir / "runtime" / "probes" / "mpp-berlin.iperf").read_text(
        encoding="utf-8"
    ) == "berlin\n"
    assert (project_dir / "runtime" / "iperf" / "berlin.env").exists()


async def test_a_probe_that_is_not_enrolled_is_refused_rather_than_skipped(
    client: AsyncClient, project_dir: Path
) -> None:
    """A job that quietly did less than it was asked leaves nobody to notice."""
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))

    refused = await client.post(
        "/api/v1/iperf-endpoints/berlin/deploy",
        json={"probes": ["mpp-berlin", "mpp-typo"]},
    )
    assert refused.status_code == 404, refused.text


async def test_a_viewer_cannot_hand_credentials_to_a_probe(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client, RoleName.VIEWER)
    _initialise()
    _write_endpoint(project_dir)

    refused = await client.post(
        "/api/v1/iperf-endpoints/berlin/deploy", json={"probes": ["mpp-berlin"]}
    )
    assert refused.status_code == 403, refused.text


# --- What PRTG needs, per probe ----------------------------------------------


async def test_a_lone_endpoint_needs_no_parameter_in_prtg(
    client: AsyncClient, project_dir: Path
) -> None:
    """One endpoint on a probe means the "default" alias, and nothing to paste.

    The sensor reads address, port and user out of that profile, so a sensor
    object in PRTG carries only what it measures - not where.
    """
    await _sign_in(client)
    _write_endpoint(project_dir, "berlin")
    write_probe_inventory(project_dir, "mpp-berlin", endpoints=("berlin",))

    listed = await client.get("/api/v1/iperf-endpoints")
    assert listed.status_code == 200, listed.text
    (holder,) = listed.json()[0]["holders"]
    assert holder == {
        "probe": "mpp-berlin",
        "endpoints_held": 1,
        "uses_default_alias": True,
        "parameter_line": "",
    }


async def test_a_second_endpoint_makes_the_profile_mandatory(
    client: AsyncClient, project_dir: Path
) -> None:
    """The line belongs to the pair, not to the endpoint.

    The same endpoint answers differently for a probe that holds it alone and
    for one that holds two - because on the second the alias is gone and every
    sensor object has to name what it measures against.
    """
    await _sign_in(client)
    _write_endpoint(project_dir, "berlin")
    _write_endpoint(project_dir, "hamburg")
    write_probe_inventory(project_dir, "mpp-both", endpoints=("berlin", "hamburg"))
    write_probe_inventory(project_dir, "mpp-lone", endpoints=("berlin",))

    listed = await client.get("/api/v1/iperf-endpoints")
    endpoints = {entry["name"]: entry for entry in listed.json()}

    holders = {holder["probe"]: holder for holder in endpoints["berlin"]["holders"]}
    assert holders["mpp-both"]["endpoints_held"] == 2
    assert holders["mpp-both"]["uses_default_alias"] is False
    assert holders["mpp-both"]["parameter_line"] == "--profile berlin"
    # Same endpoint, other probe, other answer.
    assert holders["mpp-lone"]["uses_default_alias"] is True
    assert holders["mpp-lone"]["parameter_line"] == ""

    (hamburg,) = endpoints["hamburg"]["holders"]
    assert hamburg["parameter_line"] == "--profile hamburg"


async def test_a_name_only_the_probe_remembers_is_no_holder(
    client: AsyncClient, project_dir: Path
) -> None:
    """The sidecar outlives a removed endpoint; the answer must not.

    It also must not count towards the alias: a probe holding one registered
    endpoint and one forgotten name still carries "default" for the one that
    is left, which is exactly what the rollout does on the probe.
    """
    await _sign_in(client)
    _write_endpoint(project_dir, "berlin")
    write_probe_inventory(project_dir, "mpp-berlin", endpoints=("berlin", "retired"))

    listed = await client.get("/api/v1/iperf-endpoints")
    assert [entry["name"] for entry in listed.json()] == ["berlin"]
    (holder,) = listed.json()[0]["holders"]
    assert holder["endpoints_held"] == 1
    assert holder["uses_default_alias"] is True


async def test_an_endpoint_can_be_read_on_its_own(
    client: AsyncClient, project_dir: Path
) -> None:
    await _sign_in(client)
    _write_endpoint(project_dir, "berlin")
    write_probe_inventory(project_dir, "mpp-berlin", endpoints=("berlin",))

    one = await client.get("/api/v1/iperf-endpoints/berlin")
    assert one.status_code == 200, one.text
    listed = await client.get("/api/v1/iperf-endpoints")
    assert one.json() == listed.json()[0]

    # A page opened on an endpoint that was removed has to say so, rather than
    # render itself empty.
    missing = await client.get("/api/v1/iperf-endpoints/nowhere")
    assert missing.status_code == 404, missing.text


async def test_a_probe_that_refuses_is_named_with_the_words_it_refused_with(
    client: AsyncClient,
    project_dir: Path,
) -> None:
    """What the probe said, and what the rest of the fleet did anyway.

    The refusal of a helper is precise - "Sensor iperf-throughput is not
    installed" tells an operator exactly what to do next - and it used to be
    replaced along the way by the error code, so the job log read
    "probe.request_rejected" and the technical details said the same again.

    The second half is the outcome: one probe out of two took the credentials,
    which is a partial success. Reporting it as a total failure sent whoever
    read it looking for a problem on the probe that is measuring fine.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    for probe in ("mpp-berlin", "mpp-hamburg"):
        write_probe_inventory(project_dir, probe, sensors=("iperf-throughput",))

    class RefusesHamburg(ScriptedTransport):
        async def run(self, connection, request, timeout):  # type: ignore[no-untyped-def]
            if connection.label == "mpp-hamburg":
                raise ProbeRejectedError(
                    params={"probe": "mpp-hamburg", "command": request.command.value},
                    details="Sensor iperf-throughput is not installed",
                )
            return await super().run(connection, request, timeout)

    transport = RefusesHamburg()
    accepted = await client.post(
        "/api/v1/iperf-endpoints/berlin/deploy",
        json={"probes": ["mpp-berlin", "mpp-hamburg"]},
    )
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]

    settings = get_settings()
    runner, endpoints = _build_runner(settings, transport)
    await _drain(runner, endpoints)

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "partially_successful"
    assert job["result"]["succeeded"] == ["mpp-berlin"]
    (failure,) = job["result"]["failed"]
    assert failure["details"] == "Sensor iperf-throughput is not installed"

    log = (await client.get(f"/api/v1/jobs/{job_id}/log")).json()
    refused = [
        entry for entry in log if entry["code"] == "jobs.iperf.probe_not_reached"
    ]
    assert [entry["raw"] for entry in refused] == [
        "Sensor iperf-throughput is not installed"
    ]


async def test_a_deployment_no_probe_took_says_so_without_a_placeholder(
    client: AsyncClient,
    project_dir: Path,
) -> None:
    """The closing line of a job the handler survived.

    It has no reason to name - nothing was raised - so it cannot borrow the
    message that does. The one it used to borrow left "{{reason}}" standing in
    the log where the cause belongs.
    """
    await _sign_in(client)
    _initialise()
    _write_endpoint(project_dir)
    write_sensor(project_dir, "iperf-throughput", iperf_kind="iperf3")
    write_probe_inventory(project_dir, "mpp-berlin", sensors=("iperf-throughput",))

    class RefusesEveryone(ScriptedTransport):
        async def run(self, connection, request, timeout):  # type: ignore[no-untyped-def]
            raise ProbeRejectedError(
                params={"probe": connection.label, "command": request.command.value},
                details="Sensor iperf-throughput is not installed",
            )

    accepted = await client.post(
        "/api/v1/iperf-endpoints/berlin/deploy", json={"probes": ["mpp-berlin"]}
    )
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]

    settings = get_settings()
    runner, endpoints = _build_runner(settings, RefusesEveryone())
    await _drain(runner, endpoints)

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert job["status"] == "failed"
    assert job["error_code"] == "jobs.all_targets_failed"

    log = (await client.get(f"/api/v1/jobs/{job_id}/log")).json()
    closing = log[-1]
    assert closing["code"] == "jobs.failed_targets"
    assert closing["params"]["failed"] == "1"
