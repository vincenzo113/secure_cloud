"""scripts/simulate_patients.py drives the whole flow (login -> patient -> prediction -> confirmed diagnosis ->
admin metrics) against the application."""

import pytest

import simulate_patients
from tests.test_auth import PASSWORD, _api
from tests.test_doctor import HOLDOUT

pytestmark = pytest.mark.usefixtures("migrated_db")


@pytest.fixture
async def api():
    a, ctx = await _api()
    yield a
    await a.client.aclose()
    await ctx.__aexit__(None, None, None)


async def test_end_to_end_flow(api):
    doctor, admin = await api.account("doctor"), await api.account("admin")
    lines = []
    summary = await simulate_patients.simulate(api.client, (doctor.username, PASSWORD), patients=3, records=12,
                                               confirm=True, admin=(admin.username, PASSWORD), concurrency=4,
                                               out=lines.append)
    assert summary["assessments"] == 12 and summary["confirmed"] == 12
    assert summary["metrics_predictions_delta"] >= 12 and summary["metrics_confirmed_delta"] >= 12
    assert summary["active_model"] == "v1" and summary["latency_ms_p95"] < 300
    assert len(lines) >= 3


def test_simulator_reads_only_the_holdout_set():
    records = simulate_patients.load_holdout()
    assert len(records) == 52 and len(records[0]["features"]) == 450
    assert [r["features"] for r in records[:3]] == [h["features"] for h in HOLDOUT[:3]]
    with pytest.raises(simulate_patients.SimulationError):
        simulate_patients.load_holdout(simulate_patients.HOLDOUT.with_name("dev_set.csv"))


async def test_wrong_role_or_pending_password_stops_the_simulation(api):
    admin = await api.account("admin")
    pending = await api.account("doctor", must_change=True)
    with pytest.raises(simulate_patients.SimulationError, match="not a doctor"):
        await simulate_patients.simulate(api.client, (admin.username, PASSWORD), records=1, out=lambda _: None)
    with pytest.raises(simulate_patients.SimulationError, match="temporary password"):
        await simulate_patients.simulate(api.client, (pending.username, PASSWORD), records=1, out=lambda _: None)
    with pytest.raises(simulate_patients.SimulationError, match="login"):
        await simulate_patients.simulate(api.client, ("nobody-here", PASSWORD), records=1, out=lambda _: None)
