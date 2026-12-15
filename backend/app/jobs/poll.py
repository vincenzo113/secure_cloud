"""Polling agent: samples the service every POLL_INTERVAL_S seconds and records its status in log_db.

    python -m app.jobs.poll

Every sample is one row of resource_status (component 'service', status 'up' / 'down'): the evidence used by
scripts/sla_report.py to compute availability and outage durations. The target is GET /readyz of the API Service, so
'up' means that at least one replica is in rotation with its model loaded and the three databases reachable.

Active-passive: any number of replicas can run, only the one holding a PostgreSQL advisory lock on log_db samples.
When it dies its connection closes, the lock is released and a standby takes over at its next cycle.

If log_db is unreachable (i.e. during the very outages to be measured) the active agent keeps sampling, holds the
samples in memory and writes them with their original timestamp when the database is back.
"""

import asyncio
import json
import logging
import signal
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import insert, text

from app.config import Settings
from app.db.engine import app_credentials, build_url, make_engine
from app.db.models_log import ResourceStatus
from app.logging_setup import configure_logging

log = logging.getLogger("app.jobs.poll")

COMPONENT = "service"
LOCK_KEY = 0x5CA1AB1E                # advisory lock of the active agent (any constant, unique in log_db)
HTTP_TIMEOUT_S = 3.0
BUFFER_SIZE = 8640                   # one day of samples at 10 s: bounded memory during a long outage
HEARTBEAT = Path("/tmp/poll-alive")  # touched at every cycle, checked by the liveness probe


def probe(url: str) -> dict:
    """One sample (blocking: run it in a thread). Never raises: any failure is a 'down'."""
    started = time.perf_counter()
    details: dict = {}
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_S) as response:
            up = response.status == 200
            details["checks"] = json.load(response).get("checks")
    except urllib.error.HTTPError as exc:
        up, details["error"] = False, f"HTTP {exc.code}"
    except Exception as exc:
        up, details["error"] = False, type(exc).__name__
    details["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return {"ts": datetime.now(UTC), "status": "up" if up else "down", "details": details}


class PollingAgent:
    def __init__(self, settings: Settings):
        self.s = settings
        user, password = app_credentials(settings, "log")
        self.engine = make_engine(settings, build_url(settings, settings.log_db_name, user, password),
                                  f"{settings.app_name}:poll")
        self.lock_conn = None
        self.active = False
        self.buffer: deque[dict] = deque(maxlen=BUFFER_SIZE)

    async def _holds_lock(self) -> bool | None:
        """True: this agent is the active one. False: another agent is. None: log_db is unreachable."""
        try:
            if self.lock_conn is not None:
                await self.lock_conn.execute(text("SELECT 1"))      # still connected = lock still held
                return True
            # AUTOCOMMIT: an open transaction would be closed by idle_in_transaction_session_timeout
            conn = await self.engine.connect()
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            if await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
                self.lock_conn = conn
                return True
            await conn.close()
            return False
        except Exception as exc:
            log.warning("log_db unreachable", extra={"error": type(exc).__name__})
            await self._drop_lock()
            return None

    async def _drop_lock(self) -> None:
        conn, self.lock_conn = self.lock_conn, None
        if conn is not None:
            try:
                await conn.invalidate()      # really closes it: a pooled connection would keep the lock
                await conn.close()
            except Exception:
                log.debug("lock connection already closed")

    async def _flush(self) -> None:
        if not self.buffer:
            return
        rows = [{"instance_id": self.s.instance_id, "component": COMPONENT, **sample} for sample in self.buffer]
        try:
            async with self.engine.begin() as conn:
                await conn.execute(insert(ResourceStatus), rows)
            self.buffer.clear()
        except Exception as exc:
            log.warning("samples kept in memory", extra={"pending": len(rows), "error": type(exc).__name__})

    async def cycle(self) -> None:
        holds = await self._holds_lock()
        active = self.active if holds is None else holds    # database down: the active agent stays active
        if active != self.active:
            log.info("polling agent role", extra={"role": "active" if active else "standby"})
        self.active = active
        if active:
            sample = await asyncio.to_thread(probe, self.s.poll_url)
            self.buffer.append(sample)
            if sample["status"] == "down":
                log.warning("service down", extra=sample["details"])
        if holds is not None:
            await self._flush()

    async def run(self, stop: asyncio.Event) -> None:
        try:
            while not stop.is_set():
                started = time.monotonic()
                await self.cycle()
                HEARTBEAT.touch()
                try:
                    await asyncio.wait_for(stop.wait(), max(0.1, self.s.poll_interval_s + started - time.monotonic()))
                except TimeoutError:
                    pass
        finally:
            await self._drop_lock()
            await self.engine.dispose()


async def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level, settings.instance_id)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):     # PID 1 in the container: no default SIGTERM handler
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await PollingAgent(settings).run(stop)


if __name__ == "__main__":
    asyncio.run(main())
