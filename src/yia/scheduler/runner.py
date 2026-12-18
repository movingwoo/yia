import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta

from yia.core.models import ExecutionProfile, Route, SessionKey

from .jobs import latest_due, next_due

log = logging.getLogger(__name__)


class Runner:
    def __init__(self, settings, store, service, send):
        self.cfg, self.store, self.service, self.send = settings, store, service, send
        self.active = {}

    async def execute(self, job, run_id):
        start = time.monotonic()
        outcome = "error"
        try:
            text = job["payload"]
            if self.store.removed(job["job_id"]):
                outcome = "skipped"
                return
            if job["kind"] == "prompt":
                profile = ExecutionProfile(
                    "scheduled",
                    self.cfg.runtime / "jobs",
                    False,
                    self.cfg.web,
                    False,
                    ephemeral=not job["keep_context"],
                )
                route = Route(
                    SessionKey("job", str(job["job_id"])),
                    job["provider"] or self.cfg.scheduled,
                    profile,
                )
                result = await self.service.turn(route, text)
                text = result.text
            if self.store.removed(job["job_id"]):
                outcome = "skipped"
                return
            await self.send(
                SessionKey("telegram", job["target"]), f"[{self.cfg.host}] {job['name']}\n{text}"
            )
            outcome = "ok"
        except Exception as exc:
            if self.store.removed(job["job_id"]):
                outcome = "skipped"
                return
            log.error("job_failed id=%d type=%s", job["job_id"], type(exc).__name__)
            try:
                await self.send(
                    SessionKey("telegram", self.cfg.notify),
                    f"[{self.cfg.host}] {job['name']} 실행 실패",
                )
            except Exception:
                log.error("job_notification_failed")
        finally:
            self.store.finish_job(run_id, outcome, int((time.monotonic() - start) * 1000))
            self.active.pop(job["job_id"], None)

    async def tick(self, now=None):
        now = (now or datetime.now(UTC)).astimezone(UTC)
        # Zero disables catch-up. The minute timer normally wakes just after the boundary.
        cutoff = (
            now - timedelta(minutes=self.cfg.grace)
            if self.cfg.grace
            else now.replace(second=0, microsecond=0)
        )
        tasks = []
        for job in self.store.due_jobs(now):
            try:
                due = latest_due(job, now)
                following = (
                    None
                    if job["once_only"]
                    else next_due(job["schedule"], job["timezone"], now).isoformat()
                )
                run_id = self.store.claim_job(job, now, following)
                if run_id is None:
                    continue
                if (
                    due < cutoff
                    or job["job_id"] in self.active
                    or (
                        job["target"] != self.cfg.notify
                        and job["target"] not in {str(u) for u in self.cfg.users}
                    )
                ):
                    self.store.finish_job(run_id, "skipped", 0)
                    continue
                task = asyncio.create_task(self.execute(job, run_id))
                self.active[job["job_id"]] = task
                tasks.append(task)
            except Exception as exc:
                log.error("scheduler_failed id=%d type=%s", job["job_id"], type(exc).__name__)
        return tasks

    async def run(self, shutdown):
        self.store.recover_jobs()
        try:
            while not shutdown.is_set():
                await self.tick()
                await asyncio.sleep(60 - time.time() % 60)
        finally:
            jobs = list(self.active.values())
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
