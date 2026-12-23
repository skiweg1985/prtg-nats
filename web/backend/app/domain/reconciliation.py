"""Compare what should be true with what is.

Pure functions over the two state documents. No SSH, no database, no clock -
which is why this is the part of the platform that can be tested exhaustively
and the part that decides what "fix deviations" actually does.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.domain.enums import (
    CaState,
    DeviationKind,
    DeviationSeverity,
    SensorInstallationStatus,
    ServiceState,
)
from app.domain.models import (
    DesiredProbeState,
    Deviation,
    DeviationValue,
    InstalledSensor,
    ObservedProbeState,
    TrustedCaAssignment,
)


@dataclass(frozen=True, slots=True)
class ToolExpectation:
    """The executable contract for one sensor on one reported platform.

    Managed tools are exact-version, exact-digest release artifacts. System
    tools use ``version`` as a minimum and deliberately have no expected
    digest because their bytes belong to the operating system.
    """

    name: str
    version: str
    platform: str
    source: str | None
    path: str | None
    sha256: str | None
    supported: bool


@dataclass(frozen=True, slots=True)
class SensorComparison:
    """The per-sensor row of a probe's sensor tab."""

    name: str
    status: SensorInstallationStatus
    desired_version: str | None
    installed_version: str | None
    installed_sha256: str | None
    expected_sha256: str | None
    interfaces: tuple[str, ...] = ()
    helper_state: str | None = None
    installed_helper_sha256: str | None = None
    expected_helper_sha256: str | None = None
    tool_name: str | None = None
    installed_tool_version: str | None = None
    expected_tool_version: str | None = None
    tool_platform: str | None = None
    installed_tool_sha256: str | None = None
    expected_tool_sha256: str | None = None
    tool_supported: bool | None = None
    tool_source: str | None = None
    tool_path: str | None = None
    tool_compatible: bool | None = None
    installed_tool_name: str | None = None
    installed_tool_platform: str | None = None
    expected_tool_platform: str | None = None
    expected_tool_source: str | None = None
    expected_tool_path: str | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationPlan:
    """What "fix deviations" would do, before it does it.

    Produced by a dry run and shown as a preview. The same structure drives the
    job afterwards, so the preview cannot describe a different set of actions
    than the one that runs.
    """

    probe_username: str
    deviations: tuple[Deviation, ...]
    actions: tuple[PlannedAction, ...]

    @property
    def is_empty(self) -> bool:
        return not self.actions

    @property
    def restarts_service(self) -> bool:
        return any(action.restarts_service for action in self.actions)


@dataclass(frozen=True, slots=True)
class PlannedAction:
    kind: str  # "deploy_sensor" | "remove_sensor" | "install_ca" | ...
    target: str
    description_key: str
    params: dict[str, str]
    restarts_service: bool = False
    # Named so the preview can warn before an operator commits to it.
    risk_key: str | None = None


def compare_sensors(
    desired: DesiredProbeState,
    observed: ObservedProbeState,
    *,
    catalogue_versions: dict[str, str],
    catalogue_checksums: dict[str, str] | None = None,
    catalogue_helper_checksums: dict[str, str] | None = None,
    catalogue_tools: dict[str, ToolExpectation] | None = None,
) -> list[SensorComparison]:
    """Line up wanted sensors against installed ones.

    A desired sensor without an explicit version tracks the catalogue, which is
    what an operator means by "keep it current". Pinning a version is the
    exception and stays honoured.
    """
    checksums = catalogue_checksums or {}
    helper_checksums = catalogue_helper_checksums or {}
    tools = catalogue_tools or {}
    comparisons: list[SensorComparison] = []
    seen: set[str] = set()

    for wanted in desired.sensors:
        seen.add(wanted.name)
        target_version = wanted.version or catalogue_versions.get(wanted.name)
        installed = observed.sensor(wanted.name)
        expected_tool = tools.get(wanted.name)
        comparisons.append(
            SensorComparison(
                name=wanted.name,
                status=_sensor_status(
                    installed,
                    target_version,
                    checksums.get(wanted.name),
                    helper_checksums.get(wanted.name),
                    expected_tool,
                ),
                desired_version=target_version,
                installed_version=installed.version if installed else None,
                installed_sha256=installed.sha256 if installed else None,
                expected_sha256=checksums.get(wanted.name),
                interfaces=installed.interfaces if installed else (),
                helper_state=installed.helper_state if installed else None,
                installed_helper_sha256=(
                    installed.helper_sha256 if installed else None
                ),
                expected_helper_sha256=helper_checksums.get(wanted.name),
                tool_name=(
                    expected_tool.name
                    if expected_tool
                    else (installed.tool_name if installed else None)
                ),
                installed_tool_version=(installed.tool_version if installed else None),
                expected_tool_version=(
                    expected_tool.version if expected_tool else None
                ),
                tool_platform=(
                    installed.tool_platform
                    if installed and installed.tool_platform
                    else (expected_tool.platform if expected_tool else None)
                ),
                installed_tool_sha256=(installed.tool_sha256 if installed else None),
                expected_tool_sha256=(expected_tool.sha256 if expected_tool else None),
                tool_supported=(expected_tool.supported if expected_tool else None),
                tool_source=(installed.tool_source if installed else None),
                tool_path=(installed.tool_path if installed else None),
                tool_compatible=(installed.tool_compatible if installed else None),
                installed_tool_name=(installed.tool_name if installed else None),
                installed_tool_platform=(
                    installed.tool_platform if installed else None
                ),
                expected_tool_platform=(
                    expected_tool.platform if expected_tool else None
                ),
                expected_tool_source=(expected_tool.source if expected_tool else None),
                expected_tool_path=(expected_tool.path if expected_tool else None),
            )
        )

    # Anything on the probe that nobody asked for. Reported, never removed
    # automatically: it may well be there on purpose.
    for installed in observed.sensors:
        if installed.name in seen:
            continue
        comparisons.append(
            SensorComparison(
                name=installed.name,
                status=SensorInstallationStatus.UNMANAGED,
                desired_version=None,
                installed_version=installed.version,
                installed_sha256=installed.sha256,
                expected_sha256=checksums.get(installed.name),
                interfaces=installed.interfaces,
                helper_state=installed.helper_state,
                installed_helper_sha256=installed.helper_sha256,
                tool_name=installed.tool_name,
                installed_tool_version=installed.tool_version,
                expected_tool_version=(
                    tools[installed.name].version if installed.name in tools else None
                ),
                tool_platform=installed.tool_platform,
                installed_tool_sha256=installed.tool_sha256,
                expected_tool_sha256=(
                    tools[installed.name].sha256 if installed.name in tools else None
                ),
                tool_supported=(
                    tools[installed.name].supported if installed.name in tools else None
                ),
                tool_source=installed.tool_source,
                tool_path=installed.tool_path,
                tool_compatible=installed.tool_compatible,
                installed_tool_name=installed.tool_name,
                installed_tool_platform=installed.tool_platform,
                expected_tool_platform=(
                    tools[installed.name].platform if installed.name in tools else None
                ),
                expected_tool_source=(
                    tools[installed.name].source if installed.name in tools else None
                ),
                expected_tool_path=(
                    tools[installed.name].path if installed.name in tools else None
                ),
            )
        )

    return sorted(comparisons, key=lambda entry: entry.name)


def _sensor_status(
    installed: InstalledSensor | None,
    target_version: str | None,
    expected_sha256: str | None,
    expected_helper_sha256: str | None = None,
    expected_tool: ToolExpectation | None = None,
) -> SensorInstallationStatus:
    if installed is None:
        return SensorInstallationStatus.ABSENT
    if target_version and installed.version != target_version:
        return SensorInstallationStatus.OUTDATED
    # Same version, different bytes: someone edited the script on the probe, or
    # a deployment stopped halfway. Both need the same remedy and neither is
    # "current".
    if expected_sha256 and installed.sha256 and installed.sha256 != expected_sha256:
        return SensorInstallationStatus.DRIFTED
    # The privileged helper counts the same way. It is the half that runs as
    # root, so a copy nobody can account for matters more there than in the
    # script - and until it was reported, an edited helper read as current.
    #
    # Both sides must name a digest. A helper below version 6 reports none,
    # and treating silence as a difference would mark every probe that has
    # not been updated yet.
    if (
        expected_helper_sha256
        and installed.helper_sha256
        and installed.helper_sha256 != expected_helper_sha256
    ):
        return SensorInstallationStatus.DRIFTED
    if expected_tool:
        if not expected_tool.supported:
            return SensorInstallationStatus.DRIFTED
        if installed.tool_name != expected_tool.name:
            return SensorInstallationStatus.DRIFTED
        if installed.tool_platform != expected_tool.platform:
            return SensorInstallationStatus.DRIFTED
        if installed.tool_source != expected_tool.source:
            return SensorInstallationStatus.DRIFTED
        if installed.tool_path != expected_tool.path:
            return SensorInstallationStatus.DRIFTED
        if expected_tool.source == "system":
            if not _version_at_least(installed.tool_version, expected_tool.version):
                return SensorInstallationStatus.OUTDATED
        elif installed.tool_version != expected_tool.version:
            return SensorInstallationStatus.OUTDATED
        if installed.tool_compatible is not True:
            return SensorInstallationStatus.DRIFTED
        if (
            expected_tool.source == "managed"
            and installed.tool_sha256 != expected_tool.sha256
        ):
            return SensorInstallationStatus.DRIFTED
    return SensorInstallationStatus.CURRENT


def _version_at_least(actual: str | None, minimum: str) -> bool:
    """Compare numeric dotted versions without treating 3.9 as newer than 3.18."""
    if actual is None:
        return False
    try:
        actual_parts = tuple(int(part) for part in actual.split("."))
        minimum_parts = tuple(int(part) for part in minimum.split("."))
    except ValueError:
        return False
    width = max(len(actual_parts), len(minimum_parts))
    return actual_parts + (0,) * (width - len(actual_parts)) >= minimum_parts + (0,) * (
        width - len(minimum_parts)
    )


def needs_attention(deviation: Deviation) -> bool:
    """Whether a deviation is something to act on, or something to know about.

    The difference is whether anything the platform can do would resolve it.
    An unrequested sensor and a name that does not match are findings with no
    remedy the platform is entitled to choose - only an operator can decide
    whether to adopt them or remove them, and until they do, both states are
    legitimate. Counting those as problems produces a warning that cannot be
    cleared, and a warning that cannot be cleared is one everybody learns to
    ignore, which costs the ones that matter.
    """
    return deviation.severity is not DeviationSeverity.INFO


def find_deviations(
    desired: DesiredProbeState,
    observed: ObservedProbeState,
    *,
    catalogue_versions: dict[str, str],
    catalogue_checksums: dict[str, str] | None = None,
    catalogue_helper_checksums: dict[str, str] | None = None,
    catalogue_tools: dict[str, ToolExpectation] | None = None,
    catalogue_needs_interface: set[str] | None = None,
    expected_ca_sha256: str | None = None,
    missing_variants: tuple[tuple[str, str], ...] = (),
    missing_endpoints: tuple[str, ...] = (),
    trusted_cas: TrustedCaAssignment | None = None,
) -> list[Deviation]:
    """Everything that differs, ordered by how much it hurts.

    ``missing_variants`` holds the ``(sensor, variant)`` pairs and
    ``missing_endpoints`` the endpoint names assigned to this probe that no
    longer exist on the server - the caller reads both from the runtime, which
    keeps this function free of the filesystem.
    """
    deviations: list[Deviation] = []

    if not observed.reachable:
        # Nothing else can be judged; saying "sensor missing" about a probe we
        # cannot reach would be a guess dressed as a finding.
        return deviations

    if observed.service is not ServiceState.ACTIVE:
        deviations.append(
            Deviation(
                kind=DeviationKind.SERVICE_INACTIVE,
                severity=DeviationSeverity.CRITICAL,
                object_type="probe",
                object_ref=observed.nats_username,
                expected=ServiceState.ACTIVE.value,
                actual=observed.service.value,
                remediation="probe.restart_service",
                values=(
                    DeviationValue(
                        "service", ServiceState.ACTIVE.value, observed.service.value
                    ),
                ),
            )
        )

    if desired.ca_required:
        ca_state = observed.ca_state(expected_ca_sha256)
        if ca_state is CaState.MISSING:
            deviations.append(
                Deviation(
                    kind=DeviationKind.CA_MISSING,
                    severity=DeviationSeverity.CRITICAL,
                    object_type="probe",
                    object_ref=observed.nats_username,
                    expected=expected_ca_sha256,
                    remediation="probe.install_ca",
                    values=(
                        (DeviationValue("ca_sha256", expected_ca_sha256, None),)
                        if expected_ca_sha256
                        else ()
                    ),
                )
            )
        elif ca_state is CaState.MISMATCHED:
            deviations.append(
                Deviation(
                    kind=DeviationKind.CA_MISMATCHED,
                    severity=DeviationSeverity.CRITICAL,
                    object_type="probe",
                    object_ref=observed.nats_username,
                    expected=expected_ca_sha256,
                    actual=observed.ca_sha256,
                    remediation="probe.install_ca",
                    values=(
                        DeviationValue(
                            "ca_sha256", expected_ca_sha256, observed.ca_sha256
                        ),
                    ),
                )
            )

    if trusted_cas is not None:
        values = tuple(
            DeviationValue("trusted_ca", sha256, None)
            for sha256 in trusted_cas.missing_on(observed)
        ) + tuple(
            DeviationValue("trusted_ca", None, sha256)
            for sha256 in trusted_cas.unexpected_on(observed)
        )
        if values:
            deviations.append(
                Deviation(
                    kind=DeviationKind.TRUSTED_CAS_DIFFER,
                    severity=DeviationSeverity.WARNING,
                    object_type="probe",
                    object_ref=observed.nats_username,
                    expected=values[0].expected,
                    actual=values[0].actual,
                    remediation="probe.trusted_cas",
                    values=values,
                )
            )

    if (
        desired.probe_name
        and observed.probe_name
        and desired.probe_name != observed.probe_name
    ):
        deviations.append(
            Deviation(
                kind=DeviationKind.PROBE_NAME_MISMATCH,
                severity=DeviationSeverity.INFO,
                object_type="probe",
                object_ref=observed.nats_username,
                expected=desired.probe_name,
                actual=observed.probe_name,
                remediation="probe.configure",
                values=(
                    DeviationValue(
                        "probe_name", desired.probe_name, observed.probe_name
                    ),
                ),
            )
        )

    for comparison in compare_sensors(
        desired,
        observed,
        catalogue_versions=catalogue_versions,
        catalogue_checksums=catalogue_checksums,
        catalogue_helper_checksums=catalogue_helper_checksums,
        catalogue_tools=catalogue_tools,
    ):
        deviation = _sensor_deviation(observed.nats_username, comparison)
        if deviation is not None:
            deviations.append(deviation)

    # The quiet failures: everything above is about files, these are about
    # whether an installed sensor can measure at all. Neither produces a
    # planned action - reserving an interface is a decision about a specific
    # interface, and an inactive helper socket wants a look, not a redeploy
    # fired blind.
    for sensor in observed.sensors:
        if (
            catalogue_needs_interface
            and sensor.name in catalogue_needs_interface
            and not sensor.interfaces
        ):
            deviations.append(
                Deviation(
                    kind=DeviationKind.INTERFACE_MISSING,
                    severity=DeviationSeverity.WARNING,
                    object_type="sensor",
                    object_ref=sensor.name,
                    remediation="sensor.reserve_interface",
                    params={
                        "probe": observed.nats_username,
                        "sensor": sensor.name,
                    },
                )
            )
        if sensor.helper_state == "inactive":
            deviations.append(
                Deviation(
                    kind=DeviationKind.HELPER_INACTIVE,
                    severity=DeviationSeverity.WARNING,
                    object_type="sensor",
                    object_ref=sensor.name,
                    expected="listening",
                    actual=sensor.helper_state,
                    remediation="sensor.deploy",
                    params={
                        "probe": observed.nats_username,
                        "sensor": sensor.name,
                    },
                    values=(
                        DeviationValue(
                            "helper_state", "listening", sensor.helper_state
                        ),
                    ),
                )
            )

    # An assignment that outlived what it points at. A rollout skips it with a
    # warning in the job log, which nobody reads once the job is green - so it
    # is named here, with what is missing. Info rather than warning: the
    # platform cannot choose between re-creating the variant and dropping the
    # assignment, and a warning nobody can clear teaches people to ignore one.
    for sensor_name, variant in missing_variants:
        deviations.append(
            Deviation(
                kind=DeviationKind.PROFILE_MISSING,
                severity=DeviationSeverity.INFO,
                object_type="variant",
                object_ref=f"{sensor_name}/{variant}",
                params={
                    "probe": observed.nats_username,
                    "sensor": sensor_name,
                    "variant": variant,
                },
            )
        )
    for endpoint in missing_endpoints:
        deviations.append(
            Deviation(
                kind=DeviationKind.PROFILE_MISSING,
                severity=DeviationSeverity.INFO,
                object_type="iperf_endpoint",
                object_ref=endpoint,
                params={"probe": observed.nats_username, "endpoint": endpoint},
            )
        )

    order = {
        DeviationSeverity.CRITICAL: 0,
        DeviationSeverity.WARNING: 1,
        DeviationSeverity.INFO: 2,
    }
    return sorted(deviations, key=lambda entry: order[entry.severity])


def _sensor_deviation(probe: str, comparison: SensorComparison) -> Deviation | None:
    # The version the sensor is meant to have travels in the params as well:
    # the plan names it, and for a drifted sensor the first pair of values is
    # a digest, not a version.
    params = {
        "probe": probe,
        "sensor": comparison.name,
        "version": comparison.desired_version or "",
    }
    if comparison.tool_name:
        params["tool"] = comparison.tool_name
    match comparison.status:
        case SensorInstallationStatus.ABSENT:
            values: list[DeviationValue] = []
            if comparison.desired_version:
                values.append(
                    DeviationValue("sensor_version", comparison.desired_version, None)
                )
            return _with_values(
                Deviation(
                    kind=DeviationKind.SENSOR_MISSING,
                    severity=DeviationSeverity.WARNING,
                    object_type="sensor",
                    object_ref=comparison.name,
                    remediation="sensor.deploy",
                    params=params,
                ),
                values,
            )
        case SensorInstallationStatus.OUTDATED:
            values = []
            if comparison.installed_version != comparison.desired_version:
                # The sensor's own version decided it, and the tool was never
                # compared: a script from before tools were reported would
                # otherwise list every tool aspect as missing.
                values.append(
                    DeviationValue(
                        "sensor_version",
                        comparison.desired_version,
                        comparison.installed_version,
                    )
                )
            else:
                values.extend(_tool_values(comparison))
            return _with_values(
                Deviation(
                    kind=DeviationKind.SENSOR_OUTDATED,
                    severity=DeviationSeverity.WARNING,
                    object_type="sensor",
                    object_ref=comparison.name,
                    remediation="sensor.deploy",
                    params=params,
                ),
                values,
            )
        case SensorInstallationStatus.DRIFTED:
            values = []
            if comparison.tool_supported is False:
                # Nothing on the probe can be compared with a source that does
                # not exist for its platform; the platform is the finding.
                values.append(
                    DeviationValue(
                        "tool_unsupported",
                        None,
                        comparison.installed_tool_platform
                        or comparison.expected_tool_platform,
                    )
                )
            else:
                if (
                    comparison.expected_sha256
                    and comparison.installed_sha256
                    and comparison.installed_sha256 != comparison.expected_sha256
                ):
                    values.append(
                        DeviationValue(
                            "script_sha256",
                            comparison.expected_sha256,
                            comparison.installed_sha256,
                        )
                    )
                # Reported separately because it is the half that runs as root:
                # until it had its own pair, an edited helper showed the
                # script's two identical digests side by side.
                if (
                    comparison.expected_helper_sha256
                    and comparison.installed_helper_sha256
                    and comparison.installed_helper_sha256
                    != comparison.expected_helper_sha256
                ):
                    values.append(
                        DeviationValue(
                            "helper_sha256",
                            comparison.expected_helper_sha256,
                            comparison.installed_helper_sha256,
                        )
                    )
                # The tool is compared only once both files are accounted for,
                # the same order _sensor_status checks in; a redeploy replaces
                # it either way.
                if not values:
                    values.extend(_tool_values(comparison))
            return _with_values(
                Deviation(
                    kind=DeviationKind.SENSOR_DRIFTED,
                    severity=DeviationSeverity.WARNING,
                    object_type="sensor",
                    object_ref=comparison.name,
                    remediation="sensor.deploy",
                    params=params,
                ),
                values,
            )
        case SensorInstallationStatus.UNMANAGED:
            return _with_values(
                Deviation(
                    kind=DeviationKind.SENSOR_UNMANAGED,
                    severity=DeviationSeverity.INFO,
                    object_type="sensor",
                    object_ref=comparison.name,
                    # No automatic removal: adopting it into the desired state
                    # is the more likely intent, and the operator decides which.
                    remediation=None,
                    params=params,
                ),
                [DeviationValue("sensor_version", None, comparison.installed_version)]
                if comparison.installed_version
                else [],
            )
        case _:
            return None


def _tool_values(comparison: SensorComparison) -> list[DeviationValue]:
    """Every aspect of the sensor's tool that differs from its contract.

    All of them, not the first: a tool from the wrong source usually sits at
    the wrong path too, and listing one would send the reader back after the
    next refresh for the other.
    """
    if not comparison.expected_tool_version:
        return []
    values: list[DeviationValue] = []

    def differs(aspect: str, expected: str | None, actual: str | None) -> None:
        if expected != actual:
            values.append(DeviationValue(aspect, expected, actual))

    differs("tool_name", comparison.tool_name, comparison.installed_tool_name)
    differs(
        "tool_platform",
        comparison.expected_tool_platform,
        comparison.installed_tool_platform,
    )
    differs("tool_source", comparison.expected_tool_source, comparison.tool_source)
    differs("tool_path", comparison.expected_tool_path, comparison.tool_path)
    if _tool_version_is_outdated(comparison):
        # A system tool only has to be new enough; the token says so, and the
        # interface puts "at least" in front of the wanted value.
        aspect = (
            "tool_min_version"
            if comparison.expected_tool_source == "system"
            else "tool_version"
        )
        values.append(
            DeviationValue(
                aspect,
                comparison.expected_tool_version,
                comparison.installed_tool_version,
            )
        )
    if comparison.tool_compatible is not True:
        values.append(
            DeviationValue(
                "tool_compatible",
                "true",
                None
                if comparison.tool_compatible is None
                else str(comparison.tool_compatible).lower(),
            )
        )
    if comparison.expected_tool_source == "managed":
        differs(
            "tool_sha256",
            comparison.expected_tool_sha256,
            comparison.installed_tool_sha256,
        )
    return values


def _with_values(deviation: Deviation, values: list[DeviationValue]) -> Deviation:
    """Attach the compared values, the first of them as the top-level pair."""
    if not values:
        return deviation
    return replace(
        deviation,
        expected=values[0].expected,
        actual=values[0].actual,
        values=tuple(values),
    )


def _tool_version_is_outdated(comparison: SensorComparison) -> bool:
    expected = comparison.expected_tool_version
    if expected is None:
        return False
    if comparison.expected_tool_source == "system":
        return not _version_at_least(comparison.installed_tool_version, expected)
    return comparison.installed_tool_version != expected


def build_plan(probe_username: str, deviations: list[Deviation]) -> ReconciliationPlan:
    """Turn findings into the ordered list of actions that resolves them.

    Order matters: the CA has to be right before a sensor self-test can pass,
    and the service has to run before anything is worth deploying.
    """
    actions: list[PlannedAction] = []

    for deviation in deviations:
        match deviation.kind:
            case DeviationKind.SERVICE_INACTIVE:
                actions.append(
                    PlannedAction(
                        kind="restart_service",
                        target=probe_username,
                        description_key="plan.restart_service",
                        params={"probe": probe_username},
                        restarts_service=True,
                        risk_key="plan.risk.service_interruption",
                    )
                )
            case DeviationKind.CA_MISSING | DeviationKind.CA_MISMATCHED:
                actions.append(
                    PlannedAction(
                        kind="install_ca",
                        target=probe_username,
                        description_key="plan.install_ca",
                        params={"probe": probe_username},
                    )
                )
            case DeviationKind.TRUSTED_CAS_DIFFER:
                actions.append(
                    PlannedAction(
                        kind="trusted_cas",
                        target=probe_username,
                        description_key="plan.trusted_cas",
                        params={"probe": probe_username},
                    )
                )
            case DeviationKind.PROBE_NAME_MISMATCH:
                actions.append(
                    PlannedAction(
                        kind="configure",
                        target=probe_username,
                        description_key="plan.configure",
                        params={
                            "probe": probe_username,
                            "probe_name": deviation.expected or "",
                        },
                        restarts_service=True,
                        risk_key="plan.risk.service_interruption",
                    )
                )
            case (
                DeviationKind.SENSOR_MISSING
                | DeviationKind.SENSOR_OUTDATED
                | DeviationKind.SENSOR_DRIFTED
            ):
                actions.append(
                    PlannedAction(
                        kind="deploy_sensor",
                        target=deviation.object_ref,
                        description_key="plan.deploy_sensor",
                        params={
                            "probe": probe_username,
                            "sensor": deviation.object_ref,
                            # Not ``expected``: for a drifted sensor or its
                            # tool that is a digest or a tool version.
                            "version": str(deviation.params.get("version") or ""),
                        },
                    )
                )
            case _:
                continue

    priority = {
        "restart_service": 0,
        "install_ca": 1,
        "trusted_cas": 2,
        "configure": 3,
        "deploy_sensor": 4,
    }
    actions.sort(key=lambda action: priority.get(action.kind, 99))

    return ReconciliationPlan(
        probe_username=probe_username,
        deviations=tuple(deviations),
        actions=tuple(actions),
    )
