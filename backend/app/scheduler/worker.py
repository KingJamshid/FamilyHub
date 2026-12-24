"""In-process background worker: claims due jobs and runs them as their initiator.

Safe with several API processes (claims use FOR UPDATE SKIP LOCKED). A dedicated worker
process and the scheduler for proactive tasks arrive in Phase 4.
"""

import asyncio
import contextlib
from collections.abc import Mapping

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from app.scheduler.jobs import JobHandler, claim_due, run_job

logger = structlog.get_logger(__name__)


async def run_once(engine: AsyncEngine, handlers: Mapping[str, JobHandler]) -> int:
    claimed = await claim_due(engine)
    for job in claimed:
        status = await run_job(engine, job, handlers)
        logger.info("job_finished", job_id=str(job.job_id), status=status)
    return len(claimed)


async def worker_loop(
    engine: AsyncEngine, handlers: Mapping[str, JobHandler], *, interval: float = 2.0
) -> None:
    while True:
        try:
            if await run_once(engine, handlers) == 0:
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("worker_iteration_failed")
            await asyncio.sleep(interval)


async def stop(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
