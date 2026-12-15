"""Fill the database with fake-but-plausible history so the trend/recommendation can be demoed.

    python -m backend.seed_demo            # seeds STOP-A and STOP-B, 14 days
Commuter peaks around 07:00 and 17:00 local time (WIB); STOP-B is busier.
"""
import random
import sys
from datetime import datetime, timedelta, timezone

from . import db, recommend


def demand(hour, busy):
    base = 1 + 2 * (6 <= hour <= 21)
    peak = 8 * max(0, 1 - abs(hour - 7) / 2) + 9 * max(0, 1 - abs(hour - 17) / 2)
    return max(0, round((base + peak) * busy))


def main(days=14, db_path=None, seed=42):
    random.seed(seed)
    db.init_db(db_path)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    n = 0
    for stop, busy in (("STOP-A", 1.0), ("STOP-B", 1.6)):
        previous = None
        for d in range(days, 0, -1):
            for minutes in range(0, 24 * 60, 10):
                t = now - timedelta(days=d) + timedelta(minutes=minutes)
                hour = recommend.local_hour(t)
                count = min(100, max(0, demand(hour, busy) + random.randint(-1, 1)))
                # Simulate turnover as well as changes in the number waiting.
                turnover = random.randint(0, min(count, previous or 0))
                delta = count - previous if previous is not None else 0
                db.insert_count(db_path, stop, count, recommend.to_iso_z(t),
                                entries=turnover + max(delta, 0), exits=turnover + max(-delta, 0),
                                observed_seconds=600 if previous is not None else 0)
                previous = count
                n += 1
    print(f"Seeded {n} records into {db_path or db.DEFAULT_DB}")


if __name__ == "__main__":
    main(db_path=sys.argv[1] if len(sys.argv) > 1 else None)
