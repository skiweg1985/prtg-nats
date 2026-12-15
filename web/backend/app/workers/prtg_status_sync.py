"""Read the fleet from PRTG once per pass, outside any database transaction."""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter, defaultdict
from datetime import UTC, datetime

import httpx
from sqlalchemy import text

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

        links = {
            entry.nats_username: entry.prtg_object_id
            for entry in self._runtime.read_all_probes()
        }
        try:
            client = PrtgCoreClient(
                core, transport=self._transport, warn_on_failure=False
            )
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
                reason = str(exc) if isinstance(exc, OSError) else exc.details
                if exc.__cause__ is not None:
                    reason = str(exc.__cause__) or reason
                logger.warning(
                    "PRTG status sync: %s",
                    failure.outcome,
                    extra={"reason": reason or str(exc)},
                )
            self.last_attempt = failure
            return

        checked_at = datetime.now(UTC)
        # A probe retired while the core was answering must stay retired.
        usernames = links.keys() & self._runtime.list_probe_usernames()
        claimed: dict[str, str] = {}
        try:
            async with session_scope() as db:
                # Reserve the SQLite writer only after the network read. A core
                # switch must reset the cache after this commit, or be visible
                # when we recheck the settings below.
                if db.get_bind().dialect.name == "sqlite":
                    await db.execute(text("BEGIN IMMEDIATE"))
                records = await inventory_records(db, usernames) if usernames else {}
                # Check both the core and the links after the last await. A
                # manual change during the read must win over the old result.
                if self._store.read() != core:
                    return
                audit = AuditWriter(db, AuditContext(principal=None, source_ip=None))
                self._cache(probes, checked_at, links, records, audit, claimed)
        except Exception:
            # SQLite can roll back observations and audit events, not files.
            for username, object_id in claimed.items():
                logger.error(
                    "Failed to commit audit for automatic PRTG link: %s -> %s",
                    username,
                    object_id,
                )
            raise
        self.last_attempt = PrtgAttempt("ok", checked_at, core.core_url)

    def _cache(
        self,
        probes: list[PrtgProbe],
        checked_at: datetime,
        links: dict[str, str | None],
        records: dict[str, ProbeRecord],
        audit: AuditWriter,
        claimed: dict[str, str],
    ) -> None:
        by_id = {probe.object_id: probe for probe in probes}
        inventories = self._runtime.read_all_probes()
        unlinked = Counter(
            entry.probe_name for entry in inventories if not entry.prtg_object_id
        )
        taken = {entry.prtg_object_id for entry in inventories}
        available: dict[str, list[PrtgProbe]] = defaultdict(list)
        for probe in probes:
            if probe.object_id not in taken:
                available[probe.name].append(probe)

        for entry in inventories:
            username = entry.nats_username
            record = records.get(username)
            if record is None or links[username] != entry.prtg_object_id:
                continue
            # A deleted object stays linked. A namesake must never silently
            # replace the object an operator chose.
            found = by_id.get(entry.prtg_object_id) if entry.prtg_object_id else None
            if not entry.prtg_object_id and entry.probe_name:
                matches = available[entry.probe_name]
                if unlinked[entry.probe_name] > 1 or len(matches) > 1:
                    record.prtg_status = "ambiguous"
                    record.prtg_status_checked_at = checked_at
                    continue
                if (
                    matches
                    and matches[0].object_id not in record.prtg_declined_object_ids
                ):
                    found = matches[0]
                    if not self._claim(record, found, audit):
                        continue
                    claimed[username] = found.object_id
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
