"""The check the enrolment form bases its 4.x default on, against real TLS.

A local server plays the probe adapter with a certificate that, like PRTG's,
names a host and no address. What the check reports has to be what a probe
given the same address, server name and CA would run into.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import ssl
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.core.errors import ProbeProtocolError
from app.domain.models import probe_id_of_identity
from app.infrastructure.probe_helper import HelperCommand, HelperRequest
from app.services import mpp4
from app.services.mpp4 import AdapterState, CoreTarget, check_adapter

ADAPTER_NAME = "prtg.example.test"


def _adapter_certificate(tmp_path: Path) -> tuple[str, Path, Path]:
    """A CA and an adapter certificate it signed, DNS name only."""
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Example CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ADAPTER_NAME)])
        )
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(ADAPTER_NAME)]), False)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_path = tmp_path / "adapter.pem"
    key_path = tmp_path / "adapter.key"
    cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca.public_bytes(serialization.Encoding.PEM).decode(), cert_path, key_path


@pytest.fixture
async def adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[str]:
    """A TLS listener on a free port, which the check is pointed at."""
    ca_pem, cert_path, key_path = _adapter_certificate(tmp_path)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert_path, key_path)

    async def accept(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.close()

    server = await asyncio.start_server(accept, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(mpp4, "CORE_ADAPTER_PORT", port)
    async with server:
        yield ca_pem
        server.close()


async def test_an_adapter_that_verifies_is_ready(adapter: str) -> None:
    result = await check_adapter(
        CoreTarget(address="127.0.0.1", server_name=ADAPTER_NAME, ca_pem=adapter)
    )
    assert result.state is AdapterState.READY, result.details


async def test_an_address_without_a_server_name_fails_like_a_probe_would(
    adapter: str,
) -> None:
    """The certificate names a host; a probe dialling the IP needs the name."""
    result = await check_adapter(
        CoreTarget(address="127.0.0.1", server_name=None, ca_pem=adapter)
    )
    assert result.state is AdapterState.UNTRUSTED
    assert result.details


async def test_a_ca_the_adapter_does_not_chain_to_is_untrusted(
    adapter: str, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    other_ca, _, _ = _adapter_certificate(other)
    result = await check_adapter(
        CoreTarget(address="127.0.0.1", server_name=ADAPTER_NAME, ca_pem=other_ca)
    )
    assert result.state is AdapterState.UNTRUSTED


async def test_nothing_listening_is_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A port that was free a moment ago and has nobody on it now.
    probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = probe.sockets[0].getsockname()[1]
    probe.close()
    await probe.wait_closed()
    monkeypatch.setattr(mpp4, "CORE_ADAPTER_PORT", port)

    result = await check_adapter(
        CoreTarget(address="127.0.0.1", server_name=ADAPTER_NAME, ca_pem=None)
    )
    assert result.state is AdapterState.UNREACHABLE


async def test_a_plain_tcp_service_is_not_taken_for_an_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Something answers on the port, but it does not speak TLS."""

    async def talk(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"INFO {}\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(talk, "127.0.0.1", 0)
    monkeypatch.setattr(mpp4, "CORE_ADAPTER_PORT", server.sockets[0].getsockname()[1])
    async with server:
        result = await check_adapter(
            CoreTarget(address="127.0.0.1", server_name=ADAPTER_NAME, ca_pem=None)
        )
    assert result.state in {AdapterState.UNCONFIRMED, AdapterState.UNREACHABLE}
    assert result.state is not AdapterState.READY


# --- The id in a 4.x access token -------------------------------------------


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        (
            "b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab:EXAMPLEKEY~",
            "b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab",
        ),
        ("b33c1a0d-aed6-4e3b-b95b-17dbedbb1fab", None),
        ("not-an-id:EXAMPLEKEY", None),
        ("", None),
        (None, None),
    ],
)
def test_the_probe_id_is_read_from_the_token(
    identity: str | None, expected: str | None
) -> None:
    assert probe_id_of_identity(identity) == expected


# --- The two 4.x requests with four arguments -------------------------------


def test_only_mpp4_requests_carry_a_fourth_argument() -> None:
    request = HelperRequest(
        command=HelperCommand.MPP_PROVISION,
        arguments=("192.0.2.20", "prtg.example.test", "Berlin", "check"),
    )
    assert request.encode() == (
        "mpp-provision\t192.0.2.20\tprtg.example.test\tBerlin\tcheck\n"
    )
    migrate = HelperRequest(
        command=HelperCommand.MPP_MIGRATE,
        arguments=("192.0.2.20", "-", "check", "overlay"),
    )
    assert migrate.encode() == "mpp-migrate\t192.0.2.20\t-\tcheck\toverlay\n"
    with pytest.raises(ProbeProtocolError) as three:
        HelperRequest(command=HelperCommand.MPP_UPGRADE, arguments=("a", "b", "c", "d"))
    assert "at most 3 arguments" in (three.value.details or "")
    with pytest.raises(ProbeProtocolError) as four:
        HelperRequest(
            command=HelperCommand.MPP_PROVISION, arguments=("a", "b", "c", "d", "e")
        )
    assert "at most 4 arguments" in (four.value.details or "")


def test_mpp_provision_refuses_an_empty_argument() -> None:
    # Tab is IFS whitespace to the helper's read: an empty field would vanish
    # and the probe name would arrive as the server name.
    with pytest.raises(ProbeProtocolError) as empty:
        HelperRequest(
            command=HelperCommand.MPP_PROVISION,
            arguments=("192.0.2.20", "", "Berlin"),
        )
    assert "empty" in (empty.value.details or "")
