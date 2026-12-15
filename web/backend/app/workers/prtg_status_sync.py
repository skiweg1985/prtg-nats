"""Read the fleet from PRTG once per pass, outside any database transaction."""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from datetime import UTC, datetime

import httpx

from app.core.config import Settings
from app.core.errors import NotFoundError, PrtgRejectedError, PrtgUnreachableError
from app.core.logging import get_logger
from app.domain.prtg_status import PrtgAttempt, normalise_prtg_status
from app.infrastructure.prtg_core import PrtgCoreClient, PrtgCoreStore, PrtgProbe
from app.infrastructure.runtime_files import RuntimeFileStore
from app.persistence.models.inventory import ProbeRecord
from app.persistence.session import session_scope
from app.services.audit import AuditContext, AuditWriter
from app.services.probes import inventory_records

logger = get_logger(__name__)


class PrtgStatusSync:
    def __init__(
        self,
        *,
        settings: Settings,
        runtime: RuntimeFileStore,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._interval = settings.prtg_status_interval_seconds
        self._store = PrtgCoreStore(settings)
        self._runtime = runtime
        self._transport = transport
        self._task: asyncio.Task[None] | None = None
        self.last_attempt: PrtgAttempt | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="prtg-status-sync")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                logger.exception("PRTG status sync pass failed")
            await asyncio.sleep(self._interval)

    async def run_once(self) -> None:
        core = self._store.read()
        if not core.usable:
            self.last_attempt = PrtgAttempt("not_configured", datetime.now(UTC), None)
            return

        try:
            client = PrtgCoreClient(core, transport=self._transport)
            probes = await client.list_probes()
        except (PrtgRejectedError, PrtgUnreachableError, OSError) as exc:
            failure = PrtgAttempt(
                "rejected" if isinstance(exc, PrtgRejectedError) else "unreachable",
                datetime.now(UTC),
                core.core_url,
            )
            previous = self.last_attempt
            if (
                not previous
                or previous.outcome != failure.outcome
                or previous.core_url != core.core_url
            ):
                logger.warning(
                    "PRTG status sync: %s",
                    failure.outcome,
                    extra={
                        "reason": type(exc).__name__
                        if isinstance(exc, OSError)
                        else exc.details
                    },
                )
            self.last_attempt = failure
            return

        # A settings change during a slow request must not link objects from
        # the previous core into the new one.
        if self._store.read() != core:
            return
        checked_at = datetime.now(UTC)
        await self._cache(probes, checked_at)
        self.last_attempt = PrtgAttempt("ok", checked_at, core.core_url)

    async def _cache(self, probes: list[PrtgProbe], checked_at: datetime) -> None:
        usernames = self._runtime.list_probe_usernames()
        if not usernames:
            return
        by_id = {probe.object_id: probe for probe in probes}

        async with session_scope() as db:
            records = await inventory_records(db, usernames)
            # Read links after the last await so a manual choice made while
            # waiting for SQLite wins over the automatic match.
            inventories = self._runtime.read_all_probes()
            taken = {entry.prtg_object_id for entry in inventories}
            available: dict[str, list[PrtgProbe]] = defaultdict(list)
            for probe in probes:
                if probe.object_id not in taken:
                    available[probe.name].append(probe)

            audit = AuditWriter(db, AuditContext(principal=None, source_ip=None))
            for entry in inventories:
                record = records.get(entry.nats_username)
                if record is None:
                    continue  # enrolled during this pass
                if entry.prtg_object_id:
                    # A deleted object stays linked. A namesake must never
                    # silently replace the object an operator chose.
                    found = by_id.get(entry.prtg_object_id)
                elif entry.probe_name and (matches := available.get(entry.probe_name)):
                    if len(matches) > 1:
                        record.prtg_status = "ambiguous"
                        record.prtg_status_checked_at = checked_at
                        continue
                    found = matches[0]
                    if not self._claim(record, found, audit):
                        continue
                    del available[found.name]
                else:
                    found = None
                record.prtg_status = (
                    normalise_prtg_status(found.status) if found else "not_found"
                )
                record.prtg_status_checked_at = checked_at

    def _claim(self, record: ProbeRecord, match: PrtgProbe, audit: AuditWriter) -> bool:
        try:
            owner = self._runtime.claim_probe_prtg_object_id(
                record.nats_username, match.object_id, only_if_unlinked=True
            )
        except NotFoundError:
            return False  # removed from the inventory during this pass
        if owner is not None:
            return False  # a concurrent link won; leave its observation alone
        audit.record(
            action="probe.prtg_link",
            actor_name="system",
            object_type="probe",
            object_id=record.id,
            object_label=record.nats_username,
            before={"prtg_object_id": None},
            after={"prtg_object_id": match.object_id},
        )
        return True
