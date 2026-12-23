"""Outside CAs: what is admitted, how it is stored and what a probe is sent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization

from app.core.config import Settings
from app.core.errors import (
    AppError,
    NotFoundError,
    TrustedCaExpiredError,
    TrustedCaInvalidFileError,
    TrustedCaLimitError,
    TrustedCaNotAuthorityError,
    TrustedCaPrivateKeyError,
)
from app.domain.enums import DeviationKind, ServiceState, TrustedCaState
from app.domain.models import (
    DesiredProbeState,
    ObservedProbeState,
    TrustedCaAssignment,
    parse_probe_info,
)
from app.domain.reconciliation import build_plan, find_deviations
from app.infrastructure import trusted_cas
from app.infrastructure.probe_helper.protocol import HelperCommand, parse_response
from app.infrastructure.trusted_cas import (
    TrustedCaStore,
    parse_upload,
    render_payload,
)
from app.services.trusted_cas import probe_trusted_cas
from tests.certificates import as_pem, make_certificate, sha256_of

A, B, C = "a" * 64, "b" * 64, "c" * 64


def observed(
    present: tuple[str, ...] | None, *, reachable: bool = True
) -> ObservedProbeState:
    return ObservedProbeState(
        nats_username="mpp-example-01",
        observed_at=datetime.now(UTC),
        reachable=reachable,
        service=ServiceState.ACTIVE,
        trusted_cas=present,
    )


# --- Uploads -----------------------------------------------------------------


def test_a_chain_file_with_comments_yields_every_ca_once() -> None:
    root, _ = make_certificate("Example Root")
    issuing, _ = make_certificate("Example Issuing CA")
    content = b"# our PKI\n" + as_pem(root) + b"\nBag Attributes\n" + as_pem(issuing)

    entries = parse_upload(content + as_pem(root))

    assert [entry.sha256 for entry in entries] == [sha256_of(root), sha256_of(issuing)]
    assert entries[0].subject == "CN=Example Root"
    assert "our PKI" not in "".join(entry.pem for entry in entries)


def test_a_der_file_is_accepted_and_kept_as_pem() -> None:
    root, _ = make_certificate()
    entry = parse_upload(root.public_bytes(serialization.Encoding.DER))[0]
    assert entry.pem.encode() == as_pem(root)


def test_a_private_key_is_refused_and_not_repeated() -> None:
    root, key = make_certificate()
    with pytest.raises(TrustedCaPrivateKeyError) as refusal:
        parse_upload(as_pem(root) + key.encode())
    assert key.splitlines()[1] not in str(refusal.value.to_payload())


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"", TrustedCaInvalidFileError),
        (b"not a certificate", TrustedCaInvalidFileError),
        (
            b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
            TrustedCaInvalidFileError,
        ),
        (
            as_pem(make_certificate()[0])
            + b"-----BEGIN X509 CRL-----\nAAAA\n-----END X509 CRL-----\n",
            TrustedCaInvalidFileError,
        ),
        (as_pem(make_certificate()[0])[:-40], TrustedCaInvalidFileError),
        (b"x" * (trusted_cas.MAXIMUM_UPLOAD_BYTES + 1), TrustedCaInvalidFileError),
        (
            as_pem(make_certificate()[0])
            + as_pem(make_certificate("server.example.test", authority=False)[0]),
            TrustedCaNotAuthorityError,
        ),
        (
            as_pem(make_certificate("CA:TRUE", constraints=False)[0]),
            TrustedCaNotAuthorityError,
        ),
        (
            as_pem(make_certificate(expires_in=timedelta(days=-1))[0]),
            TrustedCaExpiredError,
        ),
    ],
)
def test_anything_but_valid_cas_is_refused(
    content: bytes, error: type[AppError]
) -> None:
    with pytest.raises(error):
        parse_upload(content)


# --- Store -------------------------------------------------------------------


def test_the_store_adds_once_and_forgets(settings: Settings) -> None:
    store = TrustedCaStore(settings)
    assert store.entries() == []

    entries = parse_upload(as_pem(make_certificate()[0]))
    assert store.add(entries) == entries
    assert store.add(entries) == []
    path = settings.trusted_ca_dir / f"{entries[0].sha256}.pem"
    assert path.stat().st_mode & 0o777 == 0o600
    assert store.get(entries[0].sha256) == entries[0]

    store.remove(entries[0].sha256)
    with pytest.raises(NotFoundError):
        store.get(entries[0].sha256)


def test_the_store_is_limited(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trusted_cas, "MAXIMUM_TRUSTED_CAS", 1)
    store = TrustedCaStore(settings)
    store.add(parse_upload(as_pem(make_certificate("One")[0])))
    with pytest.raises(TrustedCaLimitError):
        store.add(parse_upload(as_pem(make_certificate("Two")[0])))
    assert len(store.entries()) == 1


@pytest.mark.parametrize("value", ["../certs/ca", "", "A" * 64, f"{A}\n"])
def test_only_a_fingerprint_becomes_a_path(settings: Settings, value: str) -> None:
    with pytest.raises(NotFoundError):
        TrustedCaStore(settings).remove(value)


def test_a_misnamed_file_is_left_out(settings: Settings) -> None:
    settings.trusted_ca_dir.mkdir(parents=True, exist_ok=True)
    (settings.trusted_ca_dir / f"{A}.pem").write_bytes(as_pem(make_certificate()[0]))
    assert TrustedCaStore(settings).entries() == []


def test_the_payload_does_not_depend_on_the_order() -> None:
    first = parse_upload(as_pem(make_certificate("One")[0]))[0]
    second = parse_upload(as_pem(make_certificate("Two")[0]))[0]
    payload = render_payload([first, second])
    assert payload == render_payload([second, first])
    assert payload.startswith("PRTG-NATS-TRUSTED-CAS-V1\ncount=2\n-----BEGIN")
    assert render_payload([]) == "PRTG-NATS-TRUSTED-CAS-V1\ncount=0\n"


# --- Assignment against observation ------------------------------------------


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("", None),
        ("trusted_cas=none\n", ()),
        (f"trusted_cas={A},{B}\n", (A, B)),
        ("trusted_cas=../x,zz\n", ()),
    ],
)
def test_probe_info_tells_none_from_not_reported(
    field: str, expected: tuple[str, ...] | None
) -> None:
    response = parse_response(
        f"OK probe-info\n{field}", expected=HelperCommand.PROBE_INFO
    )
    state = parse_probe_info("mpp-example-01", response, datetime.now(UTC))
    assert state.trusted_cas == expected
    restored = ObservedProbeState.from_document(
        nats_username=state.nats_username,
        observed_at=state.observed_at,
        reachable=True,
        document=state.to_document(),
    )
    assert restored.trusted_cas == expected


def test_missing_and_surplus_cas_become_one_deviation_with_one_action() -> None:
    deviations = find_deviations(
        DesiredProbeState(ca_required=False),
        observed((B, C)),
        catalogue_versions={},
        trusted_cas=TrustedCaAssignment(wanted=(A, B)),
    )
    assert [entry.kind for entry in deviations] == [DeviationKind.TRUSTED_CAS_DIFFER]
    assert [(value.expected, value.actual) for value in deviations[0].values] == [
        (A, None),
        (None, C),
    ]
    plan = build_plan("mpp-example-01", deviations)
    assert [action.kind for action in plan.actions] == ["trusted_cas"]


@pytest.mark.parametrize(
    ("assignment", "present"),
    [
        (TrustedCaAssignment(), None),
        (TrustedCaAssignment(wanted=(A,)), (A,)),
        # An expired one is neither missing nor one too many.
        (TrustedCaAssignment(expired=(A,)), ()),
        (TrustedCaAssignment(expired=(A,)), (A,)),
    ],
)
def test_no_deviation_where_nothing_can_be_done(
    assignment: TrustedCaAssignment, present: tuple[str, ...] | None
) -> None:
    assert not find_deviations(
        DesiredProbeState(ca_required=False),
        observed(present),
        catalogue_versions={},
        trusted_cas=assignment,
    )


def test_an_old_helper_is_missing_what_it_cannot_hold() -> None:
    assignment = TrustedCaAssignment(wanted=(A,))
    assert assignment.missing_on(observed(None)) == (A,)
    rows = probe_trusted_cas(assignment, {}, observed(None))
    assert [row.state for row in rows] == [TrustedCaState.MISSING]


def test_the_probe_page_names_every_state() -> None:
    assignment = TrustedCaAssignment(wanted=(A, B), expired=(C,))
    states = {
        row.sha256: row.state
        for row in probe_trusted_cas(assignment, {}, observed((A, "d" * 64)))
    }
    assert states == {
        A: TrustedCaState.INSTALLED,
        B: TrustedCaState.MISSING,
        C: TrustedCaState.EXPIRED,
        "d" * 64: TrustedCaState.UNEXPECTED,
    }
    for silent in (None, observed(None, reachable=False)):
        rows = probe_trusted_cas(TrustedCaAssignment(wanted=(A,)), {}, silent)
        assert [row.state for row in rows] == [TrustedCaState.UNKNOWN]
