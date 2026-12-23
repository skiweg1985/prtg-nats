"""The error model of the API.

The rule this module exists to enforce: **the backend never returns translated
prose.** An error carries a stable ``code``, a ``message_key`` and structured
``params``; the browser turns that into a sentence in the operator's language.
``details`` stays untranslated on purpose - it is the technical output an
administrator needs verbatim.

Anything user-visible that is not a translation key belongs in ``details``.
"""

from __future__ import annotations

from typing import Any, Self

from fastapi import Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.logging import get_correlation_id
from app.core.redaction import redact

# Namespace of every translation key this module emits. The frontend has a
# matching file per namespace, and a test asserts both sides agree.
ERROR_KEY_PREFIX = "errors"


class AppError(Exception):
    """Base class for every failure the API reports deliberately.

    Subclasses set ``code`` and ``http_status``; the translation key is derived
    from the code so the two cannot drift apart.
    """

    code: str = "internal.unexpected"
    http_status: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    retryable: bool = False

    def __init__(
        self,
        *,
        params: dict[str, Any] | None = None,
        details: str | None = None,
        fields: list[str] | None = None,
        retryable: bool | None = None,
    ) -> None:
        self.params = redact(params or {})
        self.details = details
        self.fields = fields or []
        if retryable is not None:
            self.retryable = retryable
        super().__init__(self.code)

    @property
    def message_key(self) -> str:
        return f"{ERROR_KEY_PREFIX}.{self.code}"

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message_key": self.message_key,
                "params": self.params,
                "fields": self.fields,
                "details": self.details,
                "correlation_id": get_correlation_id(),
                "retryable": self.retryable,
            }
        }

    def to_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=self.http_status,
            content=jsonable_encoder(self.to_payload()),
        )


def technical_details(exc: BaseException) -> str:
    """The technical line for a failure, from any exception.

    ``AppError`` carries its stable code as the exception message and the
    untranslated output in ``details``. ``str()`` on one therefore yields
    "probe.request_rejected" - the code the job already stores twice - while
    the message the probe actually refused with is dropped, which leaves the
    job log showing a code where the reason should be. Everything else has
    nothing but its own text.
    """
    if isinstance(exc, AppError):
        return exc.details or f"{type(exc).__name__}: {exc.code}"
    return f"{type(exc).__name__}: {exc}"


# --- Client errors ----------------------------------------------------------


class NotFoundError(AppError):
    code = "common.not_found"
    http_status = status.HTTP_404_NOT_FOUND

    @classmethod
    def of(cls, resource: str, identifier: str) -> Self:
        return cls(params={"resource": resource, "id": identifier})


class ValidationFailedError(AppError):
    code = "common.validation_failed"
    # 422 by its current Starlette name; the older constant is deprecated.
    http_status = 422


class RestoreTooLargeError(AppError):
    code = "restore.too_large"
    http_status = 413


class RestoreInvalidError(ValidationFailedError):
    code = "restore.invalid_archive"


class RestoreChecksumError(ValidationFailedError):
    code = "restore.checksum_mismatch"


class RestoreJetStreamError(ValidationFailedError):
    code = "restore.jetstream"


class RestoreUnsupportedError(ValidationFailedError):
    code = "restore.unsupported_version"


class RestoreFailedError(AppError):
    code = "restore.failed"


class ConflictError(AppError):
    code = "common.conflict"
    http_status = status.HTTP_409_CONFLICT


class TrustedCaInvalidFileError(ValidationFailedError):
    """The uploaded file is not a certificate, or not only certificates."""

    code = "trusted_ca.invalid_file"


class TrustedCaPrivateKeyError(ValidationFailedError):
    """The uploaded file carries a private key.

    Refused as a whole and named as what it is: whoever sent it should know
    that the key left the place it belongs to.
    """

    code = "trusted_ca.private_key"


class TrustedCaNotAuthorityError(ValidationFailedError):
    code = "trusted_ca.not_an_authority"


class TrustedCaExpiredError(ValidationFailedError):
    code = "trusted_ca.expired"


class TrustedCaLimitError(ConflictError):
    code = "trusted_ca.limit_reached"


class TrustedCaInUseError(ConflictError):
    """Probes are still meant to hold this certificate."""

    code = "trusted_ca.in_use"


class AuthenticationRequiredError(AppError):
    code = "auth.authentication_required"
    http_status = status.HTTP_401_UNAUTHORIZED


class InvalidCredentialsError(AppError):
    code = "auth.invalid_credentials"
    http_status = status.HTTP_401_UNAUTHORIZED


class AccountLockedError(AppError):
    code = "auth.account_locked"
    http_status = status.HTTP_429_TOO_MANY_REQUESTS
    retryable = True


class PermissionDeniedError(AppError):
    code = "auth.permission_denied"
    http_status = status.HTTP_403_FORBIDDEN

    @classmethod
    def of(cls, permission: str) -> Self:
        return cls(params={"permission": permission})


class SetupCodeInvalidError(AppError):
    """The first administrator needs the code printed on the host."""

    code = "auth.setup_code_invalid"
    http_status = status.HTTP_403_FORBIDDEN


class PasswordChangeRequiredError(AppError):
    """The session belongs to an account that still owes a password change."""

    code = "auth.password_change_required"
    http_status = status.HTTP_403_FORBIDDEN


class SetupRequiredError(AppError):
    """No administrator exists yet; the first-run wizard has to run."""

    code = "auth.setup_required"
    http_status = status.HTTP_409_CONFLICT


class ProbeNotEnrolledError(AppError):
    """A return channel request from an identity the inventory does not hold.

    The certificate may well be valid: a retired probe keeps its certificate
    until it expires, and the inventory is what decides who may report.
    """

    code = "auth.probe_not_enrolled"
    http_status = status.HTTP_403_FORBIDDEN


# --- Infrastructure errors --------------------------------------------------


class ProbeUnreachableError(AppError):
    code = "probe.unreachable"
    http_status = status.HTTP_502_BAD_GATEWAY
    retryable = True

    @classmethod
    def of(cls, probe: str, *, details: str | None = None) -> Self:
        return cls(params={"probe": probe}, details=details)


class ProbeCommandInterruptedError(AppError):
    """The helper may have applied the change before its answer was lost."""

    code = "probe.command_interrupted"
    http_status = status.HTTP_502_BAD_GATEWAY


class ProbeProtocolError(AppError):
    """The probe answered, but not the way its helper protocol prescribes."""

    code = "probe.protocol_error"
    http_status = status.HTTP_502_BAD_GATEWAY


class ProbeRejectedError(AppError):
    """The probe helper refused the request with its own message."""

    code = "probe.request_rejected"
    http_status = status.HTTP_502_BAD_GATEWAY


class SensorRecoveryConflictError(ConflictError):
    code = "probe.recovery_conflict"


class SensorRecoveryRemovedError(ConflictError):
    code = "probe.recovery_removed"


class SensorRecoveryUnknownError(AppError):
    code = "probe.recovery_unknown"
    http_status = status.HTTP_502_BAD_GATEWAY
    retryable = True


class ProbeHelperOutdatedError(AppError):
    """The probe carries a helper that predates the request it was asked.

    Separated from the general refusal because the cause and the way out are
    entirely different: nothing about the request was wrong, and the fix is to
    renew the helper rather than to correct anything.
    """

    code = "probe.helper_outdated"
    http_status = status.HTTP_502_BAD_GATEWAY


class ProbePackageMissingError(AppError):
    """The probe carries no MPP package, so there is nothing to configure.

    Separated from the general refusal because the probe refuses nothing: it
    has no prtg.mpprobe.service, so every configuration transaction dies in
    the activate step with a message about a missing systemd unit - true, and
    no help at all to whoever has to fix it. Enrolment never installs the
    package; only the bootstrap script does.
    """

    code = "probe.package_missing"
    http_status = status.HTTP_409_CONFLICT


class ProbePackageOperationsPendingError(AppError):
    """An interrupted system update on the probe blocks every install.

    Separated from the general refusal because the way out is known and the
    platform can take it: the upgrade can finish the pending operations first,
    once the operator agrees that it touches more than the probe package.
    """

    code = "probe.package_operations_pending"
    http_status = status.HTTP_409_CONFLICT


class OverlayDisabledError(ConflictError):
    """A probe was to be moved onto a tunnel that has no hub at the other end.

    Separated from the general conflict because the way out is a different
    page: nothing about the probe is wrong, the overlay itself is off. "off"
    is never refused, so a probe can always be taken off it.
    """

    code = "overlay.disabled"


class DockerUnavailableError(AppError):
    """The Docker socket is not mounted, so server lifecycle actions are off."""

    code = "docker.unavailable"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE


class RuntimeStateError(AppError):
    """runtime/ is missing or incomplete - the stack was never set up here."""

    code = "runtime.incomplete"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE


class EnrollmentTokenInvalidError(AppError):
    """One answer for unknown, expired, revoked and already used.

    Deliberately undifferentiated: the caller is unauthenticated, and a
    distinct "expired" would confirm that the token existed. There is nothing
    an honest host does with the difference that it cannot do with a retry.
    """

    code = "enrollment.token_invalid"
    http_status = status.HTTP_404_NOT_FOUND


class ProbeNatsUnconfirmedError(AppError):
    code = "probe.nats_unconfirmed"
    http_status = status.HTTP_504_GATEWAY_TIMEOUT
    retryable = True


class IperfAccessUnverifiedError(ConflictError):
    code = "iperf.access_unverified"


class NatsRegistryConflictError(ConflictError):
    """Rebuilding the server configuration could discard a working login."""

    code = "nats.registry_conflict"


class NatsReloadRefusedError(AppError):
    """NATS took the signal and kept its old configuration.

    Not reloadable means not reloadable: a changed server name, port or TLS
    setting needs a restart. Raised rather than logged because the caller
    just wrote an account nobody can use yet.
    """

    code = "nats.reload_refused"
    http_status = status.HTTP_409_CONFLICT


class HostAlreadyEnrolledError(AppError):
    """Another probe already claims this address.

    The management access on a host belongs to the host, not to an inventory
    entry. A second entry for the same address shares it, and retiring either
    one revokes it for both - leaving a probe that is connected to NATS and
    unreachable at the same time.
    """

    code = "probe.host_already_enrolled"
    http_status = status.HTTP_409_CONFLICT


class HostKeyMismatchError(AppError):
    """A pinned host presented a different key than the one on record.

    Never resolved by overwriting. Either the host was rebuilt - then the old
    entry is removed deliberately - or something is answering in its place.
    """

    code = "probe.host_key_mismatch"
    http_status = status.HTTP_409_CONFLICT


class StackUpdateUnavailableError(AppError):
    """This installation cannot update itself, and the reason is structural.

    No Docker socket, no Compose labels to find the checkout by, or no updater
    image yet. None of these is fixed by trying again, so the interface hides
    the action and shows what is missing instead.
    """

    code = "stack.update_unavailable"
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE


class StackUpdateBlockedError(AppError):
    """The installation could update itself, but not right now.

    A modified checkout, another job still running, a branch that has diverged.
    Each of these is a thing an operator can resolve, which is why they are
    refused up front rather than discovered halfway through a rollout.
    """

    code = "stack.update_blocked"
    http_status = status.HTTP_409_CONFLICT


async def app_error_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - handler is registered for it
    return exc.to_response()


async def validation_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Translate FastAPI's own validation errors into our envelope."""
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    fields = [
        ".".join(str(part) for part in error["loc"] if part != "body")
        for error in exc.errors()
    ]
    error = ValidationFailedError(
        fields=[field for field in fields if field],
        details="; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        ),
    )
    return error.to_response()


async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Last resort: never leak a traceback, always leave a correlation id."""
    return AppError(details=type(exc).__name__).to_response()


class ProbeMigrationCoreMissingError(AppError):
    """A probe cannot move to 4.x without knowing where the PRTG core is."""

    code = "probe.migration_core_missing"
    http_status = status.HTTP_409_CONFLICT


class ProbeTunnelCoreMissingError(AppError):
    """The core URL alone cannot tell the hub which IPv4 address to route."""

    code = "probe.tunnel_core_missing"
    http_status = status.HTTP_409_CONFLICT


class ProbeRunsMpp3Error(AppError):
    """A host already running a 3.x probe was invited with 4.x.

    Provisioning it afresh would give PRTG a second probe and orphan the first
    with its sensors and history. The move to 4.x keeps the probe id.
    """

    code = "probe.runs_mpp3"
    http_status = status.HTTP_409_CONFLICT


class ProbeMpp3ConfigLeftError(AppError):
    """A 3.x configuration is left on a host that was invited with 4.x.

    4.x is installed but not configured, or no package is there at all, and
    the 3.x configuration still holds a probe id PRTG may list. A fresh
    identity would orphan that probe; the move finishes it with the id.
    """

    code = "probe.mpp3_config_left"
    http_status = status.HTTP_409_CONFLICT


class PrtgNotConfiguredError(AppError):
    """No PRTG core URL or no API token is stored."""

    code = "prtg.not_configured"
    http_status = status.HTTP_409_CONFLICT


class PrtgUnreachableError(AppError):
    """The core did not answer, failed TLS, or answered with something odd."""

    code = "prtg.unreachable"
    http_status = status.HTTP_502_BAD_GATEWAY
    retryable = True


class PrtgRejectedError(AppError):
    """The core answered and refused the API token."""

    code = "prtg.rejected"
    http_status = status.HTTP_502_BAD_GATEWAY


class PrtgObjectNotFoundError(ValidationFailedError):
    """PRTG has no probe with the object id somebody entered."""

    code = "prtg.object_not_found"


class PrtgObjectIdTakenError(ConflictError):
    """The PRTG object is already linked to another probe here.

    One PRTG object is one probe; two links to it would show both probes
    under one name and hide that one of them is not in PRTG at all.
    """

    code = "prtg.object_id_taken"
