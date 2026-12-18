"""Timers that run alongside the API: reminders, follow-ups, outcomes, privacy, calendars."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from frontdesk.api.context import ApiContext
from frontdesk.followups.runner import run_cycle as followup_cycle
from frontdesk.notifications.reminders import send_due_reminders
from frontdesk.outcomes.watcher import run_cycle as outcome_cycle
from frontdesk.privacy.erase import run_due as erase_due
from frontdesk.schedule.busy import run_cycle as calendar_cycle

log = logging.getLogger("frontdesk.api")


async def _repeat(
    name: str,
    seconds: float,
    work: Callable[[], object],
    *,
    wait_first: bool = True,
    report: Callable[[object], str | None] | None = None,
) -> None:
    """Run `work` in a thread every `seconds`. A failed run is logged and never stops the next."""
    while True:
        if wait_first:
            await asyncio.sleep(seconds)
        try:
            result = await asyncio.to_thread(work)
            message = report(result) if report else None
            if message:
                log.info(message)
        except Exception:
            log.warning("%s check failed", name, exc_info=True)
        if not wait_first:
            await asyncio.sleep(seconds)


def _stats(label: str) -> Callable[[object], str | None]:
    return lambda stats: f"{label} check: {dict(stats)}" if stats else None


def make_lifespan(api: ApiContext) -> Callable[[FastAPI], Awaitable]:
    cfg, engine, factory = api.cfg, api.engine, api.factory

    def now():
        return engine.deps.clock()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        jobs = []
        if cfg.calendar_enabled:
            jobs.append(
                _repeat(
                    "calendar", cfg.calendar_check_seconds, lambda: calendar_cycle(factory, now())
                )
            )
        if cfg.outcomes_enabled:
            jobs.append(
                _repeat(
                    "outcome",
                    cfg.outcome_check_seconds,
                    lambda: outcome_cycle(engine.deps, cfg, now()),
                    report=_stats("outcome"),
                )
            )
        # A promise to buyers, so it is never optional.
        jobs.append(
            _repeat(
                "deletion",
                cfg.privacy_check_seconds,
                lambda: erase_due(factory, engine.checkpointer, now()),
                wait_first=False,
                report=lambda n: (
                    f"erased {n} data deletion request(s) that were due" if n else None
                ),
            )
        )
        if api.notifier.enabled and cfg.reminders_enabled:
            jobs.append(
                _repeat(
                    "reminder",
                    cfg.reminder_check_seconds,
                    lambda: send_due_reminders(factory, api.notifier, cfg, now()),
                )
            )
        if cfg.followups_enabled:
            jobs.append(
                _repeat(
                    "follow-up",
                    cfg.followup_check_seconds,
                    lambda: followup_cycle(engine.deps, api.notifier, cfg, now()),
                    report=_stats("follow-up"),
                )
            )
        tasks = [asyncio.create_task(job) for job in jobs]
        yield
        for task in tasks:
            task.cancel()
        api.tracer.flush()

    return lifespan
