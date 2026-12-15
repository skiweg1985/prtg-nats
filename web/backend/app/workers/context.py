"""What a job handler is handed.

Assembled once per job so a handler never reaches for a global, and so a test
can build the same object with fakes and exercise the handler end to end
without a probe, a socket or a database file.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.enums import LogLevel
from app.infrastructure.docker import DockerAdapter
from app.infrastructure.iperf_helper import IperfHelperClient, build_client
from app.infrastructure.probe_helper import ProbeHelperClient
from app.infrastructure.runtime_files import RuntimeFileStore
from app.infrastructure.sensor_catalog import SensorCatalog
from app.persistence.models.jobs import Job
from app.services.jobs import JobService


@dataclass(slots=True)
class JobContext:
    job: Job
    jobs: JobService
    db: AsyncSession
    settings: Settings
    runtime: RuntimeFileStore
    helper: ProbeHelperClient
    catalog: SensorCatalog
    docker: DockerAdapter
    # Values that must not be persisted - an SSH bootstrap password, for
    # instance. Lives for the duration of the run and nowhere else.
    secrets: dict[str, str]
    # Built on first use rather than handed in like ``helper``: two job types
    # out of a dozen speak to an iperf endpoint, and every other caller that
    # assembles a context - the runner, the recovery CLI, every handler test -
    # would otherwise have to carry a client it never uses. A test that does
    # exercise those two sets this to a fake and the property leaves it alone.
    iperf_helper: IperfHelperClient | None = None
    # Set by the checkpoint that saw a cancellation request, which is where
    # the work stops. The runner grades the outcome by this rather than by
    # the request flag, which may arrive after the last target was done.
    stopped: bool = False

    @property
    def endpoints(self) -> IperfHelperClient:
        if self.iperf_helper is None:
            self.iperf_helper = build_client(self.settings)
        return self.iperf_helper

    @property
    def payload(self) -> dict[str, Any]:
        return self.job.payload

    async def cancelled(self) -> bool:
        """A checkpoint: True means the caller stops here, before the next
        target or action.

        Only ask where stopping is safe. A caller that gets True must not
        start anything new, and must not report what it skipped as done.
        """
        # The API sets the flag in its own session. Worker commits
        # deliberately keep the rest of the job in memory between targets.
        await self.db.refresh(self.job, ["cancel_requested"])
        if self.job.cancel_requested:
            self.stopped = True
        return self.stopped

    async def log(
        self,
        code: str,
        *,
        level: LogLevel = LogLevel.INFO,
        params: dict[str, Any] | None = None,
        target: str | None = None,
        raw: str | None = None,
    ) -> None:
        await self.jobs.log(
            self.job, code, level=level, params=params, target=target, raw=raw
        )

    async def step(self, name: str) -> None:
        await self.jobs.start_step(self.job, name)
