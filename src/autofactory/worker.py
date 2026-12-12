"""Worker: claims jobs, runs the stage handler under a timeout with heartbeats, reports back via the Coordinator.

A Python thread cannot be force-killed, so on timeout the attempt is failed and any late result is discarded
(the fencing check in Coordinator.complete_job). Long or untrusted work in later phases runs in a subprocess.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid

from . import jobs, store
from .agents import ApprovalRequired, BlockedError, PermanentError
from .config import Settings
from .db import Database
from .pipeline import Coordinator, VerificationError

log = logging.getLogger("autofactory")


class LeaseKeeper(threading.Thread):
    """Heartbeats a claimed job until stopped. Records why it stopped ("lost" = cancelled/superseded, "stop" = emergency)."""

    def __init__(self, coord: Coordinator, job: dict, interval: float):
        super().__init__(daemon=True, name=f"lease-{job['id']}")
        self.coord, self.job, self.interval, self.state = coord, job, interval, "ok"
        self._done = threading.Event()

    def run(self) -> None:
        while not self._done.wait(self.interval):
            try:
                st = self.coord.heartbeat(self.job)
            except Exception:  # noqa: BLE001 - a failed heartbeat write is retried at the next interval
                log.exception("heartbeat failed")
                continue
            if st != "ok":
                self.state = st
                return

    def stop(self) -> None:
        self._done.set()


class Worker:
    def __init__(self, db: Database, settings: Settings, coordinator: Coordinator, name: str = "w0"):
        self.db = db
        self.settings = settings
        self.coord = coordinator
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{name}:{uuid.uuid4().hex[:6]}"
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ---- one unit of work (also used directly by tests) ----

    def run_once(self) -> bool:
        """Recover orphans, claim one job and run it to a result. Returns False when nothing was runnable."""
        c = self.db.conn()
        now = time.time()
        # Read-only pre-checks: only take the (exclusive) write lock when there is something to reap or claim.
        # Idle polling must not contend with the workers that are actually finishing jobs.
        if c.execute("SELECT 1 FROM jobs WHERE status='RUNNING' AND lease_expires<? LIMIT 1", (now,)).fetchone():
            self.coord.recover()
        if not c.execute("SELECT 1 FROM jobs WHERE status='QUEUED' AND run_after<=? LIMIT 1", (now,)).fetchone():
            return False
        with self.db.tx() as c:
            job = jobs.claim(c, self.worker_id, self.settings.lease_seconds, self.settings.max_running_jobs)
            if job:
                store.log_event(
                    c, "info", job["stage"],
                    f"Started attempt {job['attempt']}/{job['max_attempts']} on {self.worker_id.split(':')[2]}",
                    job["project_id"], job["id"],
                )
        if not job:
            return False
        self._execute(job)
        return True

    def _execute(self, job: dict) -> None:
        """Run one claimed job. A keeper thread extends the lease for the WHOLE execution (context building, the
        handler, artifact write and verification, completion): slow disks must not make a healthy job look dead."""
        keeper = LeaseKeeper(self.coord, job, max(0.2, min(1.0, self.settings.lease_seconds / 3)))
        keeper.start()
        try:
            self._run(job, keeper)
        finally:
            keeper.stop()

    def _run(self, job: dict, keeper: LeaseKeeper) -> None:
        try:
            ctx = self.coord.build_context(job)
            handler = self.coord.handler_for(job["stage"])
        except BlockedError as e:
            self.coord.block_job(job, str(e))
            return
        except Exception as e:  # noqa: BLE001 - classify, never crash the worker
            self.coord.fail_job(job, f"setup failed: {type(e).__name__}: {e}")
            return

        box: dict = {}

        def target() -> None:
            try:
                if self.settings.demo_stage_delay > 0:
                    log.info("DEMO DELAY: simulating %.1fs of slow work", self.settings.demo_stage_delay,
                             extra={"project_id": job["project_id"], "job_id": job["id"], "source": "demo"})
                    time.sleep(self.settings.demo_stage_delay)
                box["res"] = handler(ctx)
            except BaseException as e:  # noqa: BLE001
                box["err"] = e

        th = threading.Thread(target=target, daemon=True, name=f"job-{job['id']}")
        th.start()
        deadline = time.monotonic() + job["timeout_s"]
        while True:
            th.join(0.2)
            if keeper.state != "ok":
                log.info("job %s abandoned (%s)", job["id"], keeper.state)
                return
            if not th.is_alive():
                break
            if time.monotonic() > deadline:
                self.coord.fail_job(job, f"timeout after {job['timeout_s']:.0f}s")
                return

        err = box.get("err")
        if err is None:
            try:
                self.coord.complete_job(job, box["res"])
            except VerificationError as e:
                self.coord.fail_job(job, f"verification failed: {e}")
            except Exception as e:  # noqa: BLE001
                self.coord.fail_job(job, f"completion failed: {type(e).__name__}: {e}")
        elif isinstance(err, ApprovalRequired):
            self.coord.require_approval(job, err.action, err.summary)
        elif isinstance(err, BlockedError):
            self.coord.block_job(job, str(err))
        elif isinstance(err, PermanentError):
            self.coord.fail_job(job, f"{type(err).__name__}: {err}", retryable=False)
        else:
            self.coord.fail_job(job, f"{type(err).__name__}: {err}")

    # ---- background threads ----

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once()
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
                worked = False
            if not worked:
                self._stop.wait(self.settings.poll_interval)

    def start(self, n: int | None = None) -> None:
        for i in range(n or self.settings.workers):
            t = threading.Thread(target=self._loop, daemon=True, name=f"worker-{i}")
            t.start()
            self._threads.append(t)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)
