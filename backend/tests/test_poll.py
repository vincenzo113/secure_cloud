"""Polling agent (app.jobs.poll), SLA report and the --next mode of the retraining job (WP3)."""

import http.server
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.db.engine import build_url, make_engine
from app.jobs import poll
from app.jobs.retrain import RetrainJobRunner
from sla_report import summarize
from tests.conftest import make_db_settings

T0 = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
DAY = T0.date()


def samples(statuses: str, step: int = 10, start=T0, day=DAY):
    """'uud' -> up, up, down every `step` seconds."""
    return [(start + timedelta(seconds=i * step), {"u": "up", "d": "down"}[s], day) for i, s in enumerate(statuses)]


# --- SLA report ---
def test_availability_and_outages():
    r = summarize(samples("uuuddduudu"), max_gap_s=40)
    assert r["outages"] == 2 and r["down_s"] == 40 and r["max_outage_s"] == 30 and r["mean_outage_s"] == 20
    assert r["availability"] == pytest.approx(50 / 90)


def test_gap_is_unmonitored_not_uptime():
    r = summarize(samples("uu") + samples("uu", start=T0 + timedelta(hours=1)), max_gap_s=40)
    assert r["monitored_s"] == 20 and r["unmonitored_s"] == 3590 and r["availability"] == 1


def test_night_is_not_counted_and_splits_outages():
    night = samples("dd") + samples("dd", start=T0 + timedelta(days=1), day=DAY + timedelta(days=1))
    r = summarize(night, max_gap_s=40)
    assert r["outages"] == 2 and r["down_s"] == 20 and r["unmonitored_s"] == 0


def test_no_samples():
    assert summarize([], max_gap_s=40)["availability"] is None


# --- probe ---
@pytest.fixture
def server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503 if self.path == "/bad" else 200)
            self.end_headers()
            self.wfile.write(b'{"status": "ready", "checks": {"model": "ok"}}')

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_probe(server):
    up, bad = poll.probe(server + "/readyz"), poll.probe(server + "/bad")
    assert up["status"] == "up" and up["details"]["checks"] == {"model": "ok"}
    assert bad["status"] == "down" and bad["details"]["error"] == "HTTP 503"
    assert poll.probe("http://127.0.0.1:1/readyz")["status"] == "down"


# --- active-passive agent (log_db) ---
async def rows_of(agent: poll.PollingAgent) -> int:
    async with agent.engine.connect() as conn:
        return await conn.scalar(text("SELECT count(*) FROM resource_status WHERE instance_id = :i"),
                                 {"i": agent.s.instance_id})


@pytest.fixture
async def agents(migrated_db, server):
    made = [poll.PollingAgent(make_db_settings(poll_url=server + "/readyz", instance_id=f"poll-{uuid.uuid4()}"))
            for _ in range(2)]
    yield made
    for agent in made:
        await agent._drop_lock()
        await agent.engine.dispose()


async def test_only_one_agent_samples_and_the_standby_takes_over(agents):
    first, second = agents
    for agent in (first, second, first, second):
        await agent.cycle()
    assert first.active and not second.active
    assert await rows_of(first) == 2 and await rows_of(second) == 0

    await first._drop_lock()               # the active agent dies
    await second.cycle()
    assert second.active and await rows_of(second) == 1


async def test_samples_of_a_database_outage_are_written_later(agents, monkeypatch):
    agent = agents[0]
    await agent.cycle()
    working = agent.engine
    await agent._drop_lock()
    unreachable = build_url(agent.s, agent.s.log_db_name, "nobody", "x").set(host="127.0.0.1", port=1)
    agent.engine = make_engine(agent.s, unreachable, "test")
    await agent.cycle()
    await agent.cycle()
    assert agent.active and len(agent.buffer) == 2
    await agent.engine.dispose()
    agent.engine = working
    await agent.cycle()
    assert not agent.buffer and await rows_of(agent) == 4


# --- retraining: --next ---
async def test_next_queued_closes_interrupted_jobs(migrated_db):
    runner = RetrainJobRunner(make_db_settings())
    try:
        async with runner.engine.begin() as conn:
            await conn.execute(text("UPDATE retrain_jobs SET status = 'failed' WHERE status IN ('queued', 'running')"))
        assert await runner.next_queued() is None
        job = await runner.enqueue(uuid.UUID(int=0))
        assert await runner.next_queued() == job
        assert await runner._claim(job)
        assert await runner.next_queued() is None          # running, recent: left alone

        async with runner.engine.begin() as conn:
            await conn.execute(text("UPDATE retrain_jobs SET started_at = now() - interval '2 hours' WHERE id = :i"),
                               {"i": job})
        assert await runner.next_queued() is None
        async with runner.engine.begin() as conn:
            status, error = (await conn.execute(text("SELECT status, error FROM retrain_jobs WHERE id = :i"),
                                                {"i": job})).one()
        assert status == "failed" and "interrupted" in error
        second = await runner.enqueue(uuid.UUID(int=0))    # the queue is free again
        async with runner.engine.begin() as conn:
            await conn.execute(text("UPDATE retrain_jobs SET status = 'failed' WHERE id = :i"), {"i": second})
    finally:
        await runner.close()
