import asyncio
import logging
import multiprocessing
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from prometheus_client import Counter, Gauge, Histogram

from .config import settings as cfg
from .engine import run

logger = logging.getLogger(__name__)
active = Gauge("tinyasr_requests_active", "Occupied slots")
waiting = Gauge("tinyasr_queue_size", "Pending jobs")
wait_seconds = Histogram("tinyasr_queue_wait_seconds", "FIFO delay")
seconds = Histogram("tinyasr_inference_seconds", "Worker time including lazy load")
audio = Counter("tinyasr_audio_seconds", "Decoded duration")
errors = Counter("tinyasr_errors", "Failed jobs", ["code"])
rtf = Histogram("tinyasr_rtf", "Worker seconds per audio second")


def pool():
    if cfg.executor == "thread":
        return ThreadPoolExecutor(cfg.max_concurrency)
    return ProcessPoolExecutor(
        cfg.max_concurrency, mp_context=multiprocessing.get_context("spawn")
    )


class Job:
    def __init__(self, args):
        self.args = args
        self.path = args[0]
        self.events = self.path.with_suffix(".events")
        self.future = asyncio.get_running_loop().create_future()
        self.enqueued = time.monotonic()
        self.timer = None

    def clean(self, _future):
        self.path.unlink(missing_ok=True)
        self.events.unlink(missing_ok=True)


class Scheduler:
    def __init__(self):
        self.executor = pool()
        self.queue = deque()
        self.running = set()
        self.open = True

    def full(self):
        return (
            len(self.running) >= cfg.max_concurrency
            and len(self.queue) >= cfg.max_queue_size
        )

    def submit(self, job):
        if self.full():
            return False
        self.queue.append(job)
        if cfg.queue_timeout:
            job.timer = asyncio.get_running_loop().call_later(
                cfg.queue_timeout, self.cancel, job, 504
            )
        self.pump()
        return True

    def cancel(self, job, status=499):
        if job in self.queue:
            self.queue.remove(job)
            if job.timer:
                job.timer.cancel()
            job.future.set_result(
                (status, "queue_timeout" if status == 504 else "disconnected")
            )
            waiting.set(len(self.queue))

    def pump(self):
        while self.queue and len(self.running) < cfg.max_concurrency:
            job = self.queue.popleft()
            if job.timer:
                job.timer.cancel()
            task = asyncio.create_task(self.execute(job))
            self.running.add(task)
            task.add_done_callback(self.finished)
        waiting.set(len(self.queue))
        active.set(len(self.running))

    def finished(self, task):
        self.running.remove(task)
        self.pump()

    async def execute(self, job):
        start = time.monotonic()
        wait_seconds.observe(start - job.enqueued)
        worker = self.executor
        try:
            result = await asyncio.get_running_loop().run_in_executor(
                worker, run, *job.args
            )
        except BrokenProcessPool:
            if self.executor is worker:
                worker.shutdown(wait=False, cancel_futures=True)
                self.executor = pool()
            result = (503, "worker_failed")
        except Exception:
            logger.exception("Worker failed")
            result = (500, "inference_failed")
        elapsed = time.monotonic() - start
        seconds.observe(elapsed)
        if result[0] == 200:
            duration = result[1][1]
            audio.inc(duration)
            rtf.observe(elapsed / duration)
        else:
            errors.labels(result[1]).inc()
        logger.info(
            "job=%s status=%d wait=%.3f elapsed=%.3f",
            job.path.stem,
            result[0],
            start - job.enqueued,
            elapsed,
        )
        job.future.set_result(result)

    async def close(self):
        self.open = False
        while self.running:
            await asyncio.wait(self.running.copy())
        self.executor.shutdown()
