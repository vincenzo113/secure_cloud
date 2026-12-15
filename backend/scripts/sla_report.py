"""SLA report from the samples of the polling agent (log_db.resource_status, component 'service').

    python scripts/sla_report.py --days 7

Considers only the operating window of the SLA (Monday-Friday, 8:00-18:00, SLA_TZ) and compares the result with the
targets: availability >= 99.5 %, average outage about 3 minutes, no outage over 30 minutes.

Each interval between two consecutive samples takes the status of the first one. Intervals longer than
MAX_GAP_FACTOR polling periods have no evidence (agent stopped): they are reported as 'unmonitored', not as uptime.
Exit code 1 if a target is missed or there are no samples.
"""

import argparse
import asyncio
import sys
from datetime import datetime

import _common  # noqa: F401  (import path)
from sqlalchemy import text

from app.config import Settings
from app.db.engine import app_credentials, build_url, make_engine

SLA_TZ = "Europe/Rome"
MIN_AVAILABILITY = 0.995
MAX_OUTAGE_S = 30 * 60
MAX_GAP_FACTOR = 4

SAMPLES = text("""
    SELECT ts, status, (ts AT TIME ZONE :tz)::date AS day FROM resource_status
    WHERE component = 'service' AND ts > now() - make_interval(days => :days)
      AND (:all_hours OR (extract(isodow FROM ts AT TIME ZONE :tz) <= 5
                          AND (ts AT TIME ZONE :tz)::time >= '08:00' AND (ts AT TIME ZONE :tz)::time < '18:00'))
    ORDER BY ts
""")


def summarize(samples: list[tuple[datetime, str, object]], max_gap_s: float) -> dict:
    """Availability and outages from (ts, status, day) rows sorted by time."""
    up = down = unmonitored = 0.0
    outages: list[float] = []
    previous_down = False
    for (t1, status, day1), (t2, _, day2) in zip(samples, samples[1:]):
        seconds = (t2 - t1).total_seconds()
        if day1 != day2:                      # the night / weekend between two windows
            previous_down = False
        elif seconds > max_gap_s:
            unmonitored += seconds
            previous_down = False
        elif status == "up":
            up += seconds
            previous_down = False
        else:
            down += seconds
            if previous_down:
                outages[-1] += seconds
            else:
                outages.append(seconds)
            previous_down = True
    monitored = up + down
    return {"samples": len(samples), "monitored_s": monitored, "unmonitored_s": unmonitored, "down_s": down,
            "availability": up / monitored if monitored else None, "outages": len(outages),
            "mean_outage_s": sum(outages) / len(outages) if outages else 0.0,
            "max_outage_s": max(outages, default=0.0)}


async def main(args) -> int:
    settings = Settings()
    user, password = app_credentials(settings, "log")
    engine = make_engine(settings, build_url(settings, settings.log_db_name, user, password), "sla_report")
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(SAMPLES, {"tz": SLA_TZ, "days": args.days,
                                                 "all_hours": args.all_hours})).all()
    finally:
        await engine.dispose()
    r = summarize([tuple(row) for row in rows], MAX_GAP_FACTOR * settings.poll_interval_s)
    window = "24 h, 7 days" if args.all_hours else f"Mon-Fri 8:00-18:00 {SLA_TZ}"
    if r["availability"] is None:
        print(f"no samples in the last {args.days} days ({window})", file=sys.stderr)
        return 1
    met = r["availability"] >= MIN_AVAILABILITY and r["max_outage_s"] <= MAX_OUTAGE_S
    print(f"window        {window}, last {args.days} days, {r['samples']} samples")
    print(f"monitored     {r['monitored_s'] / 3600:.2f} h (unmonitored {r['unmonitored_s'] / 3600:.2f} h)")
    print(f"availability  {r['availability']:.4%} (target >= {MIN_AVAILABILITY:.1%})")
    print(f"outages       {r['outages']}, mean {r['mean_outage_s'] / 60:.1f} min (target about 3), "
          f"longest {r['max_outage_s'] / 60:.1f} min (limit {MAX_OUTAGE_S // 60})")
    print(f"SLA           {'met' if met else 'NOT met'}")
    return 0 if met else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--all-hours", action="store_true", help="ignore the operating window (tests, demos)")
    sys.exit(asyncio.run(main(parser.parse_args())))
